# Tool loop

Read this before you touch anything in the `socket → coordinator → loop → provider` path. It shows how a chat message flows from the socket to the LLM and back when tools are involved: the **bounded multi-round tool loop**, the **provider-native tool-turn message schema**, the **unified frontend event protocol**, and **cross-round billing**. It pairs with [Advanced RAG](advanced-rag.md) (Track A) and the agentic RAG work (Track B).

## 0. Summary

- A chat turn is a **loop**, not a pipeline: the model streams, calls tools, sees the results as native `role:"tool"` turns, and streams again — up to `MAX_TOOL_ROUNDS` (5), after which one final call runs with tools stripped, forcing a text answer. Termination is guaranteed.
- The model can **chain tools across rounds** (search → search again, search → chart). Failures come back as error turns the model can read and react to — a failed call never kills the turn.
- The internal message schema is **OpenAI's tool format everywhere**; Claude and Gemini get translated at the provider edge by dedicated converters. The LiteLLM wallet proxy consumes the internal format directly for every provider.
- The frontend gets **one event vocabulary** for every tool origin (DARE / MCP / provider-native), including a "the model is writing a tool call" signal with live argument-size progress.
- **Billing sums across rounds.** Each model call's tokens accumulate; `Message.input_tokens/output_tokens` hold the true turn total and `Message.usage_details` keeps the per-round breakdown.
- Retrieval scope for agentic RAG (`search_documents`) comes from the request DTO, never from model arguments — the model chooses *when* to search, not *what* it may see.

## 1. The flow, end to end

```mermaid
sequenceDiagram
    autonumber
    participant FE as Frontend (socket.io)
    participant NS as ChatNamespace
    participant CO as MessageCoordinator
    participant TL as ToolLoopService
    participant LS as LLMService
    participant PV as Provider (OpenAI/Claude/Gemini)
    participant TX as ToolExecutionService

    FE->>NS: send_message {message, rag_mode, embedding_ids, artifacts_enabled, ...}
    NS->>CO: handle_new_message → stream_ai_response
    CO->>TL: run(request, message, llm, retrieval_scope)
    TL->>LS: prepare_chat(request)  — prompt built ONCE
    loop round 1..MAX_TOOL_ROUNDS (+1 forced-final)
        TL->>LS: stream_round(prepared, messages, tools)
        LS->>PV: stream_chat_completion(...)
        PV-->>TL: LLMStreamEvent stream
        TL-->>FE: ai_stream (cumulative text)
        TL-->>FE: tool_call_pending / args_progress
        alt model made tool calls
            TL->>TX: execute_round(calls, ctx, round)
            TX-->>FE: tool_call_executing / tool_call_result
            TX-->>TL: ToolCallResult[] (errors included)
            TL->>TL: append assistant(tool_calls) + role:"tool" turns
        else model answered in text
            TL-->>CO: ToolLoopResult (text, summed usage, breakdown)
        end
    end
    CO->>CO: save sources / provider calls / memory / usage breakdown
    CO->>CO: finalize (billing on summed usage)
    CO-->>FE: final message
```

Key invariant: **the prompt is built exactly once per turn** (`LLMService.prepare_chat`). Rounds append tool turns to the round-1 message list and re-stream. That guarantees RAG pre-injection, snippet persistence and the retrieval trace each run once. Rebuilding the prompt for a later call would re-run retrieval against the tool-result blob and overwrite the turn's citations.

## 2. The round lifecycle

```mermaid
flowchart TD
    S([stream_round]) --> E{event kind}
    E -->|TEXT_DELTA| T["append to text_accum<br/>(new round after tools: '\n\n' separator — APPEND, never replace)<br/>emit ai_stream"]
    E -->|TOOL_CALL_START| P["emit tool_call_pending<br/>(name known before args finish)"]
    E -->|TOOL_CALL_ARGS_DELTA| G["emit tool_call_args_progress<br/>(throttled ≥400ms per call)"]
    E -->|TOOL_CALL_READY| R["collect ToolCallRequest<br/>(synthesize id if provider gave none — Gemini)"]
    E -->|USAGE| U["UsageAccumulator.observe(round)<br/>billing gate on RUNNING TOTALS<br/>collect web sources / provider tool calls"]
    T --> E
    P --> E
    G --> E
    R --> E
    U --> E
    E -->|stream ends| D{pending calls?}
    D -->|no| DONE([turn complete — model answered])
    D -->|yes, round ≤ MAX| X["execute_round → append<br/>assistant(tool_calls) + tool turns"]
    X --> S
    D -->|yes, round = MAX| CAP["emit tool_rounds_capped<br/>next round runs with tools=None"]
    CAP --> S
```

