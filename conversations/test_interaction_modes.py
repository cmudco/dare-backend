import asyncio
import json
import secrets
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from asgiref.sync import sync_to_async
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from conversations.api.serializers import ConversationSerializer
from conversations.constants import (
    SEARCH_TOOL_RESULTS,
    NextActionKind,
    ProviderTool,
    SenderType,
    ToolApprovalDecision,
    ToolCallStatus,
)
from conversations.models import Conversation, Message, MessageToolCall
from conversations.namespaces.chat import ChatNamespace
from conversations.services import generation_registry, interaction_policy
from conversations.services.interaction_policy import (
    MANUAL_OPENING_NOTE,
    MANUAL_STEP_NOTE,
    ChatToolPolicy,
    EnsembleToolPolicy,
    hold_manual_tools,
    settle_open_calls,
)
from conversations.services.message_coordinator import (
    ONLY_A_NEXT_STEP,
    MessageCoordinator,
)
from conversations.services.tool_approval_service import (
    ToolApprovalClosed,
    answer_tool_approvals,
)
from conversations.services.tool_loop_binding import ChatToolLoopBinding
from conversations.services.tool_loop_service import ToolLoopResult, ToolLoopService
from core.services.dtos import LLMStreamEvent, ToolCallRequest
from core.services.llm_helpers.tool_turn_helpers import build_history_tool_turns
from core.services.provider_tool_requests import (
    NOTHING_TO_ASK_NOTE,
    HeldTool,
    released_tools,
)
from core.services.tool_loop.policy import REFUSAL_NOTES, RunFreely, ToolRefusal
from mcp.models import MCPServer
from users.constants import AuthSourceChoice, InteractionMode
from users.models import User
from workflows.handlers.step_handler import StepNodeHandler

TOOL = "slack__post_message"
HELD_SEARCH = {ProviderTool.WEB_SEARCH: HeldTool({"type": "web_search"})}


class _OneToolThenAnswer:
    """Calls the tool while it may, then answers."""

    def __init__(self, rounds=1, call_id="call-{}"):
        self.rounds = rounds
        self.call_id = call_id
        self.seen = []

    async def prepare_chat(self, request, messages=None):
        return SimpleNamespace(
            messages=[{"role": "user", "content": "post it"}],
            tools=[{"name": TOOL}],
            memory_context=[],
            context_trace=None,
            ai_service=SimpleNamespace(billing_mode="wallet"),
            held_tools={},
        )

    async def stream_round(self, prepared, messages, tools, allow_tool_calls=True):
        self.seen.append(list(messages))
        if allow_tool_calls and len(self.seen) <= self.rounds:
            call = ToolCallRequest(
                id=self.call_id.format(len(self.seen)),
                name=TOOL,
                arguments='{"text": "hi"}',
            )
            yield LLMStreamEvent.tool_call_ready(call)
            return
        yield LLMStreamEvent.text_delta("Done.")


class _Scripted(_OneToolThenAnswer):
    """Makes these calls round by round while it may, then answers. The id of a
    call is c, its round and its place in it: c10 is the first call of round 1."""

    def __init__(self, *script, held_tools=None, not_offered=()):
        super().__init__()
        self.script = script
        self.not_offered = not_offered
        self.held_tools = held_tools or {}

    async def prepare_chat(self, request, messages=None):
        prepared = await super().prepare_chat(request, messages)
        prepared.held_tools = self.held_tools
        prepared.tools = [
            {"type": "function", "function": {"name": name}}
            for names in self.script
            for name in names
            if name not in self.not_offered
        ]
        return prepared

    async def stream_round(self, prepared, messages, tools, allow_tool_calls=True):
        self.seen.append(list(messages))
        self.may_call = allow_tool_calls
        number = len(self.seen)
        if not allow_tool_calls or number > len(self.script):
            yield LLMStreamEvent.text_delta("Done.")
            return
        for place, name in enumerate(self.script[number - 1]):
            yield LLMStreamEvent.tool_call_ready(
                ToolCallRequest(
                    id=f"c{number}{place}", name=name, arguments='{"query": "x"}'
                )
            )


class _BreaksOffOnce(_Scripted):
    """Reaches its token limit inside the call of the first round."""

    async def stream_round(self, prepared, messages, tools, allow_tool_calls=True):
        stream = super().stream_round(prepared, messages, tools, allow_tool_calls)
        async for event in stream:
            if event.tool_call and len(self.seen) == 1:
                call = replace(event.tool_call, arguments='{"query": "x')
                yield LLMStreamEvent.out_of_tokens()
                event = LLMStreamEvent.tool_call_ready(call)
            yield event


