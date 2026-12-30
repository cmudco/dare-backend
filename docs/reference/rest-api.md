# REST API

Use this page for the API's modules, authentication and the behaviour the schema does not spell
out. **drf-spectacular** generates the full OpenAPI 3.0 schema.

## Interactive documentation

With the backend running locally:

- **OpenAPI Schema**: [http://localhost:8000/api/schema/](http://localhost:8000/api/schema/) — raw JSON/YAML schema for code generation and the most reliable local API reference
- **Swagger UI**: [http://localhost:8000/api/docs/](http://localhost:8000/api/docs/) — interactive API explorer. It loads Swagger UI assets from a CDN, so it may not render on offline or restricted networks.
- **ReDoc**: [http://localhost:8000/api/redoc/](http://localhost:8000/api/redoc/) — readable API reference

## Authentication

All endpoints require JWT authentication unless noted otherwise. Include the access token in the `Authorization` header:

```
Authorization: Bearer <access_token>
```

`POST /users/api/dj-rest-auth/login/` returns the access token as `access`. The refresh token is never
in a response body: login sets it as the `dare_refresh` cookie (HttpOnly, Secure, `SameSite=Strict`,
sent only to `/users/api/dj-rest-auth/`).

- `POST /users/api/dj-rest-auth/token/refresh/` with that cookie returns a new `access` and rotates the
  cookie. The old refresh token keeps working for 30 seconds, so a page that reloads mid-renewal is not
  signed out; after that it is refused.
- `POST /users/api/dj-rest-auth/logout/` with that cookie revokes the refresh token at once and clears
  the cookie. An access token already issued stays valid until it expires.

Browser clients must send these three requests with credentials (`withCredentials` in axios). Scripts need
a client that keeps cookies.

## API overview

| Module | Base Path | Description |
|---|---|---|
| Auth | `/users/api/dj-rest-auth/` | Login, registration, password management |
| Conversations | `/api/conversations/` | Chat CRUD, messages, cloning, sharing |
| Ensemble presets | `/api/ensemble-presets/` | Private saved role briefs and per-seat angles |
| Files | `/api/files/` | Upload, processing, folders, tags |
| Workflows | `/api/workflows/` | Workflow CRUD, runs, versions |
| Prompts | `/api/prompts/` | Prompt template management |
| Artifacts | `/api/conversations/<id>/artifacts/`, `/api/artifacts/<id>/` | What was made in a chat: every version for its owner, what each reply made last for anyone else who may read the chat. Only the owner edits, and downloads a PDF |
| Skills | `/api/skills/` | What a user can pick to have made: `name`, `label`, `hint` |
| Agents | `/api/agents/` | AI agent configuration |
| LLM Models | `/api/llms/` | Available models and pricing |
| Billing | `/api/billing/` | Token usage and cost tracking |
| Notifications | `/api/notifications/` | User notifications |
| Ask DARE | `/api/assistant/` | Its chats, cards to apply, undo or set aside, and suggestions |
| MCP | `/mcp/` | Model Context Protocol servers |
| Memory | `/api/items/` | Context memory management |
| Sharing | `/api/sharing/` | Conversation and workflow sharing |
| API Keys | `/api/api-keys/` | External API key management |

## Ensemble briefs and presets

`GET /api/ensemble-presets/defaults/` returns the authenticated user's effective
`responder`, `evaluator`, and `chairman` role instructions. The preset collection
supports paginated listing and creation; detail endpoints support retrieval,
updates, and soft deletion. Presets are private to their owner.

Preset names accept up to 80 characters, role briefs up to 4,000 characters, and
each positional seat angle up to 300 characters. Empty role text uses the default
instructions. Multiple presets may share a name; clients identify them by ID.

Apply migration `conversations.0100_ensemble_preset` before deploying the briefs
frontend. It adds a table without changing existing conversations. Panel/council
execution remains controlled by the existing `enable_ensemble` feature flag.

## MCP servers added in the app

`POST /mcp/api/servers/` (researchers and above) adds a hosted MCP server. A
supervisor's or super admin's server is approved at once; anyone else's is
`pending` and appears only to its creator and to reviewers (supervisors and super
admins). Every server endpoint, connection, conversation or agent selection, and
tool call uses that same visibility, so a pending server returns 404 to anyone
else. `POST /mcp/api/servers/{slug}/approve/` (reviewers only) shows it to
everyone. Both responses carry `reviewStatus`.

The list, detail and approve responses also say where a server sends people:
`oauthAuthorizeUrl`, `oauthTokenUrl` and `oauthRegistrationUrl` (strings, empty when
unset). `createdBy` is `{name, email}` for reviewers; it is null for everyone else, and
for a server an admin set up.

A copied chat or workflow keeps only the servers its new owner may use. A chat, agent or
workflow step that already holds a server its owner can no longer use still saves; the
server's tools do not run.

The remote URL, OAuth token URL and OAuth registration URL must resolve only to
public addresses, or the request returns 400. DARE checks the address again on
every request and redirect, and connects to the address it checked. An admin can
turn off `public_network_only` in Django admin for a first-party server on
DARE's own network; Quillmark is the only one. Apply migration
`mcp.0014_mcpserver_review_and_network` before deploying: it approves every
existing server.

## Transaction history and exports

`GET /api/billing/transactions/` pages the authenticated user's transactions,
newest first. `GET /api/billing/transactions/export/` returns every matching
row as CSV, with costs at full six-decimal precision. Both accept the same
optional query parameters; an invalid value returns 400.

| Parameter | Values |
| --- | --- |
| `platform` | `ALL`, `DARE`, `SocraticBots`; defaults to the caller's sign-in platform |
| `billing_mode` | `wallet`, `own_api`, `litellm` |
| `model` | an exact model name from `models` |
| `created_after` | ISO 8601 datetime, inclusive |
| `created_before` | ISO 8601 datetime, exclusive; must follow `created_after` |

The list response adds `summary`, counts per billing mode under every filter
except `billing_mode`, and `models`, the model names on the selected platform.
Deploy this API before the matching frontend. No migration is required.

## LiteLLM background models

LiteLLM wallets expose one optional `backgroundModel` setting through
`/api/billing/wallets/litellm/`. DARE uses it for invisible text work such as
conversation titles, summaries, memory extraction, and advanced RAG query
analysis. An empty value falls back to DARE's configured background model.

Both LiteLLM connection-test endpoints return `models` plus a nullable
`suggestedModel`. The recommendation prefers GPT-5.6 Luna, then the newest
Gemini Flash model, then another lightweight text model. Clients may highlight
the recommendation, but the user remains free to select any returned model.

## Group spend limits and refill caps

Group owners manage two per-member ceilings through
`PATCH /api/billing/group-wallets/{id}/` and the member override endpoint
`PUT /api/billing/group-wallets/{id}/members/{userId}/override/`:

| Field (group / override) | Meaning |
|---|---|
| `litellmMemberCap` / `litellmCap` | Most a member may spend, in total, through the group's LiteLLM keys. Measured at DARE's reference rates. Unset means no limit. |
| `refillCap` / `refillCap` | Scheduled refills top a DARE wallet up to this balance instead of adding the full amount. The group budget is charged only for what is added. Unset inherits the next tier (user → group → system); when no tier sets it, the refill amount is the ceiling, so balances never stack. |

Each field has a matching `clear*` flag (`clearLitellmMemberCap`,
`clearLitellmCap`, `clearRefillCap`) that unsets it. Amounts must be
non-negative.

Member rows carry `spendLimit` (`limit`, `used`, `source`,
`isReached`), or `null` when no limit applies. The group wallet carries
`gatewayKeys`: for each of the group's keys, the gateway-reported spend and
budget (read from `x-litellm-key-*` response headers) beside DARE's estimate,
so the two can be reconciled without a gateway admin key. The student's
`GET /api/billing/wallets/` row for a group key includes the same `spendLimit`.

The group's owner sees the group's key without joining the group, is moved
onto it when a key is issued or when they are assigned as owner, and is never
held to the member limit.

A member who has used their limit cannot dispatch through the group key. Chat
answers with the socket error `spend_limit_reached`; other paths raise
`PaymentRequiredError` with code `LITELLM_SPEND_LIMIT_REACHED`. Every LiteLLM
call is sent with the OpenAI `user` field set to `dare-user-<id>`, so the
gateway can attribute spend per DARE user.

## Assessment mode

An assessment is a timed session on an access code group. While it runs, each
student's account is locked to it: only assessment chats are listed, every turn
uses the instructor's prompt, and the instructor can read the record. The code
lives in the `assessments` app.

Student endpoints:

| Endpoint | Purpose |
|---|---|
| `GET /api/assessments/mine/` | `serverTime`, the `running` assessment (or `null`) and the `upcoming` ones. The master prompt is never returned. |
| `POST /api/assessments/join/` | `{accessCode}` enrolls the signed-in user. A refusal answers 400 with `detail` and `code` (`no_assessment`, `ended`, `owner`, `unavailable`). |

Owner endpoints, keyed by the access code group's id and limited to groups the
signed-in user owns:

| Endpoint | Purpose |
|---|---|
| `GET /api/assessments/owned/` | Owned groups with their assessment settings, or `null`. |
| `PUT /api/assessments/owned/{groupId}/` | Create or replace the settings: `isActive`, `title`, `startsAt`, `endsAt`, `masterPrompt`, `savedPrompt`, `studentNote`, `allowedFeatures`. |
| `GET /api/assessments/owned/{groupId}/participants/` | Each student with `conversationCount`, `messageCount` and `lastMessageAt`. |
| `GET /api/assessments/owned/{groupId}/transcript/?student={userId}` | The record as flat message rows, for one student or everyone. `made` names what a reply made, such as `Visual: Park visits; Page: Trail map`. |
| `GET /api/assessments/owned/{groupId}/export/?student={userId}` | The record as CSV, for one student or everyone, named `transcript-<exam>-<student or all-students>-<exam date>.csv`. |

`allowedFeatures` takes `web_search`, `artifacts` and `image_generation`.
Everything else stays locked.

The master prompt is written or picked. `savedPrompt` is `null` for a written
prompt, or the id of one of the owner's saved prompts; the server then copies
that prompt's text into `masterPrompt` and returns its name as
`savedPromptTitle`. Chats always run under `masterPrompt`, so editing or
deleting the saved prompt later does not change a saved assessment.

While an assessment runs for a user:

- A request to any route outside the list in `assessments/domain/routes.py`
  answers 403 with `{"detail": ..., "code": "assessment_locked"}`. A new route
  is locked until it is added to that list.
- `GET /api/conversations/` and the message endpoints return only chats made
  inside the assessment. A chat's `assessment` field holds its assessment's id.
- `GET /api/feature-flags/me/` reports every flag off except those listed in
  `assessments/domain/flags.py` and the flags of allowed features.
- The model catalog follows the assessment group's model group.
- Only the assessment group's LiteLLM key can route a chat. A student who
  joined by code sees that key in `GET /api/billing/wallets/` for the length of
  the assessment and is held to the group's per-member limit on it.
- Deleting an assessment chat or message is a soft delete, and message text
  cannot be rewritten over REST, so the record stays complete.

A group has one assessment. Changing its dates reopens the same assessment
with the chats already made in it.

## Interaction mode

`manual`, `augmented` or `automated`; see [interaction modes](../explanation/tool-loop.md#3-interaction-modes).

- The profile's `interactionMode` is the user's default.
- A conversation's `interactionMode` overrides it for that chat. `null` follows
  the default, so changing the default never overwrites a chat's own choice.
- A conversation's `approvedTools` lists the tools the owner approved for that
  chat. Remove a name to be asked again.
- A conversation's `manualTools` lists the provider tools the owner turned on
  for Manual mode: `web_search`, `web_fetch`, `code_sandbox`. Manual ignores
  `webSearchEnabled`, `webFetchEnabled` and `codeSandboxEnabled`; the other
  modes ignore `manualTools`.

## Document reprocessing and vision model selection

`POST /api/files/{id}/reprocess/` accepts these camelCase JSON fields:

| Field | Behavior |
|---|---|
| `action` | `reparse` processes the stored original; `retry_images` retries failed figure descriptions only. |
| `processingMode` | Required for `reparse`: `basic` or `advanced`. Omit for `retry_images`, which retains the existing mode. |
| `modelIdentifier` | Optional vision model for this run. Used for Advanced reprocessing or failed-image retries without changing the upload preference. |

The selected model must be available for vision in the authenticated user's active wallet. An unavailable selection returns `409` without queuing work; the worker also checks availability before making model calls. Requests without `modelIdentifier` retain existing model-resolution behavior for older clients.

Failed-image retries preserve successful descriptions. Full Advanced reprocessing uses the selected model for applicable scanned-page transcription and figure descriptions; scanned-page approval limits still apply. Cached outputs are scoped by user, image content, context, model, and prompt version, so changing models cannot reuse a different model's cached description.

Deploy the API and restart background workers before releasing a frontend that sends `modelIdentifier`. This is an additive request field and requires no database migration.

## Documenting endpoints

To add descriptions to endpoints, put `@extend_schema` decorators on custom `@action` methods:

```python
from drf_spectacular.utils import extend_schema, OpenApiParameter

@extend_schema(
    summary="Export conversation as PDF",
    parameters=[OpenApiParameter(name="id", type=str, location="path")],
    responses={200: OpenApiTypes.BINARY},
)
@action(detail=True, methods=["get"], url_path="export-pdf")
def export_pdf(self, request, pk=None):
    ...
```

## Document upload processing

`POST /api/files/` accepts multipart `files` and matching `names`, plus optional
`processing_mode`: `basic` or `advanced` (default). Multipart field names use
underscores; the JSON response exposes the saved choice as `processingMode`.
Invalid processing modes return HTTP 400 before any file is created.

- **Basic (text only):** uses flat-text extraction and skips Docling layout and
  visual extraction. Scanned documents without embedded text need Advanced.
- **Advanced (Docling):** preserves document structure, tables, and images for
  supported document formats and uses the existing visual enrichment workflow.
  Plain text and CSV go through Docling as well (read as Markdown and as a
  table), so Advanced always means "find the structure"; JSON has no Docling
  backend and keeps text extraction. Existing fallback diagnostics remain
  visible if Docling cannot parse a document. Standalone media handling is unchanged.

The mode is stored per file and reused when reprocessing. Existing files and
callers that omit the option retain Advanced behavior. The mode cannot be changed
with a file metadata PATCH; upload another copy to compare both approaches.
Apply `files.0024_file_processing_mode` before deploying the new upload UI and
restart API/worker processes. The stored `parser_name` remains parser provenance
(`basic`, `docling`, or another parser), separate from the requested processing mode.

The authenticated `GET /api/files/{id}/viewer-capabilities/` endpoint returns
`structure` and `map` booleans. Both require a persisted structured parse from
Docling or the notebook parser, including document elements. Basic uploads,
text-only fallbacks, and files awaiting parsing expose neither view. The frontend
uses these capabilities rather than inferring them from the requested mode.
Migration 0025 normalizes historical `legacy` parser identifiers to `basic` in
file metadata and the stored document model; processing history remains an audit record.

### Library bulk tagging and content search

`POST /api/files/bulk-tags/` takes `{ "fileIds": [...], "tagIds": [...] }` and
adds every tag to every file, leaving tags a file already has in place. Files
must be the caller's own; tags must be the caller's or global. Any other id
returns 404 and changes nothing. The response lists `files` with each file's
`id` and full `tags`.

`GET /api/files/content-search/?q=` (3 to 200 characters) returns `results`
for up to 50 of the caller's files whose indexed text contains `q`, each with
`fileId`, the first matching `snippet`, and its `page` (nullable). It reads
stored chunks, so files still processing, or with no extractable text, do not
match. No migration is required.

### Search index health

`GET /api/files/{id}/index-health/` compares the chunks a file should have in
its search index (its stored map rows) with the chunk identities the vector
database holds right now, and returns `state`, `expected`, `present`,
`missingCount`, `missingChunks` (first 100), `unexpected`, `generation`,
`backend`, `checkedAt`, and `error`. States: `verified` (every expected chunk
present), `incomplete` (some missing, duplicated, or unexpected), `missing`
(none present), `unavailable` (the vector database could not be reached, which
is deliberately distinct from confirmed loss), `unverifiable` (indexed before
map rows existed, so only presence is known), `not_indexed`, and `processing`.
Owner only. The check reads identities, not vectors or text, so it is cheap
enough for the Map tab to run on open; the full content comparison happens
once at publication (see [Document ingestion](../explanation/document-ingestion.md)).

### Reprocess a stored document

`POST /api/files/{id}/reprocess/` accepts JSON `{ "action": "reparse",
"processingMode": "basic" | "advanced" }` or `{ "action": "retry_images" }`.
It returns the updated file with HTTP 202 and a job ID. Only the owner can start
work. Media, missing originals, and already-running work are rejected with 409;
queue failures return 503 and restore the previous file status. Poll the existing
job-status endpoint, then refresh file metadata when processing finishes.

Reparse retains the file ID and original bytes, honors the newly selected mode,
and renews scanned-page approval if needed. Image retry uses the saved lossless
Docling parse, retries only failed figure descriptions, and preserves completed
figures and page transcriptions. Older incomplete document models must first be
reprocessed with Advanced. `failedImageCount` in file metadata identifies retryable
figure failures. Existing wallet selection, billing, caches, and processing traces
apply; image retries also rebuild embeddings to make recovered descriptions searchable.

The active index stays searchable while replacement is built. New vectors use a
separate generation; chunks and the generation pointer publish transactionally,
then old vectors are retired. Empty or failed replacements retain the previous
parse and index. Failed staged-vector cleanup is logged; unpublished generations
are excluded from retrieval. Duplicate delivery of a completed job does not rerun it.
A failed reprocess keeps its failure trace and reports that the previous document
was retained. Scanned documents may pause for the existing OCR approval workflow.

The existing conversation tool-call activity and retrieval trace expose actual
retrieval steps and sources. This feature adds no agentic whole-file-context tool.

## Signup and access requests

`POST /users/api/access-requests/` is public and accepts `name`, `email` and optional
`reason`. It returns HTTP 202 with `detail` for both new and duplicate/existing-user
requests, without issuing credentials. Disabled or invalid request configuration
returns 503; invalid input returns 400. Registration and Request Access share a
per-client throttle while approval is enabled (default 300 attempts/hour),
returning 429 when exhausted. With the policy off, registration keeps upstream's
existing throttle.

`POST /users/api/dj-rest-auth/registration/` accepts an optional `accessCode` in
addition to the normal name, email and password fields. A valid invitation retains
the code path. With review enabled, an omitted/blank code creates an inactive
ordinary account awaiting review. When the policy is absent or disabled, code-free
registration retains upstream behavior. Invalid supplied codes never fall back to
code-free registration. While review is enabled, both paths require mandatory
email verification. Success
is HTTP 201 with `detail`, `approvalRequired` and `emailDeliveryConfigured`; it does
not authenticate the user. Delivery configuration does not establish successful
submission or inbox delivery. Resend responses retain the same configuration flag.

Verification responses include `approvalRequired` while administrator review is
pending. Tokens are issued only for active accounts, retaining the shared identity
claims. Approval and verification can occur in either order. See
[signup administration](../how-to/administer-dare.md#signup-and-approval) for
permissions, decision changes, notifications and deployment settings.

### Public signup options

`GET /users/api/signup-options/` requires no authentication and returns
`{"approvalSignupEnabled": true}` only when the review policy is configured,
enabled and mandatory verification is active. Otherwise it returns `false`.
No reviewer identities, email addresses or internal configuration are exposed.
