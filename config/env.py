import os
from decimal import Decimal

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Initialising environment variables
env = environ.Env()
environ.Env.read_env(os.path.join(BASE_DIR, ".env"))

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY")
# The first encrypts saved secrets; the others only open older ones.
ENCRYPTION_KEYS = env.list("ENCRYPTION_KEYS", default=[])
# Signs the JWTs this project shares with Research Tools and Socratic Bots. With
# an empty key anyone can sign a token for any email, so a short one is refused.
SSO_JWT_KEY = os.getenv("SSO_JWT_KEY", "")
SSO_JWT_KEY_MIN_LENGTH = 32
if len(SSO_JWT_KEY) < SSO_JWT_KEY_MIN_LENGTH:
    raise ImproperlyConfigured(
        f"SSO_JWT_KEY must be at least {SSO_JWT_KEY_MIN_LENGTH} characters. Generate "
        "one with: python -c 'import secrets; print(secrets.token_urlsafe(48))'"
    )
# An access token cannot be revoked, so it is short-lived and the browser renews
# it silently. Each renewal issues a new refresh token, so a session lasts until
# it goes this many days unused.
JWT_ACCESS_TOKEN_MINUTES = env.int("JWT_ACCESS_TOKEN_MINUTES", default=15)
JWT_REFRESH_TOKEN_DAYS = env.int("JWT_REFRESH_TOKEN_DAYS", default=7)
for _name, _value in (
    ("JWT_ACCESS_TOKEN_MINUTES", JWT_ACCESS_TOKEN_MINUTES),
    ("JWT_REFRESH_TOKEN_DAYS", JWT_REFRESH_TOKEN_DAYS),
):
    if _value < 1:
        raise ImproperlyConfigured(f"{_name} must be at least 1, not {_value}.")
DEBUG = os.getenv("DJANGO_DEBUG")
DJANGO_SETTINGS_MODULE = os.getenv("DJANGO_SETTINGS_MODULE")
ENVIRONMENT = os.getenv("ENVIRONMENT", "local")
SITE_ID = int(os.getenv("SITE_ID", 1))

ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
CORS_ALLOWED_ORIGINS = os.getenv(
    "CORS_ALLOWED_ORIGINS", "https://dare-front.hss.cmu.edu"
).split(",")
CSRF_TRUSTED_ORIGINS = os.getenv(
    "CSRF_TRUSTED_ORIGINS", "https://dare-front.hss.cmu.edu"
).split(",")

# database
DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")
DB_HOST = os.getenv("DB_HOST")
DB_PORT = os.getenv("DB_PORT")

EMAIL_PROVIDER = os.getenv("EMAIL_PROVIDER")
EMAIL_HOST = os.getenv("EMAIL_HOST", None)
EMAIL_PORT = int(os.getenv("EMAIL_PORT") or 587)
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD")
EMAIL_FROM = os.getenv("EMAIL_FROM")
RESEND_API_KEY = os.getenv("RESEND_API_KEY")

EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT") or 10)
EMAIL_REPLY_TO = os.getenv("EMAIL_REPLY_TO", "").strip()

# signup approval
ACCESS_REQUEST_REVIEW_CC = env.list("ACCESS_REQUEST_REVIEW_CC", default=[])
ACCESS_REQUEST_ALLOWED_HTTP_ORIGINS = env.list(
    "ACCESS_REQUEST_ALLOWED_HTTP_ORIGINS", default=[]
)
# Shared by a classroom behind one network address.
ACCESS_REQUEST_THROTTLE_RATE = os.getenv("ACCESS_REQUEST_THROTTLE_RATE") or "300/hour"

TRUSTED_PROXY_COUNT = int(os.getenv("TRUSTED_PROXY_COUNT") or 0)

# Per signed-in user, or per address when signed out. Socratic Bots calls from one.
API_THROTTLE_RATE = os.getenv("API_THROTTLE_RATE") or "1200/min"
# Sign-ins, password resets and verification emails for one account, from one address.
SIGN_IN_THROTTLE_RATE = os.getenv("SIGN_IN_THROTTLE_RATE") or "20/hour"
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=31536000)