Failure semantics: `ToolExecutionService` **never raises**. A failed call becomes a `ToolCallResult` whose content is `"Error: …"` — persisted, emitted to the FE as `status:"failed"`, and appended as a `role:"tool"` turn so the model can acknowledge or retry in the next round. A call that cannot run is refused before anyone is asked about it, and does not count as an action: one to a tool that this turn did not offer, for example one the model knows from the history, one that was cut off because the reply reached its token limit inside it, and one whose arguments are no JSON object. The model is told which of these it was. Arguments that nobody could read are not saved, shown or replayed (`ToolCallRequest.parsed_arguments` is the only place that reads them).

**The token limit.** The stream only reports that the model had to stop (`OUT_OF_TOKENS`). After a call that was cut off the turn goes on, and nobody but the model hears of it. A turn that ends there gets a line that says so, and the chat keeps it as its last error. That is every turn whose last round was cut off, also when the model was only silent after it.

## 3. Interaction modes

The loop asks its host's **policy** (`core/services/tool_loop/policy.py`) five things: what to tell the model up front (`opening_note`), which calls of this round need the user's answer (`ask`), may this call run (`review`), must tool use end after this round (`stop_note`), and what to add when the round cap ends it (`limit_note`). In a DARE chat the answer comes from the user's interaction mode: the chat's `interaction_mode`, else the owner's default.

| Mode | Web Search, Web Fetch, Code sandbox | Steps per reply | A connected service (MCP) |
|---|---|---|---|
| Manual | Asks first, unless the user turned it on for the chat | One action, then the model answers and the user decides. Calls made together are one action, and so is a web search or code run by the provider: calls that follow it in the same reply are refused. Inside that one search or run the provider may work several times, which DARE cannot pause. Preparing does not count: a search of saved tool results, reading a skill, asking to use a tool, or a service's setup tools. A skipped call does count | Asks first |
| Augmented (default for new accounts) | As set in the chat | Up to the round cap | Asks first |
| Automated | As set in the chat | Up to the round cap | Runs |

