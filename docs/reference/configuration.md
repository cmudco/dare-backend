# Configuration

The backend reads every variable from `.env` at startup in `config/env.py`, and the settings
modules in `config/settings/` (`common`, `local`, `production`) use those values. Copy
`.example.env` to `.env` and edit it.

Defaults below are the code defaults, used when a variable is unset. `.example.env` sets some of
them differently for local development.

## Values that must match across services

| Variable | Must equal |
| --- | --- |
| `SSO_JWT_KEY` | The same variable in socraticbots-backend, which verifies DARE's JWTs |
| `DARE_INTERNAL_KEY` | The same variable in socraticbots-backend and voice-agent-runtime |

## Django core

| Variable | Default | Description |
| --- | --- | --- |
| `DJANGO_SETTINGS_MODULE` | `config.settings.production` | Settings module. `manage.py`, `dare/asgi.py` and `dare/wsgi.py` fall back to production when unset; `.example.env` sets `config.settings.local`. |
| `DJANGO_SECRET_KEY` | **Required** | Django secret key. Replace the example value before any non-local use. |
| `ENCRYPTION_KEYS` | *(none)* | Comma-separated keys for saved API keys and connection credentials. The first encrypts, the others open older values. `DJANGO_SECRET_KEY` is used while it is empty. See [rotating secrets](../how-to/administer-dare.md#rotating-secrets). |
| `JWT_ACCESS_TOKEN_MINUTES` | `15` | How long an access token lasts, at least 1. It cannot be revoked, so this is how long one still works after logout. The frontends renew it silently. |
| `JWT_REFRESH_TOKEN_DAYS` | `7` | How long a session may go unused, at least 1. Each refresh issues a new refresh token and blacklists the old one, so an active session never expires. Workers delete expired token records daily. |
| `SSO_JWT_KEY` | **Required** | Signs the JWTs DARE issues (SimpleJWT `SIGNING_KEY`). At least 32 characters, or the app refuses to start: anyone could sign a token with an empty or short key. |
| `DJANGO_DEBUG` | `False` | Debug responses when exactly `True`. Must be `False` in production. |
| `ENVIRONMENT` | `local` | One of `local`, `dare-staging`, `dare-production`, `gt-production` (`config/environment.py`). Any other value logs a warning and falls back to `local`. |
| `SITE_ID` | `1` | Django sites framework site ID. |
| `ALLOWED_HOSTS` | `127.0.0.1,localhost` | Comma-separated hostnames Django serves. |
| `CORS_ALLOWED_ORIGINS` | `https://dare-front.hss.cmu.edu` | Comma-separated origins allowed to make CORS requests. Production settings only; local settings allow all origins. |
| `CSRF_TRUSTED_ORIGINS` | `https://dare-front.hss.cmu.edu` | Comma-separated origins trusted for CSRF-protected POSTs. Production settings only. |

Request limits and HTTPS:

| Variable | Default | Description |
| --- | --- | --- |
| `API_THROTTLE_RATE` | `1200/min` | API requests allowed per signed-in user, or per address when signed out. Socratic Bots calls from one address, so keep it high. |
| `SIGN_IN_THROTTLE_RATE` | `20/hour` | Sign-ins, password resets and verification emails allowed for one account from one address. Each is counted separately. |
| `SECURE_HSTS_SECONDS` | `31536000` | How long browsers refuse plain HTTP for this host, when `DARE_BACKEND_URL` starts with `https://`. `0` turns it off. |

## Database

| Variable | Default | Description |
| --- | --- | --- |
| `USE_POSTGRES` | `False` | Local settings only: `True` connects to Postgres with the `DB_*` values; otherwise SQLite at `db.sqlite3`. Production settings always use Postgres. |
| `DB_NAME` | *(none)* | Postgres database name. |
| `DB_USER` | *(none)* | Postgres user. |
| `DB_PASSWORD` | *(none)* | Postgres password. Docker Compose refuses to start without it. |
| `DB_HOST` | *(none)* | Postgres host. |
| `DB_PORT` | *(none)* | Postgres port. |

## Redis and background jobs

| Variable | Default | Description |
| --- | --- | --- |
| `REDIS_HOST` | `127.0.0.1` | Redis host for RQ, the cache and the channel layer. |
| `REDIS_PORT` | `6379` | Redis port. |
| `REDIS_DB` | `1` | Redis logical database. |
| `REDIS_PASSWORD` | *(none)* | Redis password when AUTH is on. |
| `INGESTION_RECONCILE_INTERVAL_SECONDS` | `300` | How often the scheduler sweeps files stranded in Processing by a dead worker. `0` disables the recurring sweep; workers still sweep at startup. |
| `CONVERSATION_SUMMARY_JOBS_ENABLED` | `False` | Enable rolling conversation summaries. Off by default to keep ingestion workers free. |

## LLM providers

Every provider key is optional. A provider with no key here and none in Django admin
(Provider API Keys) is unavailable: a request to one of its models fails with a clear
error and the rest of DARE keeps working.

| Variable | Default | Description |
| --- | --- | --- |
| `OPENAI_API_KEY` | *(none)* | OpenAI API key, for GPT models. |
| `CLAUDE_API_KEY` | *(none)* | Anthropic API key, for Claude models. |
| `GEMINI_API_KEY` | *(none)* | Google AI API key, for Gemini models. |
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama server URL for self-hosted LLaMA models. |
| `LITELLM_PRIVATE_GATEWAYS` | *(none)* | Comma-separated LiteLLM gateways on a private network that LiteLLM keys may use (see [Private LiteLLM gateways](#private-litellm-gateways)). |
| `BACKGROUND_MODEL` | `gpt-5.6-luna` | Model for titles, summaries, memory extraction and Advanced RAG query analysis. |
| `LLM_STREAM_IDLE_TIMEOUT_SECONDS` | `120` | How long a provider stream may stay silent before the tool loop fails the round. |
| `LLM_SANDBOX_IDLE_TIMEOUT_SECONDS` | `300` | The same limit while sandbox code runs or files upload. |
| `BOT_WALLET_ENFORCEMENT_ENABLED` | `0` | `1` applies bot wallet routing (the chatter pays; anonymous chats fall back to the bot owner). |

### Private LiteLLM gateways

Users type the base URL of a LiteLLM key, so DARE reaches it only at a public address and
verifies its TLS certificate. A gateway on a private network, or on `localhost` in
development, must be listed, for keys added by users and by admins alike. Write each one as
it appears in the base URL, `host` or `host:port`, without a default port (80 or 443):

```bash
LITELLM_PRIVATE_GATEWAYS=localhost:4000,litellm.pittsburgh.example
```

A listed gateway still needs a valid certificate when its URL is `https`. For an internal
certificate authority, set `SSL_CERT_FILE` to a bundle that holds the public authorities and
your own. Gateways set in the environment, such as `EMBEDDING_BASE_URL`, and the base URL an
admin gives a custom model need no listing.

## Vertex AI

DARE can call Claude, Gemini and Gemini embeddings on Google Cloud Vertex AI with a
service account instead of API keys, without a LiteLLM proxy.

| Variable | Default | Description |
| --- | --- | --- |
| `GOOGLE_CLOUD_PROJECT` | *(required for Vertex)* | Project that hosts Vertex AI. |
| `GOOGLE_APPLICATION_CREDENTIALS` | *(Application Default Credentials)* | Path to a service-account JSON key. Leave unset on a VM or GKE workload with an attached service account. |
| `VERTEX_PROVIDERS` | *(none)* | Comma-separated chat providers served by Vertex: `claude`, `gemini`, or both. |
| `VERTEX_CHAT_LOCATION` | `global` | Vertex location for chat. The global endpoint serves every current Claude and Gemini model at list price; a regional one costs 10% more. |
| `GOOGLE_CLOUD_LOCATION` | `us-central1` | Vertex region for embeddings (see [Embeddings](#embeddings)). |

The service account needs the **Vertex AI User** role (`roles/aiplatform.user`). Claude
models must also be enabled once in Vertex Model Garden; Gemini needs no extra step.

```bash
VERTEX_PROVIDERS=claude,gemini
GOOGLE_CLOUD_PROJECT=my-project
GOOGLE_APPLICATION_CREDENTIALS=/secrets/vertex-sa.json
```

With a provider in `VERTEX_PROVIDERS`, every call DARE pays for goes to Vertex, and
`CLAUDE_API_KEY` / `GEMINI_API_KEY` and admin Provider API Keys for it are ignored. A
user's own key and LiteLLM keys still go where they did. Model ids stay the same: DARE
converts dated Claude ids from before 4.6 (`claude-haiku-4-5-20251001`) to Vertex's
`claude-haiku-4-5@20251001`. Vertex's global prices match the providers' own, so billing
and usage need no change.

Vertex serves Claude without some Anthropic features, so with Claude on Vertex:

- **Web fetch** and the **code sandbox** are off for Claude models. Web search works.
- The research gateway's `web_search` tool searches through Vertex; its `fetch_page` tool
  is unavailable.

## Embeddings

Documents, retrieval, shared libraries and memory embed text through any
OpenAI-compatible `/v1/embeddings` endpoint or through Vertex AI. These are deployment settings, not user
choices: documents and the questions asked of them must be embedded by the same model.
Unset, DARE uses OpenAI exactly as before.

| Variable | Default | Description |
| --- | --- | --- |
| `EMBEDDING_PROVIDER` | `openai` | `openai` for any OpenAI-compatible endpoint, `vertexai` for Vertex AI (see below). |
| `EMBEDDING_BASE_URL` | *(OpenAI)* | Base URL of the embedding server, e.g. `http://localhost:11434/v1`. |
| `EMBEDDING_API_KEY` | `OPENAI_API_KEY` | Key sent to the embedding server. Servers without auth ignore it. Not used with Vertex. |
| `EMBEDDING_MODEL` | `text-embedding-3-large` (`gemini-embedding-001` on Vertex) | Model for documents, retrieval and shared libraries, until an admin picks another (see [Changing the embedding model](#changing-the-embedding-model)). |
| `EMBEDDING_DIMENSIONS` | `3072` | Vector length the model returns. Every generated vector is checked against it, and new shared libraries record it. |
| `MEMORY_EMBEDDING_MODEL` | `text-embedding-3-small` (`gemini-embedding-001` on Vertex) | Model for memory rows and memory retrieval, on the same server. Memory always requests 512 dimensions (its column is `vector(512)`). |

On OpenAI, DARE sends `EMBEDDING_DIMENSIONS` in the request, so `text-embedding-3-large`
can be shortened (e.g. to `1024`). With `EMBEDDING_BASE_URL` set it does not, because many
local servers reject the field: set `EMBEDDING_DIMENSIONS` to the model's native length.

A self-hosted example with Ollama (`ollama pull nomic-embed-text`):

```bash
EMBEDDING_BASE_URL=http://localhost:11434/v1
EMBEDDING_MODEL=nomic-embed-text
EMBEDDING_DIMENSIONS=768
MEMORY_EMBEDDING_MODEL=nomic-embed-text
WEAVIATE_COLLECTION_NAME=DocumentNomic768
```

Ollama honours `dimensions` for `nomic-embed-text`, so memory gets 512-dimension vectors
from the same server.

vLLM works the same way: `vllm serve <model> --task embed` and point
`EMBEDDING_BASE_URL` at `http://<host>:8000/v1`.

### Vertex AI

With `EMBEDDING_PROVIDER=vertexai`, DARE embeds on Vertex AI with the service account
described in [Vertex AI](#vertex-ai); no proxy or OpenAI key is needed.
`GOOGLE_CLOUD_LOCATION` picks the region.

```bash
EMBEDDING_PROVIDER=vertexai
GOOGLE_CLOUD_PROJECT=my-project
GOOGLE_CLOUD_LOCATION=us-central1
GOOGLE_APPLICATION_CREDENTIALS=/secrets/vertex-sa.json
```

`gemini-embedding-001` returns up to 3072 dimensions and DARE always requests
`EMBEDDING_DIMENSIONS`, so the defaults work unchanged, and memory gets its 512-dimension
vectors from the same model. DARE splits large batches to stay under Vertex's
per-request limits.

#### Through a LiteLLM proxy

Use `EMBEDDING_PROVIDER=vertexai` above where you can. If your deployment already sends
model traffic through a LiteLLM proxy, you can embed on Vertex through it instead. We have
not tested this path end to end.

Add the model to the proxy's `config.yaml`:

```yaml
model_list:
  - model_name: gemini-embedding-001
    litellm_params:
      model: vertex_ai/gemini-embedding-001
      vertex_project: my-project
      vertex_location: us-central1
      vertex_credentials: /secrets/vertex-sa.json
```

Point DARE at the proxy:

```bash
EMBEDDING_BASE_URL=http://<litellm-host>:4000/v1
EMBEDDING_API_KEY=<litellm-key>
EMBEDDING_MODEL=gemini-embedding-001
EMBEDDING_DIMENSIONS=3072
MEMORY_EMBEDDING_MODEL=gemini-embedding-001
```

With `EMBEDDING_BASE_URL` set, DARE does not send a size for documents, so
`EMBEDDING_DIMENSIONS` must be the model's native 3072. Two things to check:

- **Memory:** memory asks for 512 dimensions. If the proxy doesn't pass that size on to
  Vertex, memory falls back to lexical and recency ranking (see below).
- **Large uploads:** DARE splits batches for Vertex only on the native path. If the proxy
  doesn't split them either, Vertex can reject a large document's batch.

Memory embeddings that the server rejects, or that are not 512 long, are dropped, and
memory ranks on its lexical and recency signals alone. To keep semantic memory on a local
server, use a model that can return 512 dimensions.

### Changing the embedding model

Vectors from different models are not comparable, so a new model means re-embedding every
document. An admin does this in Django admin, under **Platform settings → Embeddings**,
without a restart:

1. Pick a model. The list shows what the provider in `EMBEDDING_PROVIDER` serves: on
   OpenAI and Vertex AI, their embedding models; on a custom endpoint such as LiteLLM or
   Ollama, every model it serves.
2. Tick **Re-embed every document with the new model** and save.

DARE first embeds a test text with the model, which rejects a model that can't embed. It
stores the model's vectors at `EMBEDDING_DIMENSIONS`, or at the model's own length if that
is shorter or the endpoint ignores the requested size. Each model gets its own Weaviate
collection (`<WEAVIATE_COLLECTION_NAME>_<model>_<dimensions>`), and a background job
re-embeds every processed document into it. Search finds each document again once it is
re-embedded. The old collection is left in place. Choosing **Environment default** returns
to `EMBEDDING_MODEL` and re-embeds into `WEAVIATE_COLLECTION_NAME`.

The provider, its URL and its key stay in the environment. Memory keeps
`MEMORY_EMBEDDING_MODEL`, since its column is fixed at 512 dimensions.

A Pinecone index has one dimension, set when it is created, so while any user stores
vectors in Pinecone, DARE refuses a model whose vectors are a different length. To move
Pinecone to another length, create an index with the new dimension, set
`PINECONE_INDEX_NAME`, restart, and re-embed with
`python manage.py reprocess_documents --all --limit 100000`.

Shared libraries are not re-embedded: re-import each one with
`python manage.py import_library --library <slug> ...`.

## Audio transcription

Voice input, audio and video transcription, and video attachments in chat all transcribe
through one OpenAI-compatible `/v1/audio/transcriptions` endpoint. Unset, DARE uses OpenAI
exactly as before.

| Variable | Default | Description |
| --- | --- | --- |
| `TRANSCRIPTION_BASE_URL` | *(OpenAI)* | Base URL of the transcription server or gateway, e.g. `https://gateway.example.org/v1`. |
| `TRANSCRIPTION_API_KEY` | the OpenAI key | Key sent to that server. Unset, DARE uses the OpenAI key from Django admin or `OPENAI_API_KEY`. |
| `TRANSCRIPTION_MODEL` | `whisper-1` | Model for voice input and video attachments. A transcription model picked in chat is sent by its own name. |
| `TRANSCRIPTION_PRICE_PER_MINUTE` | `0.006` | US dollars charged to the user's DARE wallet per minute of audio. Set `0` for a server that costs you nothing. |

Audio is read and measured with `ffmpeg` and `ffprobe`, which must be installed on the server.

Behind a gateway, every transcription model in DARE's catalog (for example
`gpt-4o-transcribe-diarize`) must exist on the gateway under the same name.

## Vector stores

You can configure Pinecone (managed), Weaviate (self-hosted) or both; users choose in their
preferences.

| Variable | Default | Description |
| --- | --- | --- |
| `PINECONE_API_KEY` | *(none)* | Pinecone API key. |
| `PINECONE_INDEX_NAME` | *(none)* | Pinecone index for document embeddings. |
| `WEAVIATE_HOST` | `localhost` | Weaviate host. |
| `WEAVIATE_PORT` | `8080` | Weaviate HTTP port. |
| `WEAVIATE_GRPC_PORT` | `50051` | Weaviate gRPC port. Searches use gRPC, so remap it whenever you remap the HTTP port. |
| `WEAVIATE_COLLECTION_NAME` | `Document` | Collection for stored embeddings. |
| `WEAVIATE_SKIP_INIT_CHECKS` | `True` | Skip startup connectivity checks. |
| `WEAVIATE_AUTOSCHEMA_ENABLED` | `False` | Let Weaviate auto-create the schema. Not recommended in production. |
| `SOURCE_WEAVIATE_URL` | *(none)* | Source Weaviate for `manage.py import_library`, separate from DARE's own. |
| `SOURCE_WEAVIATE_CLASS` | *(none)* | Source class for `import_library`. |
| `SOURCE_WEAVIATE_API_KEY` | *(none)* | Source API key for `import_library`. |

## Document processing

| Variable | Default | Description |
| --- | --- | --- |
| `DOCUMENT_ENRICHMENT_ENABLED` | `True` | Docling figure descriptions and scanned-page transcription. |
| `DOCUMENT_ENRICHMENT_MODEL` | `gemini-3.1-flash-lite` | Vision model, resolved from DARE's LLM catalog so billing stays consistent. |
| `DOCUMENT_ENRICHMENT_CONCURRENCY` | `2` | Simultaneous vision operations per document, clamped to 1–4. |
| `DOCUMENT_ENRICHMENT_MAX_FIGURES` | `40` | Most figures described per document. |
| `DOCUMENT_OCR_AUTO_PAGE_LIMIT` | `10` | Pages transcribed automatically. |
| `DOCUMENT_OCR_MAX_PAGE_LIMIT` | `100` | Most pages a user can choose to transcribe. |
| `DOCUMENT_OCR_ESTIMATED_INPUT_TOKENS_PER_PAGE` | `5000` | Input tokens per page for the cost estimate. |
| `DOCUMENT_OCR_ESTIMATED_OUTPUT_TOKENS_PER_PAGE` | `2000` | Output tokens per page for the cost estimate. |
| `DOCUMENT_OCR_JOB_TIMEOUT_SECONDS` | `3600` | RQ timeout for a transcription job. |

## Advanced RAG

These are read from Django settings first, then the environment. Boolean flags treat `0`,
`false`, `no` and `off` as off.

| Variable | Default | Description |
| --- | --- | --- |
| `RAG_RERANKER_MODEL` | `BAAI/bge-reranker-v2-m3` | Reranker. BGE gives calibrated 0–1 scores; `cross-encoder/ms-marco-MiniLM-L-6-v2` is the fast local option (raw logits). |
| `RAG_GROUNDING_THRESHOLD` | `0.3` (BGE) or `0.0` (MiniLM / MS MARCO) | Grounding cutoff on the reranker's score scale. |
| `RAG_RERANKER_DEVICE` | auto | Device for the reranker model. |
| `RAG_RERANKER_MAX_LEN` | `512` | Reranker max sequence length. |
| `RAG_CONTEXT_CHAR_BUDGET` | `16000` | Characters of retrieved context per prompt. |
| `RAG_SNIPPET_CHAR_CAP` | `2000` | Characters kept per snippet. |
| `RAG_GRAPH_EXPAND_ENABLED` | `true` | On the document path, follow stored in-document references ("see section 7.2") one hop from each retrieved chunk before reranking. Turning it off leaves ingest unchanged. |
| `RAG_ENTITY_NER_ENABLED` | `true` | Run the GLiNER named-entity lane at ingest alongside the regex identifier lane. Identifiers still run when it is off. |
| `RAG_ENTITY_MODEL` | `urchade/gliner_small-v2.1` | GLiNER checkpoint for the NER lane, loaded on first use. |
| `RAG_ENTITY_HOPS_ENABLED` | `true` | With two or more files selected, follow a hit's rarest shared entity into one chunk of another selected file during the expand stage. |
| `RAG_GRAPH_WALK_ENABLED` | `true` | Send questions the query analyzer routes to the graph through the Personalized PageRank walk, and add stored connections to the context. Off, they use the one-hop expand and no stored connections are added. |

## Email

Registration sends a verification link, and users can't sign in until they open it. Set
`EMAIL_PROVIDER` to choose how mail is sent. Every provider also writes an `EmailLog` row.

- **`resend`:** sends through the [Resend](https://resend.com) API with `RESEND_API_KEY`.
  `EMAIL_FROM` must use a sender or domain verified in Resend.
- **`smtp`:** sends through your SMTP server, signing in with `EMAIL_HOST_USER` and
  `EMAIL_HOST_PASSWORD` when they are set.
- **`console`:** only writes mail to the log. Nothing reaches an inbox, so the frontend tells
  new users to ask an administrator to verify their account.

When `EMAIL_PROVIDER` is unset, the backend infers it, as older versions did: `resend` when
`EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` are both set (the password is then the Resend
key), `smtp` when only `EMAIL_HOST` is set, and `console` otherwise. Set the provider
explicitly for authenticated SMTP, because a username and password alone select Resend.

| Variable | Default | Description |
| --- | --- | --- |
| `EMAIL_PROVIDER` | *(inferred)* | `resend`, `smtp` or `console`. Any other value stops startup. |
| `EMAIL_FROM` | *(none)* | `From:` address for every email. |
| `EMAIL_HOST` | *(none)* | SMTP host. |
| `EMAIL_PORT` | `587` | SMTP port. |
| `EMAIL_HOST_USER` | *(none)* | SMTP username. |
| `EMAIL_HOST_PASSWORD` | *(none)* | SMTP password. Also the Resend key when `RESEND_API_KEY` is unset. |
| `EMAIL_USE_TLS` | `False` | Upgrade the SMTP connection with STARTTLS, usually on port 587. |
| `EMAIL_USE_SSL` | `False` | Connect over implicit TLS, usually on port 465. Don't combine with `EMAIL_USE_TLS`. |
| `RESEND_API_KEY` | `EMAIL_HOST_PASSWORD` | Resend API key. |

The link in the email is `FRONTEND_CONFIRM_EMAIL_URL` followed by `/?key=…`, so set it to the
public address of the frontend's confirmation page, without a trailing slash, for example
`https://dare.example.edu/users/confirm-email`.

A self-hosted deployment using an authenticated SMTP relay:

```bash
EMAIL_PROVIDER=smtp
EMAIL_HOST=smtp.example.edu
EMAIL_PORT=587
EMAIL_HOST_USER=dare-mailer@example.edu
EMAIL_HOST_PASSWORD=your_smtp_password
EMAIL_USE_TLS=True
EMAIL_FROM="DARE <dare-mailer@example.edu>"
FRONTEND_CONFIRM_EMAIL_URL=https://dare.example.edu/users/confirm-email
```

To check what the backend selected:

```bash
python manage.py shell -c "from django.conf import settings; print(settings.EMAIL_PROVIDER, settings.EMAIL_BACKEND)"
```

## Cross-platform URLs and keys

Used for unified authentication, email links and inter-service calls.

| Variable | Default | Description |
| --- | --- | --- |
| `FRONTEND_CONFIRM_EMAIL_URL` | *(none)* | Public URL of the frontend's confirmation page, without a trailing slash. Verification links are built from it. |
| `FRONTEND_PASSWORD_RESET_URL` | *(none)* | Base URL for password-reset links. |
| `DARE_FRONTEND_URL` | *(none)* | Public URL of the DARE frontend. |
| `DARE_BACKEND_URL` | *(none)* | Public URL of this backend. |
| `SOCRATIC_BOTS_FRONTEND_URL` | *(none)* | Socratic Bots frontend URL (optional). |
| `SOCRATIC_BOTS_BACKEND_URL` | *(none)* | Socratic Bots backend URL (optional). |
| `DARE_INTERNAL_KEY` | *(none)*; `local-dev-internal-key` when `DJANGO_DEBUG=True` | Shared secret for partner backends calling internal endpoints, which refuse every call while it is empty. |

## Single sign-on (OpenID Connect)

Users can sign in through the deployment's own identity provider (Entra ID, Okta, Keycloak
or any OpenID Connect provider). It is on when `OIDC_SERVER_URL` and `OIDC_CLIENT_ID` are
both set; the login page then shows a "Sign in with …" button beside the password form.

| Variable | Default | Description |
| --- | --- | --- |
| `OIDC_SERVER_URL` | *(empty)* | The provider's issuer URL. DARE reads `/.well-known/openid-configuration` under it. |
| `OIDC_CLIENT_ID` | *(empty)* | Client ID of the app registered for DARE. |
| `OIDC_CLIENT_SECRET` | *(empty)* | That app's client secret. |
| `OIDC_PROVIDER_ID` | `sso` | Short name used in the redirect URL. |
| `OIDC_PROVIDER_NAME` | `SSO` | Label on the sign-in button. |
| `OIDC_SCOPES` | `openid,profile,email` | Scopes requested. Okta needs `groups` added to send group membership. |
| `OIDC_ALLOWED_EMAIL_DOMAINS` | *(any)* | Comma-separated email domains allowed to sign in. |
| `OIDC_AUTO_CREATE_USERS` | `True` | Create a DARE account on a person's first sign-in. `False` admits only people who already have one. |
| `OIDC_ACCESS_CODE` | *(none)* | Access code of the group new SSO users join, which sets their wallet credit and any group LiteLLM key. |
| `OIDC_GROUPS_CLAIM` | `groups` | Claim that lists the user's groups. |
| `OIDC_ROLE_MAP` | `{}` | JSON object from provider group to DARE role, e.g. `{"dare-admins":"SUPERADMIN","dare-staff":"USER"}`. |

Register this redirect URL with the provider, as a confidential web application using the
authorization code flow:

```text
<DARE_BACKEND_URL>/account/oidc/<OIDC_PROVIDER_ID>/login/callback/
```

`DARE_BACKEND_URL` and `DARE_FRONTEND_URL` must be set: the first decides whether the
redirect URL is sent as `https`, the second is where the user lands after signing in.

Sign-in finishes only in the browser that started it, within a minute of leaving the provider.
The API's session cookie tracks this, so the frontend and API must be on one site, as they must
for the refresh cookie (see the [production checklist](../how-to/deploy.md#production-checklist)).

How accounts are matched and created:

- A person is recognised by the provider's subject ID. On a first sign-in, an existing DARE
  account with the same email is linked instead of duplicated.
- The provider is trusted to assert email addresses, so register DARE as a single-tenant
  app. A sign-in whose `email_verified` claim is `false`, or that has no email, is refused.
- With `OIDC_ROLE_MAP` set, the role is recomputed on every sign-in: the highest role among
  the user's mapped groups, or `USER` when none is mapped. Keys must match the claim's
  values exactly (Entra ID sends group object IDs, not names). Leave it empty to manage
  roles in DARE.
- Groups are read from the ID token and the userinfo response.
- With `OIDC_ACCESS_CODE` set, a first sign-in needs a free slot in that group. If the group
  is full, expired, switched off or missing, no account is created and the login page says to
  ask an administrator. People who already have an account still sign in.

To try it locally, `devops/keycloak/city-test-realm.json` is a Keycloak realm with a `dare`
client, three groups and five test users (`admin`, `supervisor`, `staff`, `existing` at
`city.test`, and `outsider@other.test`). It holds no credentials: choose them when you
start Keycloak.

```bash
docker run -d --name dare-keycloak -p 8081:8080 \
  -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=<admin password> \
  -e KC_TEST_USER_PASSWORD=<password for the test users> \
  -e KC_TEST_CLIENT_SECRET=<client secret> \
  -v "$PWD/devops/keycloak:/opt/keycloak/data/import:ro" \
  quay.io/keycloak/keycloak:26.8.2 start-dev --import-realm
```

```bash
OIDC_PROVIDER_ID=city
OIDC_SERVER_URL=http://localhost:8081/realms/city-test
OIDC_CLIENT_ID=dare
OIDC_CLIENT_SECRET=<the same client secret>
OIDC_ROLE_MAP={"city-admins":"SUPERADMIN","city-supervisors":"SUPERVISOR"}
```

## Research mode (Hermes)

| Variable | Default | Description |
| --- | --- | --- |
| `HERMES_GATEWAY_URL` | `http://127.0.0.1:8642` | Hermes agent gateway. |
| `HERMES_PROFILES_ROOT` | `~/.hermes/profiles` | Directory of per-project Hermes profiles (one `HERMES_HOME` each, served under `/p/<profile>/`). |
| `HERMES_PROFILE_PREFIX` | `dare-proj` | Profile name prefix. Names must match `[a-z0-9][a-z0-9_-]{0,63}`. |
| `HERMES_PROFILE_MODEL` | `claude-sonnet-5` | Model pinned into every project profile. |
| `HERMES_PROFILE_MODEL_PROVIDER` | `anthropic` | Provider for that model. |
| `HERMES_PROFILE_MODEL_BASE_URL` | *(empty)* | OpenAI-compatible gateway (such as LiteLLM) that every profile calls instead of a named provider. |
| `HERMES_PROFILE_MODEL_API_KEY` | *(empty)* | Key DARE writes into each profile's `.env`, under the provider's variable when no gateway URL is set. |
| `HERMES_PROFILE_FALLBACK_MODELS` | *(empty)* | Ordered fallback chain on rate limits or outages: comma-separated `provider=model` pairs. |
| `HERMES_PROFILE_MAX_TURNS` | `30` | Agent-loop ceiling written into every profile. |
| `HERMES_PROFILE_TOKEN_DAYS` | `365` | Lifetime of the owner's JWT in a profile's `.env`. |
| `HERMES_STREAM_IDLE_SECONDS` | `180` | How long a run's event stream may stay silent before DARE polls Hermes for the run's state. |
| `HERMES_RUN_WAIT_SECONDS` | `1800` | How long a background run keeps polling once its stream goes quiet. |
| `HERMES_TOOLS_WAIT_SECONDS` | `90` | How long a run waits for Hermes to load a new profile's DARE tools. |
| `RESEARCH_PROJECT_SPEND_CAP_USD` | `0` | Most a research project may spend on agent runs, in USD. `0` means no cap. |
| `OPENALEX_MAILTO` | *(empty)* | Identifies DARE to OpenAlex paper search, which joins its faster polite pool. |
| `DARE_MCP_GATEWAY_URL` | `DARE_BACKEND_URL` + `/mcp/api/gateway/` | Where a profile's MCP client reaches DARE. Must resolve from the gateway host, not the browser. |

## Platform assistant (Ask DARE)

| Variable | Default | Description |
| --- | --- | --- |
| `ASSISTANT_MODEL_IDENTIFIER` | `gpt-6-luna` | Model for the in-app assistant, paid by the platform. Must be an active model. |
| `ASSISTANT_DAILY_MESSAGE_LIMIT` | `50` | Assistant messages per user per day. |
| `ASSISTANT_AGENT_MAX_OUTPUT_RATE` | `10` | Highest output price, in USD per million tokens, of an agent model the assistant recommends. |

## Observability

| Variable | Default | Description |
| --- | --- | --- |
| `SENTRY_DSN` | *(none)* | Sentry DSN. Empty disables Sentry. |
| `SENTRY_ENVIRONMENT` | `development` | Environment tag that separates dev, staging and production in Sentry. |
| `SENTRY_TRACES_SAMPLE_RATE` | `0.1` | Fraction of requests traced for performance monitoring. |

## MCP

| Variable | Default | Description |
| --- | --- | --- |
| `MCP_USE_DOCKER` | `False` | `True` launches MCP servers in Docker containers; otherwise they run as subprocesses. |

## SyftBox

[SyftBox](https://syftbox.net) integration for federated data sharing.

SyftBox is optional. It needs the private `syftbox-connect` package, which is not part of
`requirements/prod.txt` or `local.txt`. With access to it, install it on top:
`pip install -r requirements/prod.txt -r requirements/syftbox.txt`. Without it, DARE stores files
locally, the `syftbox/` API is not mounted, and the variables below have no effect.

| Variable | Default | Description |
| --- | --- | --- |
| `SYFTBOX_ENABLED` | `False` | Enable SyftBox sync. |
| `SYFTBOX_DATASITES_ROOT` | *(none)* | Root path for local SyftBox datasites. |
| `SYFTBOX_APP_NAME` | `dare` | App name registered with SyftBox. |
| `SYFTBOX_BASE_URL` | `https://syftbox.net` | SyftBox base URL. |
| `SYFTBOX_SYNC_INTERVAL_SECONDS` | `300` | Sync interval in seconds. |

## Docker Compose

`docker-compose.yml` reads these from `.env` and overrides the matching runtime variables inside
the `web` and `worker` containers.

| Variable | Default | Description |
| --- | --- | --- |
| `WEB_PORT` | `8000` | Host port for the API. |
| `POSTGRES_PORT` | `5432` | Host port for Postgres. |
| `WEAVIATE_CONSOLE_PORT` | `8081` | Host port for the Weaviate console (`debug` profile). |
| `OLLAMA_PORT` | `11434` | Host port for Ollama (`llama` profile). |
| `QUILLMARK_DEBUG_PORT` | `8090` | Loopback port for quillmark-mcp, for debugging. |
| `DOCKER_DJANGO_SETTINGS_MODULE` | `config.settings.production` | `DJANGO_SETTINGS_MODULE` inside the containers. |
| `DOCKER_DJANGO_DEBUG` | `False` | `DJANGO_DEBUG` inside the containers. |
| `DOCKER_ENVIRONMENT` | `production` | `ENVIRONMENT` inside the containers. |
| `DOCKER_DB_HOST` | `postgres` | `DB_HOST` inside the containers. |
| `DOCKER_REDIS_HOST` | `redis` | `REDIS_HOST` inside the containers. |
| `DOCKER_WEAVIATE_HOST` | `weaviate` | `WEAVIATE_HOST` inside the containers. |
| `DOCKER_OLLAMA_HOST` | `http://ollama:11434` | `OLLAMA_HOST` inside the containers. |
| `OLLAMA_MEMORY_LIMIT` | `16G` | Memory cap for the Ollama container. |
| `OLLAMA_MEMORY_RESERVATION` | `8G` | Memory reserved for the Ollama container. |
| `UVICORN_WORKERS` | `1` | Uvicorn workers in the `web` container when not in debug mode. |
| `LOG_LEVEL` | `info` | Uvicorn log level in the `web` container. |

## Adding a variable

1. Add it to `.example.env` with a placeholder or default.
2. Declare it in `config/env.py`, for example `MY_VAR = os.getenv("MY_VAR", "default_value")`.
3. Read it with `from config import env` and `env.MY_VAR`, or expose it in `config/settings/common.py`.
4. Document it in this file.

## Validating configuration

```bash
python manage.py check
python manage.py shell -c "from config import env; print(env.OPENAI_API_KEY[:7])"
```

## Reviewed signup

Optional-code registration can be enabled in Django admin under Access request
settings. Select existing active staff approvers with change-access-request
permission, configure the public admin origin and registration URL, and retain
mandatory email verification. The feature is disabled until configured. See
[signup administration](../how-to/administer-dare.md#signup-and-approval).

| Environment variable | Default | Purpose |
|---|---|---|
| `EMAIL_REPLY_TO` | Empty | Support reply address; explicit per-message Reply-To takes precedence. |
| `EMAIL_TIMEOUT` | `10` | Mail connection timeout in seconds. |
| `ACCESS_REQUEST_THROTTLE_RATE` | `300/hour` | Shared per-client request and registration limit while approval is enabled. Defaults support classrooms on a shared network. |
| `ACCESS_REQUEST_REVIEW_CC` | Empty | Comma-separated copies for registration reviews, once per request. Invitation-request reviews have no copy from this setting. |
| `TRUSTED_PROXY_COUNT` | `0` | Number of sanitizing trusted proxies. Decides the client address for rate limits, and above `0` also trusts `X-Forwarded-Proto` for HTTPS. Direct backend access must be blocked when trusting forwarded headers. |
| `ACCESS_REQUEST_ALLOWED_HTTP_ORIGINS` | Empty | Explicit complete HTTP origins for a deliberately network-restricted deployment; otherwise public signup URLs require HTTPS. This adds no TLS. |

Use the shared `EMAIL_PROVIDER` settings above. `emailDeliveryConfigured` in
registration/resend responses indicates provider selection, not confirmed SMTP/API
submission or inbox delivery. Clients must retain `approvalRequired` independently
and must not treat successful registration as authentication. Verification is
required even if an administrator approves first.

Configure Site domain and Site name for
public URLs and email branding; retain backend routes while the frontend proxy
serves verification and password-reset SPA pages.

The approval gate applies to every registration without an access code, whichever
platform the request says it comes from. Socratic Bots signups always carry a code, so
they are not reviewed. Codes are validated and consumed atomically on either platform.

Approval is opt-in. With the policy absent or disabled, DARE retains normal
code-free registration. `GET /users/api/signup-options/` advertises
`approvalSignupEnabled` only when the configured approval workflow is ready.
The frontend uses this flag for approval text and invitation-request links.
