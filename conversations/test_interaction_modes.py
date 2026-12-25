import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from asgiref.sync import sync_to_async
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from conversations.constants import (
    SEARCH_TOOL_RESULTS,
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
    next_action,
    settle_open_calls,
)
from conversations.services.message_coordinator import MessageCoordinator
from conversations.services.tool_approval_service import (
    ToolApprovalClosed,
    answer_tool_approvals,
)
from conversations.services.tool_loop_binding import ChatToolLoopBinding
from conversations.services.tool_loop_service import ToolLoopService
from core.services.dtos import LLMStreamEvent, ToolCallRequest
from core.services.llm_helpers.tool_turn_helpers import build_history_tool_turns
from core.services.tool_loop.policy import REFUSAL_NOTES, RunFreely, ToolRefusal
from core.services.tool_loop.reply_tags import TURN_ON_TAG
from users.constants import AuthSourceChoice, InteractionMode
from users.models import User
from workflows.handlers.step_handler import StepNodeHandler

TOOL = "slack__post_message"


class _OneToolThenAnswer:
    """Calls the tool while it may, then answers."""

    def __init__(self, rounds=1):
        self.rounds = rounds
        self.seen = []

    async def prepare_chat(self, request, messages=None):
        return SimpleNamespace(
            messages=[{"role": "user", "content": "post it"}],
            tools=[{"name": TOOL}],
            memory_context=[],
            context_trace=None,
        )

    async def stream_round(self, prepared, messages, tools, allow_tool_calls=True):
        self.seen.append(list(messages))
        if allow_tool_calls and len(self.seen) <= self.rounds:
            call = ToolCallRequest(
                id=f"call-{len(self.seen)}", name=TOOL, arguments='{"text": "hi"}'
            )
            yield LLMStreamEvent.tool_call_ready(call)
            return
        yield LLMStreamEvent.text_delta("Done.")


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

        await sync_to_async(answer_tool_approvals)(
            self.chat,
            self.reply.id,
            {
                first: {"decision": ToolApprovalDecision.SKIP},
                second: {"decision": ToolApprovalDecision.APPROVE},
            },
        )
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

    async def finished_reply(self, *chunks):
        """The reply a client gets when the model streams ``chunks``."""

        class Answers(_OneToolThenAnswer):
            async def stream_round(self, *args, **kwargs):
                for chunk in chunks:
                    yield LLMStreamEvent.text_delta(chunk)

        result = await (await self.start(Answers()))
        shown = [each["message"] for each in self.sent if each["type"] == "ai_stream"]
        return result, shown

    async def test_the_next_step_reaches_the_user_as_a_button_not_as_text(self):
        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        result, shown = await self.finished_reply(
            "Found 3. a < b\n\n<dare-n", "ext-step>Get the posts</dare-next", "-step>"
        )
        self.assertEqual(result.text, "Found 3. a < b")
        self.assertEqual(set(shown), {"Found 3. a < b"})

        def button(tags, capped=False):
            return sync_to_async(next_action)(self.chat.pk, tags, capped)

        step = {"kind": "next_step", "step": "Get the posts"}
        self.assertEqual(await button(result.reply_tags), step)
        self.assertEqual(
            await button(result.reply_tags, capped=True), {**step, "kind": "carry_on"}
        )
        self.assertIsNone(await button({}))

        off = {TURN_ON_TAG: "web_search"}
        self.assertEqual(
            await button(off), {"kind": "turn_on", "tool": ProviderTool.WEB_SEARCH}
        )
        self.assertIsNone(await button({TURN_ON_TAG: "shell"}))
        await Conversation.active_objects.filter(pk=self.chat.pk).aupdate(
            manual_tools=[ProviderTool.WEB_SEARCH]
        )
        self.assertIsNone(await button(off))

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
        class LookThenCall(_OneToolThenAnswer):
            async def stream_round(self, prepared, messages, tools, **kwargs):
                if not self.seen:
                    self.seen.append(list(messages))
                    yield LLMStreamEvent.tool_call_ready(
                        ToolCallRequest(
                            id="look",
                            name=SEARCH_TOOL_RESULTS,
                            arguments='{"query": "endpoint"}',
                        )
                    )
                    return
                async for event in super().stream_round(
                    prepared, messages, tools, **kwargs
                ):
                    yield event

        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        turn = await self.start(LookThenCall(rounds=4))
        await self.wait_for_card()
        await self.answer(ToolApprovalDecision.APPROVE, call_id="call-2")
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

    async def test_manual_tells_the_model_which_tools_are_off(self):
        policy = ChatToolPolicy(self.reply, self.chat, self.user)
        self.assertIsNone(await policy.opening_note(has_tools=False))

        await sync_to_async(self.set_mode)(chat=InteractionMode.MANUAL)
        await Conversation.active_objects.filter(pk=self.chat.pk).aupdate(
            manual_tools=[ProviderTool.WEB_SEARCH]
        )
        note = await policy.opening_note(has_tools=False)
        self.assertIn("has not turned on: Web Fetch, Code sandbox.", note)
        self.assertNotIn(MANUAL_OPENING_NOTE, note)
        self.assertIn(MANUAL_OPENING_NOTE, await policy.opening_note(has_tools=True))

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

        self.assertEqual(
            await namespace.on_respond_tool_approval("owner", answer),
            {"success": True},
        )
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

        client.force_authenticate(
            User.objects.create_user(email="o@example.test", password="test-only")
        )
        foreign = client.patch(url, {"interactionMode": "automated"}, format="json")
        self.assertEqual(foreign.status_code, 404)