def _asks_for_web_search():
    return _Scripted(["use_web_search"], held_tools=HELD_SEARCH)


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
@patch.object(interaction_policy, "TOOL_APPROVAL_POLL_SECONDS", 0.01)
@patch.object(generation_registry, "LIVE_TTL_SECONDS", 60)
class InteractionModeTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="modes@example.test", password="test-only"
        )
        self.chat = Conversation.active_objects.create(user=self.user, title="Modes")
        self.reply = Message.active_objects.create(
            conversation=self.chat, sender_type=SenderType.AI_ASSISTANT, message=""
        )
        executor = patch(
            "conversations.services.tool_execution_service.mcp_tool_executor"
        ).start()
        self.run_tool = executor.execute_tool_call = AsyncMock(
            return_value={"content": [{"type": "text", "text": "posted"}]}
        )
        self.read_only = patch.object(
            interaction_policy.mcp_tool_executor,
            "is_read_only",
            AsyncMock(return_value=False),
        ).start()
        self.addCleanup(patch.stopall)

    def set_mode(self, *, default=None, chat=None):
        if default:
            User.objects.filter(pk=self.user.pk).update(interaction_mode=default)
        Conversation.active_objects.filter(pk=self.chat.pk).update(
            interaction_mode=chat
        )

    async def start(self, llm=None, policy=None):
        await generation_registry.mark_live(self.reply.id, self.chat.id)
        self.sent = []
        self.card_shown = asyncio.Event()
        self.llm = llm or _OneToolThenAnswer()

        async def send(payload):
            self.sent.append(payload)
            if payload["type"] == "tool_call_awaiting_approval":
                self.card_shown.set()

        binding = ChatToolLoopBinding(
            message_obj=self.reply,
            conversation=self.chat,
            user=self.user,
            llm=SimpleNamespace(),
            send_callback=send,
            billing_service=SimpleNamespace(
                check_streaming_credit_usage=AsyncMock(return_value=(True, None))
            ),
            policy=policy or ChatToolPolicy(self.reply, self.chat, self.user),
        )
        return asyncio.create_task(
            ToolLoopService(self.llm).run(
                request=SimpleNamespace(), binding=binding, retrieval_scope=None
            )
        )

    async def wait_for_card(self):
        await asyncio.wait_for(self.card_shown.wait(), timeout=30)

    async def answer(self, decision, conversation=None, call_id="call-1", **changes):
        await sync_to_async(answer_tool_approvals)(
            conversation or self.chat,
            self.reply.id,
            {call_id: {"decision": decision, **changes}},
        )

    async def approve_card(self, *call_ids):
        await self.wait_for_card()
        self.card_shown.clear()
        await sync_to_async(answer_tool_approvals)(
            self.chat,
            self.reply.id,
            {each: {"decision": ToolApprovalDecision.APPROVE} for each in call_ids},
        )

    async def stop(self, turn):
        """Cancel the turn, then close it the way its coordinator does."""
        turn.cancel()
        result = await turn
        coordinator = MessageCoordinator(
            conversation=self.chat, user=self.user, send_callback=AsyncMock()
        )
        coordinator.send = AsyncMock()
        await coordinator._settle_open_calls([self.reply.id])
        self.settled = [call.args[0] for call in coordinator.send.await_args_list]
        return result

    async def row(self):
        return await MessageToolCall.objects.aget(message=self.reply)

    async def test_augmented_runs_the_tool_only_after_approval(self):
        turn = await self.start()
        await self.wait_for_card()
        self.assertEqual(
            (await self.row()).status, ToolCallStatus.AWAITING_CONFIRMATION
        )
        self.run_tool.assert_not_awaited()

        await self.answer(ToolApprovalDecision.APPROVE)
        result = await turn

        self.run_tool.assert_awaited_once()
        self.assertEqual(result.text, "Done.")
        self.assertEqual((await self.row()).status, ToolCallStatus.COMPLETED)

    async def test_skipped_tool_never_runs_and_the_model_is_told(self):
        turn = await self.start()
        await self.wait_for_card()
        await self.answer(ToolApprovalDecision.SKIP)
        await turn

        self.run_tool.assert_not_awaited()
        self.assertEqual(
            self.llm.seen[1][-1]["content"], REFUSAL_NOTES[ToolRefusal.SKIPPED]
        )
        row = await self.row()
        self.assertEqual(row.status, ToolCallStatus.CANCELLED)
        self.assertIn(
            "Not run", build_history_tool_turns(self.reply.id, [row])[-1]["content"]
        )

    async def test_approving_in_chat_stops_asking_for_that_tool(self):
        turn = await self.start(_OneToolThenAnswer(rounds=2))
        await self.wait_for_card()
        await self.answer(ToolApprovalDecision.APPROVE_IN_CHAT)
        await turn

        self.assertEqual(self.run_tool.await_count, 2)
        await self.chat.arefresh_from_db()
        self.assertEqual(self.chat.approved_tools, [TOOL])

    async def start_two_at_once(self):
        """One step with two calls, which the provider gave no ids."""

        class TwoAtOnce(_OneToolThenAnswer):
            async def stream_round(self, prepared, messages, tools, **_):
                self.seen.append(list(messages))
                if len(self.seen) > 1:
                    yield LLMStreamEvent.text_delta("Done.")
                    return
                for text in ("first", "second"):
                    yield LLMStreamEvent.tool_call_start("", TOOL)
                    yield LLMStreamEvent.tool_call_ready(
                        ToolCallRequest(
                            id="", name=TOOL, arguments=json.dumps({"text": text})
                        )
                    )

        turn = await self.start(TwoAtOnce())
        await self.wait_for_card()
        calls = [
            payload["toolCallId"]
            for payload in self.sent
            if payload["type"] == "tool_call_awaiting_approval"
        ]
        return turn, calls

    async def saved_calls(self):
        return [
            (row.arguments["text"], row.status)
            async for row in MessageToolCall.objects.order_by("id")
        ]

    async def test_calls_in_one_step_are_asked_together_and_answered_apart(self):
        turn, (first, second) = await self.start_two_at_once()
        with self.assertRaises(ToolApprovalClosed):
            await sync_to_async(answer_tool_approvals)(
                self.chat,
                self.reply.id,
                {
                    first: {"decision": ToolApprovalDecision.APPROVE},
                    "gone": {"decision": ToolApprovalDecision.APPROVE},
                },
            )
        self.assertEqual(
            await self.saved_calls(),
            [
                ("first", ToolCallStatus.AWAITING_CONFIRMATION),
                ("second", ToolCallStatus.AWAITING_CONFIRMATION),
            ],
        )

        with patch("conversations.services.tool_approval_service.announce") as settled:
            await self.answer(ToolApprovalDecision.SKIP, call_id=first)
            settled.assert_not_called()
            await self.answer(ToolApprovalDecision.APPROVE, call_id=second)
            settled.assert_called_once()
        await turn

        self.assertEqual(
            await self.saved_calls(),
            [
                ("first", ToolCallStatus.CANCELLED),
                ("second", ToolCallStatus.COMPLETED),
            ],
        )
        self.run_tool.assert_awaited_once()

    async def test_stop_tells_a_running_call_from_one_still_to_run(self):
        started = asyncio.Event()

        async def hang(*_, **__):
            started.set()
            await asyncio.Event().wait()

        self.run_tool.side_effect = hang
        turn, calls = await self.start_two_at_once()
        await sync_to_async(answer_tool_approvals)(
            self.chat,
            self.reply.id,
            {call: {"decision": ToolApprovalDecision.APPROVE} for call in calls},
        )
        await started.wait()
        await self.stop(turn)

        self.assertEqual(
            await self.saved_calls(),
            [("first", ToolCallStatus.FAILED), ("second", ToolCallStatus.CANCELLED)],
        )

    async def test_a_changed_call_runs_as_changed_and_the_model_is_told(self):
        turn = await self.start()
        await self.wait_for_card()
        await self.answer(
            ToolApprovalDecision.APPROVE, arguments={"channel_id": "C1", "text": "yo"}
        )
        await turn

        changed = {"channel_id": "C1", "text": "yo"}
        self.assertEqual(self.run_tool.await_args.kwargs["arguments"], changed)
        self.assertIn('"channel_id": "C1"', self.llm.seen[1][-1]["content"])
        running = next(
            payload for payload in self.sent if payload["type"] == "tool_call_executing"
        )
        # The service's own names, not the client's casing.
        self.assertEqual(running["arguments"], changed)

    async def test_moving_to_a_mode_that_asks_covers_the_rest_of_the_round(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.AUTOMATED)

        async def first_call(*_, **__):
            await sync_to_async(self.set_mode)(chat=InteractionMode.AUGMENTED)
            return {"content": [{"type": "text", "text": "posted"}]}

        self.run_tool.side_effect = first_call
        turn, (second,) = await self.start_two_at_once()
        self.run_tool.assert_awaited_once()
        await self.answer(ToolApprovalDecision.SKIP, call_id=second)
        await turn
        self.run_tool.assert_awaited_once()

    async def test_an_approved_request_releases_the_tool_in_the_same_reply(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(_asks_for_web_search())
        await self.wait_for_card()
        await self.answer(ToolApprovalDecision.APPROVE, call_id="c10")
        await turn

        # Asking is not the reply's one action: the model may still use the tool.
        self.assertTrue(self.llm.may_call)
        self.assertEqual(
            released_tools(self.llm.seen[-1]),
            {ProviderTool.WEB_SEARCH: {"type": "web_search"}},
        )
        await self.chat.arefresh_from_db()
        self.assertEqual(self.chat.manual_tools, [])

    async def test_a_skipped_request_releases_nothing(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(_asks_for_web_search())
        await self.wait_for_card()
        await self.answer(ToolApprovalDecision.SKIP, call_id="c10")
        await turn
        self.assertEqual(released_tools(self.llm.seen[-1]), {})

    async def test_always_approving_a_request_turns_the_tool_on_for_the_chat(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(_asks_for_web_search())
        await self.wait_for_card()
        await self.answer(ToolApprovalDecision.APPROVE_IN_CHAT, call_id="c10")
        await turn
        await self.chat.arefresh_from_db()
        self.assertEqual(self.chat.manual_tools, [ProviderTool.WEB_SEARCH])
        self.assertEqual(self.chat.approved_tools, [])

    async def test_a_tool_is_asked_for_and_released_once_in_a_reply(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(
            _Scripted(
                ["use_web_search", "use_web_search"],
                ["use_web_search"],
                # This turn never held it.
                ["use_code_sandbox"],
                held_tools=HELD_SEARCH,
            )
        )
        await self.approve_card("c10", "c11")
        await turn

        self.assertEqual(
            released_tools(self.llm.seen[-1]),
            {ProviderTool.WEB_SEARCH: {"type": "web_search"}},
        )
        told = {
            m["tool_call_id"]: m["content"]
            for m in self.llm.seen[-1]
            if m["role"] == "tool"
        }
        self.assertEqual(told["c20"], NOTHING_TO_ASK_NOTE)
        self.assertEqual(told["c30"], NOTHING_TO_ASK_NOTE)
        shown = [e for e in self.sent if e["type"] == "tool_call_awaiting_approval"]
        self.assertEqual(len(shown), 2)

    async def test_manual_counts_actions_across_the_rounds_of_a_reply(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(
            _Scripted(["use_web_search", TOOL], [TOOL], held_tools=HELD_SEARCH)
        )
        await self.approve_card("c10", "c11")
        await turn
        self.run_tool.assert_awaited_once()
        refused = await MessageToolCall.objects.aget(tool_call_id="c20")
        self.assertEqual(refused.error, str(ToolRefusal.NEXT_STEP.label))

    async def test_a_call_that_broke_off_asks_nobody_and_is_no_action(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(_BreaksOffOnce([TOOL], [TOOL]))
        await self.approve_card("c20")
        await turn
        self.run_tool.assert_awaited_once()
        self.assertEqual(
            self.llm.seen[1][-1]["content"], REFUSAL_NOTES[ToolRefusal.CUT_OFF]
        )

    async def test_manual_does_not_count_a_services_setup_tools(self):
        await MCPServer.all_objects.acreate(
            name="Slack", slug="slack", command="", setup_tools=["find_tools"]
        )
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(_Scripted(["slack__find_tools"], [TOOL], [TOOL]))
        # Setup still asks: only the count of actions leaves it out.
        await self.approve_card("c10")
        await self.approve_card("c20")
        await turn
        self.assertEqual(self.run_tool.await_count, 2)
        self.assertIn(
            "only prepare: slack__find_tools.", str(self.llm.seen[0][0]["content"])
        )
        self.assertFalse(self.llm.may_call)

    async def test_manual_does_not_count_a_call_to_a_tool_nobody_offered(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(
            _Scripted(["create_chart"], [TOOL], not_offered=("create_chart",))
        )
        await self.approve_card("c20")
        await turn
        self.run_tool.assert_awaited_once()

    async def test_manual_does_not_count_reading_a_skill(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(_Scripted(["use_skill"], ["make"], ["change"]))
        await turn
        called = MessageToolCall.objects.order_by("id").values_list("tool_name")
        self.assertEqual([name async for name, in called], ["use_skill", "make"])
        self.assertFalse(self.llm.may_call)

    async def test_no_note_comes_between_our_results_and_claudes_waiting_call(self):
        class SearchesBeside(_Scripted):
            async def stream_round(self, *args, **kwargs):
                if not self.seen:
                    yield LLMStreamEvent.usage_frame(
                        {"stop_reason": "tool_use", "waiting_server_calls": [{}]}
                    )
                async for event in super().stream_round(*args, **kwargs):
                    yield event

        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(SearchesBeside([TOOL], [TOOL]))
        await self.approve_card("c10")
        await turn
        # Together they are the reply's one action, so ours ran and nothing follows.
        self.run_tool.assert_awaited_once()
        self.assertEqual(self.llm.seen[-1][-1]["role"], "tool")
        self.assertFalse(self.llm.may_call)

    async def test_a_gateways_long_call_id_can_be_approved(self):
        call_id = f"call_1__thought__{secrets.token_urlsafe(6000)}"
        await sync_to_async(self.set_mode)(chat=InteractionMode.AUGMENTED)
        turn = await self.start(_OneToolThenAnswer(call_id=call_id))
        await self.approve_card(call_id)
        await turn
        self.assertEqual((await self.row()).status, ToolCallStatus.COMPLETED)

    async def test_a_panel_in_manual_says_which_tools_are_off(self):
        policy = EnsembleToolPolicy(self.chat, self.user)
        await sync_to_async(self.set_mode)(chat=InteractionMode.AUGMENTED)
        self.assertIsNone(await policy.opening_note([]))
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        await Conversation.active_objects.filter(pk=self.chat.pk).aupdate(
            manual_tools=[ProviderTool.WEB_SEARCH]
        )
        note = await policy.opening_note([])
        self.assertIn(ProviderTool.WEB_FETCH.label, note)
        self.assertNotIn(ProviderTool.WEB_SEARCH.label, note)

    async def finished_turn(self, **outcome):
        """What the user gets when the model's reply ends with ``outcome``."""
        coordinator = MessageCoordinator(
            conversation=self.chat, user=self.user, send_callback=AsyncMock()
        )
        coordinator.platform = AuthSourceChoice.DARE
        coordinator.tool_loop_service.run = AsyncMock(
            return_value=ToolLoopResult(**outcome)
        )
        with patch.object(
            coordinator, "_finalize_message", AsyncMock()
        ) as finalize, patch.object(coordinator, "_enqueue_memory_writer", AsyncMock()):
            await coordinator.stream_ai_response(
                {"message": "hi"}, self.reply, llm=None
            )
        return finalize.await_args.kwargs["ai_response"], self.reply.next_action

    async def test_the_next_step_becomes_the_button(self):
        marked = "<dare-next-step>Get the posts</dare-next-step>"
        step = {"kind": NextActionKind.NEXT_STEP, "step": "Get the posts"}
        self.assertEqual(
            await self.finished_turn(text=f"Found 3.\n\n{marked}"), ("Found 3.", step)
        )
        self.assertEqual(
            await self.finished_turn(text=f"Found 3.\n{marked}", rounds_capped=True),
            ("Found 3.", {**step, "kind": NextActionKind.CARRY_ON}),
        )
        # A reply that is nothing but its next step is still a reply.
        text, action = await self.finished_turn(text=marked)
        self.assertEqual((text, action), (str(ONLY_A_NEXT_STEP), step))

    def test_only_the_owner_can_dismiss_the_button(self):
        Message.active_objects.filter(pk=self.reply.pk).update(
            next_action={"kind": "next_step", "step": "Get the posts"}
        )
        url = f"/api/messages/{self.reply.pk}/next-action/"
        client = APIClient()
        self.assertEqual(client.delete(url).status_code, 401)
        client.force_authenticate(
            User.objects.create_user(email="n@example.test", password="test-only")
        )
        self.assertEqual(client.delete(url).status_code, 404)
        client.force_authenticate(self.user)
        self.assertEqual(client.delete(url).status_code, 204)
        self.reply.refresh_from_db()
        self.assertIsNone(self.reply.next_action)

    async def test_unanswered_card_expires_without_running(self):
        with patch.object(interaction_policy, "TOOL_APPROVAL_TIMEOUT_SECONDS", 0):
            result = await (await self.start())
        self.run_tool.assert_not_awaited()
        self.assertEqual(result.text, "Done.")
        self.assertEqual((await self.row()).error, str(ToolRefusal.EXPIRED.label))

    async def test_stop_while_waiting_closes_the_card(self):
        turn = await self.start()
        await self.wait_for_card()
        result = await self.stop(turn)

        self.assertTrue(result.cancelled)
        self.run_tool.assert_not_awaited()
        self.assertEqual((await self.row()).status, ToolCallStatus.CANCELLED)
        self.assertEqual(self.settled[0]["status"], ToolCallStatus.CANCELLED)
        with self.assertRaises(ToolApprovalClosed):
            await self.answer(ToolApprovalDecision.APPROVE)

    async def test_stop_right_after_approving_leaves_nothing_open(self):
        # The turn has not looked at the answer yet when Stop arrives.
        with patch.object(interaction_policy, "TOOL_APPROVAL_POLL_SECONDS", 3600):
            turn = await self.start()
            await self.wait_for_card()
            await self.answer(ToolApprovalDecision.APPROVE)
            await self.stop(turn)

        self.run_tool.assert_not_awaited()
        self.assertEqual((await self.row()).status, ToolCallStatus.CANCELLED)

    async def test_stop_while_running_says_it_may_have_taken_effect(self):
        started = asyncio.Event()

        async def hang(*_, **__):
            started.set()
            await asyncio.Event().wait()

        self.run_tool.side_effect = hang
        await sync_to_async(self.set_mode)(chat=InteractionMode.AUTOMATED)
        turn = await self.start()
        await started.wait()
        turn.cancel()
        await turn
        row = await self.row()
        self.assertEqual(row.status, ToolCallStatus.FAILED)
        self.assertIn("may still have taken effect", row.error)

    async def test_approval_after_the_turn_died_is_refused(self):
        await MessageToolCall.objects.acreate(
            message=self.reply,
            tool_call_id="call-1",
            server_slug="slack",
            tool_name=TOOL,
            status=ToolCallStatus.AWAITING_CONFIRMATION,
        )
        with self.assertRaises(ToolApprovalClosed):
            await self.answer(ToolApprovalDecision.APPROVE)
        self.assertEqual((await self.row()).status, ToolCallStatus.CANCELLED)

    async def test_answer_must_name_the_calls_own_chat(self):
        other = await Conversation.active_objects.acreate(user=self.user, title="Other")
        turn = await self.start()
        await self.wait_for_card()
        with self.assertRaises(ToolApprovalClosed):
            await self.answer(ToolApprovalDecision.APPROVE, conversation=other)
        self.run_tool.assert_not_awaited()
        await self.answer(ToolApprovalDecision.SKIP)
        await turn

    async def test_automated_does_not_ask(self):
        await sync_to_async(self.set_mode)(default=InteractionMode.AUTOMATED)
        await (await self.start())
        self.run_tool.assert_awaited_once()

    async def test_the_mode_asks_even_for_a_read_only_tool(self):
        self.read_only.return_value = True
        for mode in (InteractionMode.MANUAL, InteractionMode.AUGMENTED):
            with self.subTest(mode=mode):
                await sync_to_async(self.set_mode)(chat=mode)
                turn = await self.start()
                await self.wait_for_card()
                await self.stop(turn)
        self.run_tool.assert_not_awaited()

    async def test_chat_mode_wins_over_the_default(self):
        await sync_to_async(self.set_mode)(
            default=InteractionMode.AUTOMATED, chat=InteractionMode.MANUAL
        )
        turn = await self.start(_OneToolThenAnswer(rounds=3))
        await self.wait_for_card()
        await self.answer(ToolApprovalDecision.APPROVE)
        await turn

        self.assertIn(MANUAL_OPENING_NOTE, self.llm.seen[0][0]["content"])
        # Manual: one step, then the model answers however much it wanted more.
        self.run_tool.assert_awaited_once()
        self.assertIn(MANUAL_STEP_NOTE, self.llm.seen[-1][-1]["content"])

    async def test_manual_does_not_count_a_look_at_saved_results(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(_Scripted([SEARCH_TOOL_RESULTS], [TOOL], [TOOL]))
        await self.approve_card("c20")
        await turn

        self.run_tool.assert_awaited_once()
        self.assertIn(MANUAL_STEP_NOTE, self.llm.seen[-1][-1]["content"])

    async def test_manual_stops_after_the_providers_own_search(self):
        class SearchThenCall(_OneToolThenAnswer):
            async def stream_round(self, *args, **kwargs):
                if not self.seen:
                    yield LLMStreamEvent.usage_frame({"hosted_tool_ran": True})
                async for event in super().stream_round(*args, **kwargs):
                    yield event

        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        await (await self.start(SearchThenCall()))

        self.run_tool.assert_not_awaited()
        self.assertFalse(self.card_shown.is_set())
        self.assertEqual((await self.row()).error, str(ToolRefusal.NEXT_STEP.label))
        self.assertIn(MANUAL_STEP_NOTE, self.llm.seen[-1][-1]["content"])

        await MessageToolCall.objects.all().adelete()
        await sync_to_async(self.set_mode)(chat=InteractionMode.AUTOMATED)
        await (await self.start(SearchThenCall()))
        self.run_tool.assert_awaited_once()

    async def provider_tools_in_turn(self, platform=AuthSourceChoice.DARE):
        """The provider tools a turn asks for when the chat has all of them on."""
        asked = {}

        def capture(*, message_data, **kwargs):
            asked.update(message_data)
            raise RuntimeError("The request is all this test needs.")

        coordinator = MessageCoordinator(
            conversation=self.chat, user=self.user, send_callback=AsyncMock()
        )
        coordinator.platform = platform
        with patch(
            "conversations.services.message_coordinator.LLMQueryRequestBuilder"
            ".from_message_data",
            side_effect=capture,
        ), patch.object(coordinator, "_finalize_message", AsyncMock()):
            await coordinator.stream_ai_response(
                {"message": "hi", **{tool.turn_key: True for tool in ProviderTool}},
                self.reply,
                llm=None,
            )
        return {tool for tool in ProviderTool if asked[tool.turn_key]}

    async def test_manual_runs_only_the_provider_tools_turned_on_for_it(self):
        everything = set(ProviderTool)
        self.assertEqual(await self.provider_tools_in_turn(), everything)

        # Manual as the user's default, which the chat only follows.
        await sync_to_async(self.set_mode)(default=InteractionMode.MANUAL)
        self.assertEqual(await self.provider_tools_in_turn(), set())
        self.assertEqual(
            await self.provider_tools_in_turn(AuthSourceChoice.SOCRATIC_BOTS),
            everything,
        )

        await Conversation.active_objects.filter(pk=self.chat.pk).aupdate(
            manual_tools=[ProviderTool.WEB_SEARCH]
        )
        self.assertEqual(await self.provider_tools_in_turn(), {ProviderTool.WEB_SEARCH})
        await sync_to_async(self.set_mode)(chat=InteractionMode.AUGMENTED)
        self.assertEqual(await self.provider_tools_in_turn(), everything)

    async def test_leaving_manual_keeps_a_tool_the_chat_has_off_behind_the_card(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        for on, asks in ((True, False), (False, True)):
            with self.subTest(web_search_on=on):
                await MessageToolCall.objects.all().adelete()
                llm = _asks_for_web_search()
                stream = llm.stream_round

                async def leave_first(*args, stream=stream, on=on, **kwargs):
                    await Conversation.active_objects.filter(pk=self.chat.pk).aupdate(
                        interaction_mode=InteractionMode.AUTOMATED,
                        web_search_enabled=on,
                    )
                    async for event in stream(*args, **kwargs):
                        yield event

                llm.stream_round = leave_first
                turn = await self.start(llm)
                if asks:
                    await self.wait_for_card()
                    await self.answer(ToolApprovalDecision.SKIP, call_id="c10")
                await turn
                self.assertEqual(self.card_shown.is_set(), asks)

    def test_manual_holds_back_what_is_not_turned_on(self):
        def held(mode, **payload):
            self.set_mode(chat=mode)
            message_data = {tool.turn_key: True for tool in ProviderTool} | payload
            return hold_manual_tools(self.chat, message_data)

        Conversation.active_objects.filter(pk=self.chat.pk).update(
            manual_tools=[ProviderTool.WEB_SEARCH]
        )
        self.assertEqual(held(InteractionMode.AUTOMATED), ())
        self.assertEqual(
            held(InteractionMode.MANUAL),
            (ProviderTool.WEB_FETCH, ProviderTool.CODE_SANDBOX),
        )
        # An assessment that leaves a tool out sends no switch for it.
        self.chat.assessment_id = 1
        self.assertEqual(hold_manual_tools(self.chat, {}), ())

    async def test_panel_only_runs_tools_known_to_change_nothing(self):
        panel = EnsembleToolPolicy(self.chat, self.user)
        # Neither the mode nor an earlier approval lets several models repeat it.
        await sync_to_async(self.set_mode)(chat=InteractionMode.AUTOMATED)
        await Conversation.active_objects.filter(pk=self.chat.pk).aupdate(
            approved_tools=[TOOL]
        )
        await (await self.start(policy=panel))
        self.run_tool.assert_not_awaited()
        self.assertEqual((await self.row()).status, ToolCallStatus.CANCELLED)

        self.read_only.return_value = True
        await (await self.start(policy=panel))
        self.run_tool.assert_awaited_once()

    def test_dead_turn_leaves_no_open_calls(self):
        for index, status in enumerate(
            (ToolCallStatus.AWAITING_CONFIRMATION, ToolCallStatus.EXECUTING)
        ):
            MessageToolCall.objects.create(
                message=self.reply,
                tool_call_id=f"c{index}",
                server_slug="slack",
                tool_name=TOOL,
                status=status,
            )
        settle_open_calls([self.reply.id])
        self.assertEqual(
            list(
                self.reply.mcp_tool_calls.order_by("tool_call_id").values_list(
                    "status", flat=True
                )
            ),
            [ToolCallStatus.CANCELLED, ToolCallStatus.FAILED],
        )

    def test_only_dare_chats_with_a_user_ask(self):
        def policy(user, platform):
            coordinator = MessageCoordinator(
                conversation=self.chat, user=user, send_callback=AsyncMock()
            )
            coordinator.platform = platform
            return coordinator._tool_policy(self.reply)

        dare, bots = AuthSourceChoice.DARE, AuthSourceChoice.SOCRATIC_BOTS

        def seat_policy(turn):
            return StepNodeHandler._tool_policy(SimpleNamespace(turn=turn))

        def turn(platform):
            return SimpleNamespace(
                conversation=self.chat, user=self.user, platform=platform
            )

        self.assertIsInstance(seat_policy(turn(dare)), EnsembleToolPolicy)
        self.assertIsInstance(seat_policy(turn(bots)), RunFreely)
        self.assertIsInstance(seat_policy(None), RunFreely)
        self.assertIsInstance(policy(self.user, dare), ChatToolPolicy)
        self.assertIsInstance(policy(self.user, bots), RunFreely)
        self.assertIsInstance(policy(None, dare), RunFreely)

    def test_fork_by_someone_else_drops_the_mode_but_a_copy_keeps_it(self):
        self.set_mode(chat=InteractionMode.AUTOMATED)
        self.chat.refresh_from_db()
        other = User.objects.create_user(email="o@example.test", password="test-only")
        self.assertIsNone(self.chat.clone(user=other).interaction_mode)
        self.assertEqual(self.chat.clone().interaction_mode, InteractionMode.AUTOMATED)

    async def test_only_the_owner_can_answer_over_the_socket(self):
        stranger = await sync_to_async(User.objects.create_user)(
            email="stranger@example.test", password="test-only"
        )
        namespace = ChatNamespace()
        namespace.sessions = {
            "owner": {"user": self.user},
            "stranger": {"user": stranger},
            "visitor": {"user": None},
        }
        answer = {
            "conversationId": self.chat.conversation_id,
            "messageId": self.reply.id,
            "answers": [
                {"toolCallId": "call-1", "decision": ToolApprovalDecision.APPROVE}
            ],
        }
        unknown = [{"toolCallId": "call-1", "decision": "anything"}]
        turn = await self.start()
        await self.wait_for_card()

        for sid, data in (
            ("visitor", answer),
            ("stranger", answer),
            ("owner", {**answer, "answers": unknown}),
        ):
            self.assertIn("error", await namespace.on_respond_tool_approval(sid, data))
        self.assertEqual(
            (await self.row()).status, ToolCallStatus.AWAITING_CONFIRMATION
        )

        with patch("conversations.namespaces.chat.sio.emit", AsyncMock()) as emit:
            self.assertEqual(
                await namespace.on_respond_tool_approval("owner", answer),
                {"success": True},
            )
        # Every tab with the chat open learns it, not only the one that answered.
        told = emit.await_args.args[1]
        self.assertEqual(told["type"], "tool_approvals_answered")
        self.assertEqual(told["calls"][0]["status"], ToolCallStatus.PENDING)
        await turn
        self.run_tool.assert_awaited_once()

    def test_the_api_saves_a_known_mode_for_the_owner_only(self):
        url = f"/api/conversations/{self.chat.conversation_id}/"
        client = APIClient()
        client.force_authenticate(self.user)

        saved = client.patch(url, {"interactionMode": "manual"}, format="json")
        self.assertEqual(saved.json()["interactionMode"], InteractionMode.MANUAL)
        cleared = client.patch(url, {"interactionMode": None}, format="json")
        self.assertIsNone(cleared.json()["interactionMode"])
        unknown = client.patch(url, {"interactionMode": "reckless"}, format="json")
        self.assertEqual(unknown.status_code, 400)

        turned_on = client.patch(url, {"manualTools": ["web_search"]}, format="json")
        self.assertEqual(turned_on.json()["manualTools"], ["web_search"])
        unknown = client.patch(url, {"manualTools": ["shell"]}, format="json")
        self.assertEqual(unknown.status_code, 400)

        other = User.objects.create_user(email="o@example.test", password="test-only")
        shown = ConversationSerializer(
            self.chat, context={"request": SimpleNamespace(user=other)}
        ).data
        self.assertNotIn("approved_tools", shown)

        client.force_authenticate(other)
        foreign = client.patch(url, {"interactionMode": "automated"}, format="json")
        self.assertEqual(foreign.status_code, 404)