- **What asks.** MCP tools, and in Manual a request for a provider tool. DARE's own tools read the user's sources or add an artifact to the chat. The mode alone decides, whatever the tool does; only a tool the user approved for the chat (`Conversation.approved_tools`) stops asking. Provider-run tools cannot be paused to ask.
- **Setup tools.** Some services need calls that only find or describe a tool before the one that does the work, such as Monid's `monid_discover` and `monid_inspect`. Name them in the server's **Setup tools** field in the Django admin (`MCPServer.setup_tools`), and Manual does not count them as the reply's action. They still ask first. The field is a name list because no MCP label tells setup from work: a search is read-only too.
- **Asking for a provider tool.** The provider runs web search, page reads and code inside its own request, where DARE cannot pause it. So in Manual `hold_manual_tools` switches off the ones the user has not turned on (`Conversation.manual_tools`) and names them as `held_tools`. The model gets a function for each (`use_web_search`, `use_web_fetch`, `use_code_sandbox`) that goes through the same approval card as an MCP call. An approval adds a `tool_release` turn after the tool results, and the same reply carries on with the real tool. "Always approve" adds the tool to `manual_tools` instead of `approved_tools`.
- **How a released tool reaches the provider.** Until the user allows it, the provider never hears of the tool: `defer_loading` only hides one, and Fable and Opus called it anyway. Claude ties its earlier thinking to the tool list, so there the release is a [`tool_addition` system message](https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages) that brings the definition. OpenAI, Gemini, LiteLLM gateways, Claude on Vertex and older Claude models get the tool added to their list. `LLMService._offer_released_tools` decides which.
- **Claude's own call beside ours.** When Claude calls one of its tools and one of ours together, its own [waits for our results](https://platform.claude.com/docs/en/agents-and-tools/tool-use/server-tools) and runs at the start of the next round, but only if nothing else is sent with them. So the loop holds back any note of its own for that round.
- **Images** are attached once, in `prepare_chat`, to the question they came with. Claude's thinking is bound to everything before it, so nothing already sent may change during a turn.
- **Waiting.** `ChatToolPolicy` saves every call of the round that must ask as a `MessageToolCall` with status `awaiting_confirmation`, so one card shows them together, and polls those rows. The card therefore survives a reload, and any worker can take the answer. An approved call is `pending` until its turn to run, so a Stop in between marks it as never run. Unanswered calls are refused after 30 minutes; Stop refuses them at once.
- **Changed calls.** The user can change a call's arguments on the card. The call runs with the changed ones, the row keeps them, and a note before the result tells the model. Argument names are never re-cased (`ignore_fields` in `JSON_UNDERSCOREIZE`), because they belong to the service.
- **What comes next.** The policy asks the model to end its reply with one marked line, `<dare-next-step>...</dare-next-step>`. `next_step.py` takes that line out of the text, also while it streams, and `next_action` saves it as `Message.next_action`, the card under the reply: `next_step` in Manual, `carry_on` after the round cap in any mode. The button sends the step as an ordinary user message. The round that ends a turn may not call tools, and in tests with a tool instead, GPT and Gemini often ended their reply without calling it. Panels and councils say the next step in their text.
- **Refused calls** become `cancelled` results the model can read. They never reach the server.
- **Switching** takes effect at the next call, because the mode is read before each one, also within a round. A card already on screen still needs its answer.
- **Panel and council** run only tools known to change nothing, in every mode: the server declares the tool `readOnlyHint: true`, or an admin marked the server **Read only**. Each model runs its own tools, so a change would happen once per model. Other calls are refused with a pointer to use a single model.
- **No card, no asking.** Workflows, Socratic Bots and public chats use `RunFreely`.
- **Ask DARE** has no modes: whatever it prepares waits on a card ([Ask DARE](ask-dare.md)).

Automated adds no tool, data or spending permission; it only removes the question.

## 4. Internal message schema (OpenAI format) & provider converters

Tool turns live in the message list in OpenAI's shape, built by `core/services/llm_helpers/tool_turn_helpers.py`:

```jsonc
// assistant turn announcing calls (this round's streamed text rides along)
{"role": "assistant", "content": "Let me search.", "tool_calls": [
    {"id": "call_abc", "type": "function",
     "function": {"name": "search_documents", "arguments": "{\"query\": \"...\"}"}}]}

// one result turn per call, in order
{"role": "tool", "tool_call_id": "call_abc", "name": "search_documents",
 "content": "Retrieved 4 passages ... [S1] ..."}
```

```mermaid
flowchart LR
    IN["internal messages<br/>(OpenAI tool format)"] --> OAI["OpenAI / Custom /<br/>LiteLLM wallet proxy<br/>— verbatim passthrough"]
    IN --> CC["ClaudeMessageConverter<br/>system → top-level param<br/>tool_calls → tool_use blocks<br/>consecutive tool turns → ONE user turn<br/>of tool_result blocks (adjacency rule)"]
    IN --> GC["GeminiMessageConverter<br/>structured types.Content<br/>model + function_call parts<br/>user + function_response parts<br/>system → system_instruction"]
```

Two provider gotchas encoded in the converters (`core/services/llm_utils/provider_message_converters.py`):

1. **Claude adjacency** — every `tool_use` id must be answered by a `tool_result` in the *immediately following* user turn, including failures and the cap path. The converter groups consecutive `role:"tool"` turns into one user turn to satisfy this.
2. **Gemini `FunctionCallingConfig` is `AUTO`, never `ANY`** — `ANY` forces a function call on *every* request, which inside a loop means the model can never produce a final text answer (it would spin until the round cap on every message).

History replays the same way: `core/services/llm_helpers/history_helpers.py` reconstructs structured tool turns from persisted `MessageToolCall` rows (grouped by `round_index`).