# sentry
SENTRY_DSN = os.getenv("SENTRY_DSN")
# Tags every event so dev and production are separable in the Sentry UI.
# Without it the SDK reports everything as "production".
SENTRY_ENVIRONMENT = os.getenv("SENTRY_ENVIRONMENT", "development")
SENTRY_TRACES_SAMPLE_RATE = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1"))

# frontend
FRONTEND_CONFIRM_EMAIL_URL = os.getenv("FRONTEND_CONFIRM_EMAIL_URL")
FRONTEND_PASSWORD_RESET_URL = os.getenv("FRONTEND_PASSWORD_RESET_URL")

# Platform URLs for unified authentication
DARE_FRONTEND_URL = os.getenv("DARE_FRONTEND_URL")
SOCRATIC_BOTS_FRONTEND_URL = os.getenv("SOCRATIC_BOTS_FRONTEND_URL")
DARE_BACKEND_URL = os.getenv("DARE_BACKEND_URL")
SOCRATIC_BOTS_BACKEND_URL = os.getenv("SOCRATIC_BOTS_BACKEND_URL")

# OpenID Connect single sign-on: on when the issuer and client id are both set.
OIDC_PROVIDER_ID = env("OIDC_PROVIDER_ID", default="sso")
OIDC_PROVIDER_NAME = env("OIDC_PROVIDER_NAME", default="SSO")
OIDC_SERVER_URL = env("OIDC_SERVER_URL", default="")
OIDC_CLIENT_ID = env("OIDC_CLIENT_ID", default="")
OIDC_CLIENT_SECRET = env("OIDC_CLIENT_SECRET", default="")
OIDC_SCOPES = env.list("OIDC_SCOPES", default=["openid", "profile", "email"])
OIDC_ALLOWED_EMAIL_DOMAINS = env.list("OIDC_ALLOWED_EMAIL_DOMAINS", default=[])
OIDC_AUTO_CREATE_USERS = env.bool("OIDC_AUTO_CREATE_USERS", default=True)
OIDC_ACCESS_CODE = env("OIDC_ACCESS_CODE", default="")
OIDC_GROUPS_CLAIM = env("OIDC_GROUPS_CLAIM", default="groups")
OIDC_ROLE_MAP = env.json("OIDC_ROLE_MAP", default={})

PINECONE_API_KEY = env("PINECONE_API_KEY", default="")
PINECONE_INDEX_NAME = env("PINECONE_INDEX_NAME", default="")
OPENAI_API_KEY = env("OPENAI_API_KEY", default="")
BACKGROUND_MODEL = os.getenv("BACKGROUND_MODEL", "gpt-5.6-luna")
CLAUDE_API_KEY = env("CLAUDE_API_KEY", default="")
GEMINI_API_KEY = env("GEMINI_API_KEY", default="")
OLLAMA_HOST = env("OLLAMA_HOST", default="http://localhost:11434")
# LiteLLM gateways on a private network that users' keys may point at, each as it
# appears in the base URL: host, or host:port.
LITELLM_PRIVATE_GATEWAYS = [
    gateway.strip().lower()
    for gateway in env.list("LITELLM_PRIVATE_GATEWAYS", default=[])
]

# Embeddings: an OpenAI-compatible /v1/embeddings endpoint ("openai") or Vertex AI
# ("vertexai"). Documents and queries must share one model, so changing these
# means re-embedding.
EMBEDDING_PROVIDER = env("EMBEDDING_PROVIDER", default="openai")
if EMBEDDING_PROVIDER not in ("openai", "vertexai"):
    raise ImproperlyConfigured(
        f"EMBEDDING_PROVIDER must be 'openai' or 'vertexai', not {EMBEDDING_PROVIDER!r}."
    )
_VERTEX_EMBEDDINGS = EMBEDDING_PROVIDER == "vertexai"
EMBEDDING_BASE_URL = env("EMBEDDING_BASE_URL", default="") or None
EMBEDDING_API_KEY = env("EMBEDDING_API_KEY", default="") or (
    "" if _VERTEX_EMBEDDINGS else OPENAI_API_KEY
)
EMBEDDING_MODEL = env(
    "EMBEDDING_MODEL",
    default="gemini-embedding-001" if _VERTEX_EMBEDDINGS else "text-embedding-3-large",
)
EMBEDDING_DIMENSIONS = env.int("EMBEDDING_DIMENSIONS", default=3072)
MEMORY_EMBEDDING_MODEL = env(
    "MEMORY_EMBEDDING_MODEL",
    default="gemini-embedding-001" if _VERTEX_EMBEDDINGS else "text-embedding-3-small",
)

# Google Cloud for Vertex AI. Without a credentials file, Application Default
# Credentials are used (e.g. the VM's attached service account).
GOOGLE_APPLICATION_CREDENTIALS = env("GOOGLE_APPLICATION_CREDENTIALS", default="")
GOOGLE_CLOUD_PROJECT = env("GOOGLE_CLOUD_PROJECT", default="")
GOOGLE_CLOUD_LOCATION = env("GOOGLE_CLOUD_LOCATION", default="us-central1")
# Chat on Vertex. The global endpoint serves every current Claude and Gemini
# model at list price; regional endpoints cost 10% more.
VERTEX_CHAT_LOCATION = env("VERTEX_CHAT_LOCATION", default="global")
# Providers whose platform-paid chat runs on Vertex AI instead of an API key.
# Users' own keys still go to the provider directly.
VERTEX_PROVIDERS = env.list("VERTEX_PROVIDERS", default=[])
_unknown_vertex = set(VERTEX_PROVIDERS) - {"claude", "gemini"}
if _unknown_vertex:
    raise ImproperlyConfigured(
        f"VERTEX_PROVIDERS accepts 'claude' and 'gemini', not {sorted(_unknown_vertex)}."
    )
if (_VERTEX_EMBEDDINGS or VERTEX_PROVIDERS) and not GOOGLE_CLOUD_PROJECT:
    raise ImproperlyConfigured(
        "Vertex AI (EMBEDDING_PROVIDER=vertexai or VERTEX_PROVIDERS) needs "
        "GOOGLE_CLOUD_PROJECT."
    )

# Audio transcription: any OpenAI-compatible /v1/audio/transcriptions endpoint.
TRANSCRIPTION_BASE_URL = env("TRANSCRIPTION_BASE_URL", default="") or None
TRANSCRIPTION_API_KEY = env("TRANSCRIPTION_API_KEY", default="")
TRANSCRIPTION_MODEL = env("TRANSCRIPTION_MODEL", default="whisper-1")
# US dollars, charged to the user's DARE wallet.
TRANSCRIPTION_PRICE_PER_MINUTE = Decimal(
    env("TRANSCRIPTION_PRICE_PER_MINUTE", default="0.006")
)

# Docling enrichment; the model resolves from DARE's LLM catalog so billing stays consistent.
DOCUMENT_ENRICHMENT_ENABLED = env.bool("DOCUMENT_ENRICHMENT_ENABLED", default=True)
DOCUMENT_ENRICHMENT_MODEL = env(
    "DOCUMENT_ENRICHMENT_MODEL", default="gemini-3.1-flash-lite"
)
DOCUMENT_ENRICHMENT_CONCURRENCY = max(
    1, min(env.int("DOCUMENT_ENRICHMENT_CONCURRENCY", default=2), 4)
)
DOCUMENT_ENRICHMENT_MAX_FIGURES = env.int("DOCUMENT_ENRICHMENT_MAX_FIGURES", default=40)
DOCUMENT_OCR_AUTO_PAGE_LIMIT = env.int("DOCUMENT_OCR_AUTO_PAGE_LIMIT", default=10)
DOCUMENT_OCR_MAX_PAGE_LIMIT = env.int("DOCUMENT_OCR_MAX_PAGE_LIMIT", default=100)
DOCUMENT_OCR_ESTIMATED_INPUT_TOKENS_PER_PAGE = env.int(
    "DOCUMENT_OCR_ESTIMATED_INPUT_TOKENS_PER_PAGE", default=5000
)
DOCUMENT_OCR_ESTIMATED_OUTPUT_TOKENS_PER_PAGE = env.int(
    "DOCUMENT_OCR_ESTIMATED_OUTPUT_TOKENS_PER_PAGE", default=2000
)
DOCUMENT_OCR_JOB_TIMEOUT_SECONDS = env.int(
    "DOCUMENT_OCR_JOB_TIMEOUT_SECONDS", default=3600
)
# How often the scheduler sweeps files stranded in Processing by a dead
# worker; 0 disables the recurring sweep (workers still sweep at startup).
INGESTION_RECONCILE_INTERVAL_SECONDS = env.int(
    "INGESTION_RECONCILE_INTERVAL_SECONDS", default=300
)