**Older turns change as little as possible.** Providers keep a prompt ready for some minutes and charge a small part of the price for what they find again, but only up to the first difference. So what an older turn says changes in two cases only. The source of a thing leaves when the thing changes (section 9). And replies older than the last `TOOL_HISTORY_MESSAGE_WINDOW` (10) carry a one-line `[used tools: …]` note in place of their calls. That, and the messages past the chat's history limit, change several turns at a time (`_past_limit` in `history_helpers.py`), so the prompt stays the same in between. What belongs to one question alone, such as the passages and memories found for it or a picked skill, goes after the history. Claude is told to keep the prompt up to the last answer as well as up to the latest turn (`_mark_what_comes_again` in `claude_service.py`), and GPT-5.6 and later up to the last answered question (`mark_what_comes_again` in `message_formatters.py`).

A result longer than `TOOL_RESULT_HISTORY_MAX_CHARS` (2,000) is not replayed. Later turns see a one-line note in its place, and the model finds any part of the full text (`MessageToolCall.model_text`) with the `search_tool_results` tool, which reads only the chat it runs in. Two things this depends on:

- **No partial excerpt.** Shown the first part of a result, models retract the sound answer they gave when they had all of it.
- **A stable tool list.** Providers cache the prompt from its start, and tools come first, so a chat with connected services or source search offers the tool from its first turn, and DARE tools are always sent in the same order.

## 5. The streaming layer: `LLMStreamEvent`

Every provider SDK stream is normalized into typed events by `core/services/llm_utils/stream_processors.py`:

| kind | when | payload |
|---|---|---|
| `TEXT_DELTA` | text token arrives | `text` |
| `TOOL_CALL_START` | provider reveals a call's name | `tool_call_id`, `tool_name` |
| `TOOL_CALL_ARGS_DELTA` | argument JSON grows | `args_delta`, `args_len` (cumulative) |
| `TOOL_CALL_READY` | arguments complete | `tool_call: ToolCallRequest` |
| `OUT_OF_TOKENS` | the model had to stop at its token limit | — |
| `USAGE` | token/metadata frame | `usage` dict (tokens, cost, web sources, provider tool calls, …) |

How early each provider reveals a call:

- **Claude**: name + id at `content_block_start` — before any arguments stream. Earliest signal.
- **OpenAI**: first delta carrying `function.name`; `READY` at `finish_reason == "tool_calls"`.
- **Gemini**: calls arrive whole — `START` + `READY` back-to-back; ids are synthesized by the loop (`tc-<msg>-r<round>-<n>`).

`LLMService.query()` serves single-shot consumers (workflows, summaries, learning progress) and downgrades events to `(chunk, usage)` tuples internally. **Chat does not use `query()`**; it uses `prepare_chat()` + `stream_round()`.

## 6. Frontend event protocol (one vocabulary)

Emitted by `conversations/services/tool_event_service.py` (`ToolEventEmitter`), keys camelized, origin is a **field** — there is exactly one set of events for DARE, MCP, and provider-native tools:

| `type` | payload | FE meaning |
|---|---|---|
| `tool_call_pending` | messageId, toolCallId, toolName, serverSlug, origin, round | "Writing search_documents…" — the model is authoring the call |
| `tool_call_args_progress` | messageId, toolCallId, argsChars | live char counter (throttled ≥400ms; big artifact payloads get visible progress) |
| `tool_call_awaiting_approval` | pending fields + `arguments` (parsed dict) | show the approval card; answer with `respond_tool_approval` |
| `tool_approvals_answered` | messageId, calls (id, status, arguments), approvedTools, manualTools | the user answered waiting calls, in this tab or another |
| `tool_call_executing` | pending fields + `arguments` (parsed dict) | tool is running; the `source` of `make` is left out, because `artifact_saved` carries it |
| `tool_call_result` | pending fields + status `completed`\|`failed`\|`cancelled`, error?, exactly one of `dareResult`/`mcpResult`/`providerResult` | done — typed result matches the persisted-history shape |
| `tool_rounds_capped` | messageId, round | loop hit the cap; final answer is being forced |