# redis
REDIS_HOST = os.getenv("REDIS_HOST")
REDIS_PORT = os.getenv("REDIS_PORT")
REDIS_DB = os.getenv("REDIS_DB")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD")

# Add these configurations
WEAVIATE_HOST = os.getenv("WEAVIATE_HOST", "localhost")
WEAVIATE_PORT = int(os.getenv("WEAVIATE_PORT", "8080"))
# Searches travel over gRPC, not the HTTP port above. Deployments that remap
# the HTTP port to dodge a collision almost always remap gRPC too, and the
# client's 50051 default will then silently point at whatever else is there.
WEAVIATE_GRPC_PORT = int(os.getenv("WEAVIATE_GRPC_PORT", "50051"))
WEAVIATE_COLLECTION_NAME = os.getenv("WEAVIATE_COLLECTION_NAME", "Document")
WEAVIATE_SKIP_INIT_CHECKS = os.getenv("WEAVIATE_SKIP_INIT_CHECKS", "True") == "True"
WEAVIATE_AUTOSCHEMA_ENABLED = (
    os.getenv("WEAVIATE_AUTOSCHEMA_ENABLED", "False") == "True"
)

# MCP Docker Configuration
MCP_USE_DOCKER = os.getenv("MCP_USE_DOCKER", "False") == "True"

# Hermes agent runtime (delegated research-agent runtime for Research Mode)
HERMES_GATEWAY_URL = os.getenv("HERMES_GATEWAY_URL", "http://127.0.0.1:8642")
# One project = one Hermes profile: its own HERMES_HOME directory, served by
# the gateway's multiplex listener under /p/<profile>/.
HERMES_PROFILES_ROOT = os.getenv(
    "HERMES_PROFILES_ROOT", os.path.expanduser("~/.hermes/profiles")
)
# Profile names must match Hermes's [a-z0-9][a-z0-9_-]{0,63}.
HERMES_PROFILE_PREFIX = os.getenv("HERMES_PROFILE_PREFIX", "dare-proj")
# Model pinned into every project profile, so `hermes model` on the gateway host
# cannot silently re-point research projects.
HERMES_PROFILE_MODEL = os.getenv("HERMES_PROFILE_MODEL", "claude-sonnet-5")
HERMES_PROFILE_MODEL_PROVIDER = os.getenv("HERMES_PROFILE_MODEL_PROVIDER", "anthropic")
# An OpenAI-compatible gateway (e.g. LiteLLM) every profile calls instead of a
# named provider. DARE writes the key into each profile's own .env, under the
# provider's variable (e.g. ANTHROPIC_API_KEY) when no gateway URL is set.
HERMES_PROFILE_MODEL_BASE_URL = os.getenv("HERMES_PROFILE_MODEL_BASE_URL", "")
HERMES_PROFILE_MODEL_API_KEY = os.getenv("HERMES_PROFILE_MODEL_API_KEY", "")
# Ordered fallback chain on rate limits or outages, as comma-separated
# "provider=model" pairs, e.g. "nous=poolside/laguna-s-2.1:free".
HERMES_PROFILE_FALLBACK_MODELS = [
    tuple(part.strip().split("=", 1))
    for part in os.getenv("HERMES_PROFILE_FALLBACK_MODELS", "").split(",")
    if "=" in part
]
# Agent-loop ceiling written into every profile.
HERMES_PROFILE_MAX_TURNS = int(os.getenv("HERMES_PROFILE_MAX_TURNS", "30"))
# Lifetime of the owner's JWT in a profile's .env (its DARE tools run as them).
HERMES_PROFILE_TOKEN_DAYS = int(os.getenv("HERMES_PROFILE_TOKEN_DAYS", "365"))
# A run's event stream may go this long without an event before DARE stops
# reading and asks Hermes for the run's state instead.
HERMES_STREAM_IDLE_SECONDS = int(os.getenv("HERMES_STREAM_IDLE_SECONDS", "180"))
# How long a background run keeps polling Hermes once its stream went quiet.
HERMES_RUN_WAIT_SECONDS = int(os.getenv("HERMES_RUN_WAIT_SECONDS", "1800"))
# How long a run waits for Hermes to load a new profile's DARE tools.
HERMES_TOOLS_WAIT_SECONDS = int(os.getenv("HERMES_TOOLS_WAIT_SECONDS", "90"))
# Most a research project may spend on agent runs, in USD (0 = no cap).
RESEARCH_PROJECT_SPEND_CAP_USD = float(os.getenv("RESEARCH_PROJECT_SPEND_CAP_USD", "0"))
# Identifies DARE to OpenAlex (paper search); joins its faster "polite pool".
OPENALEX_MAILTO = os.getenv("OPENALEX_MAILTO", "")
# Where a profile's MCP client reaches back to DARE. This is written into each
# profile's config.yaml, so it must be resolvable from the machine running the
# gateway, not from the browser.
DARE_MCP_GATEWAY_URL = os.getenv(
    "DARE_MCP_GATEWAY_URL",
    (
        (DARE_BACKEND_URL.rstrip("/") + "/mcp/api/gateway/")
        if DARE_BACKEND_URL
        else "http://127.0.0.1:8000/mcp/api/gateway/"
    ),
)

# Database toggle for local development
# Set to True to use PostgreSQL (same as staging/prod), False for SQLite
USE_POSTGRES = os.getenv("USE_POSTGRES", "False").lower() in ("true", "1", "yes")
# Proves a call comes from Socratic Bots. The fallback is public, so it is for
# debug mode only; internal endpoints refuse every call while the key is empty.
DARE_INTERNAL_KEY = os.getenv(
    "DARE_INTERNAL_KEY", "local-dev-internal-key" if DEBUG == "True" else ""
)


# SyftBox Configuration
SYFTBOX_ENABLED = os.getenv("SYFTBOX_ENABLED", "False") == "True"
SYFTBOX_DATASITES_ROOT = os.getenv("SYFTBOX_DATASITES_ROOT", None)
SYFTBOX_APP_NAME = os.getenv("SYFTBOX_APP_NAME", "dare")
SYFTBOX_BASE_URL = os.getenv("SYFTBOX_BASE_URL", "https://syftbox.net")
SYFTBOX_SYNC_INTERVAL_SECONDS = int(os.getenv("SYFTBOX_SYNC_INTERVAL_SECONDS", "300"))

# In-app platform assistant. The platform pays for its turns (system provider
# key), so the model is a cheap one and each user gets a daily message budget.
ASSISTANT_MODEL_IDENTIFIER = os.getenv("ASSISTANT_MODEL_IDENTIFIER", "gpt-6-luna")
ASSISTANT_DAILY_MESSAGE_LIMIT = int(os.getenv("ASSISTANT_DAILY_MESSAGE_LIMIT", "50"))
# Most an agent model Ask DARE recommends may cost, USD per million output tokens.
ASSISTANT_AGENT_MAX_OUTPUT_RATE = Decimal(
    os.getenv("ASSISTANT_AGENT_MAX_OUTPUT_RATE", "10")
)