Rounds are **1-based** on the wire and in the DB. Text still streams via `ai_stream` with cumulative content; post-tool text **appends** after a `\n\n` and never replaces what the user has already read. The completion `message` event does not repeat the calls: the FE keeps those it saw live. The history and REST carry them as `toolCalls`, in the same shape, so live and reloaded conversations render identically.

These events were removed with no compatibility shims; do not emit them: `mcp_tool_call`/`mcp_tool_result`, `dareToolCall`/`dareToolResult`, provider `tool_call`/`tool_result`.

## 7. Billing across rounds

```mermaid
flowchart LR
    R1["round 1 usage frame"] --> ACC["UsageAccumulator<br/>latest frame wins per round<br/>totals() sums across rounds"]
    R2["round 2 usage frame"] --> ACC
    RN["final-answer usage frame"] --> ACC
    ACC -->|running totals| GATE["TurnCredit.check<br/>(mid-stream gate)"]
    ACC -->|summed totals| FIN["finalize_ai_message<br/>Message.input/output_tokens = true turn total"]
    ACC -->|per-round list| UD["Message.usage_details<br/>[{round, input_tokens, output_tokens}]"]
```

Every round is billed: a 3-call turn bills all 3 calls, not only the last one, and `usage_details` makes the breakdown auditable. Before the first call the loop asks the gate to set the expected cost aside (`TurnCredit.expect`), so turns that run at the same time share one balance; the hold is released once the turn is charged. Without credit, or on a mid-stream cutoff, the loop returns `interrupted`, and the coordinator finalizes and charges what was used.

## 8. File map

| Concern | File |
|---|---|
| The round loop | `conversations/services/tool_loop_service.py` |
| Interaction modes: what may run, what must ask | `conversations/services/interaction_policy.py`, `tool_approval_service.py` |
| The next step at the end of a reply | `conversations/services/next_step.py` |
| Asking for and releasing a provider tool | `core/services/provider_tool_requests.py` |
| Tool execution + persistence (declared tools, DARE's own routes, MCP) | `conversations/services/tool_execution_service.py` |
| Declaring a tool | `core/services/tool_loop/tool.py` |
| Making things: the three tools, the skills | `artifacts/services/artifact_tools.py`, `skills/library/` |
| FE event vocabulary + throttling | `conversations/services/tool_event_service.py` |
| Cross-round usage accumulation | `conversations/services/message_helpers/usage_helpers.py` |
| Stream event DTOs | `core/services/dtos/stream_event_dto.py`, `tool_dto.py`, `prepared_chat_dto.py` |
| Provider stream normalization | `core/services/llm_utils/stream_processors.py` |
| Claude/Gemini message converters | `core/services/llm_utils/provider_message_converters.py` |
| Tool-turn builders + history reconstruction | `core/services/llm_helpers/tool_turn_helpers.py`, `history_helpers.py` |
| Model-facing DARE result text | `dare_tools/services/result_formatters.py` |
| Agentic retrieval executor + scope | `dare_tools/services/retrieval_tool_executor.py` |
| Round cap constant | `conversations/constants.py` (`MAX_TOOL_ROUNDS`) |
| Coordinator (thin orchestration + media single-pass path) | `conversations/services/message_coordinator.py` |

## 9. Making things

With the chat's `artifacts_enabled` switch on, or a skill picked for the message, the model gets three tools, the same for every provider:

| Tool | What it does |
|---|---|
| `use_skill(name)` | Returns the instructions of a skill in `skills/library/`. It only prepares |
| `make(kind, title, source, replaces)` | Saves version 1, or the next version of the artifact named in `replaces` |
| `change(artifact_id, title, edits)` | Applies text edits to the newest version, also of a code block that the user opened |

- **The prompt** lists the skills at the end of the system message. The text of a picked skill goes right before the user's message. With the switch off, as in every new chat, and no skill picked, nothing is added. When the app sends a picked skill, it also turns the switch on, so that changes can be asked for in words.
- **The browser answers.** `make` and `change` send `artifact_saved` and, while someone has the chat open, wait a few seconds for `artifact_report`. An error becomes the tool's result, so the model can repair its work. Without an answer the model is told that nobody confirmed it. Workflows never wait.
- **Position.** An artifact stores how long the reply's text was when it was made, so a visual sits where the model put it. It counts the text that is shown, without a marked next step.
- **Nothing to add.** A model that made something and says nothing more is done. The loop then writes "Here is what I made." as the reply, because an empty one counts as a reply that died. The latest attempt decides: a model that is silent after `make` or `change` failed is asked once for an answer, like one that is silent in any other turn.
- **Who gets them.** Socratic Bots never do, in a panel or council only the chairman does, and in an assessment the artifacts feature decides. Without the `enable_artifacts` feature flag nobody does.
- **Models without tools.** `LLM.supports_tools` says whether a model can call tools at all; a gateway model gets it from its name (`supports_tools` in `core/services/model_identity.py`, unknown names count as able). Whatever depends on it asks `can_use_tools`. The request builder leaves out every tool, the picked skill and the higher token floor, and documents are searched up front instead. Earlier calls appear in its history as a one-line note, because such a model refuses tool turns.
- **Room.** A turn that can make things gets at least 16,000 output tokens, or less where the model writes less: `LLM.max_output_tokens`, for a gateway model the limit of its family in `core/services/model_identity.py`. `reply_room` decides it for every turn.
- **Later turns** find every version named with its reply, because later calls refer to it, but only the newest with its source, whole or not at all: 60,000 characters for all things together, the newest first. Where there was no room, the model reads that it cannot edit what it does not see. `core/services/llm_helpers/things_made.py` says why a replaced source leaves at once. The source stands in the `make` call that wrote it, or in a note before the reply, as after `change` or an edit by hand. A `make` call whose source is gone, or that was refused, is only named: a model that finds a hint or nothing in its place believes that it had sent just that.
- **Notes are not replies.** A model copies the form of what it seems to have said itself, so what DARE adds about a thing never stands in the words of the assistant. It stands before the reply, set in `<dare-note>`.
- **Answering again.** An edited question and a regenerated reply use the skill saved with the question. What the old answer had made stays with its reply and becomes a draft (`Artifact.is_draft`), which only the owner sees, and so does a draft corrected by hand. The new answer starts from the version before it. To ask what a reply made, start from `standing_versions` in `artifacts/services/artifact_service.py`.
- **Shared chats.** Whoever may read a chat sees what each of its replies made last, so a correction by hand replaces the text it corrected. Older versions, drafts, code blocks the owner opened and what a deleted reply had made stay with the owner, and only the owner edits and downloads. A copied chat takes along what each reply made last.

**Writing a skill.** A skill is `skills/library/<name>/SKILL.md`, and its `description` decides when a model opens it. The text is read once per process; `--reload` does not notice a change. When a rule collides with the request or with another rule, models explain that to the user ("your brief asks for a separate page"). So settle it in the text, and give the reason in the user's terms: "Answers only when they are asked for, then on one extra page at the end, so that the rest can be handed out without them." Try a change on a small and a large model, with the skill picked and not picked.

## 10. Adding a new DARE tool

1. Declare it as a `Tool`: typed arguments and one `run` function (`core/services/tool_loop/tool.py` has an example). The docstrings and field descriptions are what the model reads, and a `ToolError` is how it hears why something did not work.
2. Add it to `DareToolRegistry.TOOLS` in `dare_tools/services/registry.py`, and decide in `core/services/dtos/builder.py` which switch, source or picked skill brings it. The client names no DARE tools.
3. Add its `DareTool` row (`slug`, `name`, `description`, `function_name`) in a migration. The rows in `DareToolExecution`, the audit trail in the admin, point at it.

Nothing else: schemas, validation, events, persistence, rounds, history replay and billing come from the loop. The tools in the registry's `RoutedTool` rows are older; they still have a hand-written schema, a route in `ToolExecutionService._execute_dare` and a text in `result_formatters.py`.

## 11. Known follow-ups (not built)

- **Progressive rendering** — args-progress events exist; what a model makes still appears whole.
- **CRAG-style corrective retrieval** — grade retrieved passages, re-search on weak results. The loop is the prerequisite; the grounding stage already computes confidence.
- **Socket request validation layer** — the FE→BE socket payload path has known duplication; next cleanup round.
- **Socratic bots / workflows** keep their pre-loop retrieval paths.
