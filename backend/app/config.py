from pydantic_settings import BaseSettings
from pydantic import model_validator
from functools import lru_cache


class Settings(BaseSettings):
    # Environment
    environment: str = "production"  # development, staging, production

    # OpenAI
    openai_api_key: str
    # Optional second key for chosen education tenants (e.g. Admizz, which has its own OpenAI budget). Every other tenant keeps
    # openai_api_key. A site uses this key only when it is listed in education_openai_key_sites AND the key is set; either one empty
    # means the global key (today's behaviour). See app/services/openai_keys.py.
    education_openai_api_key: str = ""
    education_openai_key_sites: str = ""  # comma-separated site ids, e.g. "admizz-test,admizz"

    # Pinecone
    pinecone_api_key: str
    pinecone_host: str
    pinecone_index_name: str = "zunkiree-search"

    # Database
    database_url: str
    # Supavisor session-mode pooler (port 5432) enforces a project-wide client
    # ceiling shared by stage AND prod (same Supabase project — see
    # CLAUDE.md / [[zunkiree_environment_topology]]). Leave unset to fall back
    # to environment-aware defaults in database.py, sized so stage can never
    # consume enough of the shared ceiling to starve prod.
    db_pool_size: int | None = None
    db_max_overflow: int | None = None
    # uvicorn --workers count for THIS process. Each worker runs its own
    # engine/pool, so the per-worker pool sizing in database.py is divided by
    # this to keep the process-wide (worker_count x pool) total on-budget.
    # Must match the --workers flag actually used to launch this process —
    # see Dockerfile:18 (prod) / docker-compose.yml:91 (stage). Leave unset to
    # fall back to environment-aware defaults in database.py that assume the
    # current documented worker counts (prod=2, staging=1).
    uvicorn_workers: int | None = None

    # Z4 inbound webhook dispatcher — one asyncio task per container, started
    # in main.py's lifespan. On by default everywhere (stage + prod both run
    # it; SKIP LOCKED keeps concurrent pickers correct against the shared
    # Supabase). The P2 clinic lane (a single-purpose container serving only
    # the clinic agent) sets this false: the dispatcher would otherwise spend
    # the lane's 2-socket DB budget and CPU doing Stella work that belongs to
    # the main prod API container. One lane, one job. See P2 brief §4 B2.
    enable_inbound_dispatcher: bool = True
    # Run Base.metadata.create_all() at startup. Default on = unchanged behavior. Stage and prod share one
    # Supabase DB, so with this on a new model auto-creates its table there without migration review.
    # Set AUTO_CREATE_TABLES=false once schema changes are migration-only.
    auto_create_tables: bool = True
    # Education agent: accept a tapped UI action only if it points at a block shown in this session and asks for
    # something that block offered (see education_actions.py). A rejected tap is dropped and the turn continues as
    # plain typed text. On by default; the switch exists for emergency rollback.
    education_validate_block_actions: bool = True
    education_label_echo: bool = True  # a typed message equal to a chip/tile/option label from the last assistant turn is treated as that tap
    # Education agent: show a result card together with its companions (profile summary, next-step buttons) as a fixed
    # composition per intent (education_compositions.py). Off = the single card only. On by default.
    education_compositions: bool = True
    # Education agent: the one-line sentence that introduces a card is written by code from the card itself (English
    # only; see education_leadins.py) instead of by the LLM, which sometimes contradicted the card. Off = LLM-written.
    education_template_leadins: bool = True
    # Education agent: check the plain text the LLM writes (English only) and drop sentences that make a risky claim nothing we
    # hold backs, or that offer universities/programs we have no data for (see education_grounding.py). The reply is sent
    # once checked instead of word by word. Off = streamed unchecked.
    education_grounding_check: bool = True
    # Education agent: for the site_ids listed here (comma list, English only) a knowledge-base miss on a SAFE topic gets a short,
    # hedged, code-checked general answer, and a miss on a RESTRICTED topic gets a clear sentence, both without handing the chat to a
    # person (see education_general.py). Empty (default) = off everywhere: behaviour is exactly as before.
    education_general_answers_sites: str = ""
    # Education agent: one small temperature-0 AI call reads what a typed message MEANS (any wording or language) as fixed choices only:
    # a topic, a country that exists in the catalog, a few validated numbers, a confidence (see education_understanding.py). The code
    # validates every field and builds every card and link itself; the AI writes nothing a student sees. Below the confidence floor, on
    # a failure or on a timeout the keyword rules decide exactly as before. Off by default.
    education_ai_understanding: bool = False
    education_understanding_min_confidence: float = 0.7
    education_understanding_timeout_s: float = 4.0
    # Speed limits for the education agent's slow path (see education_kb_blocks.py and education_agent.py). A call past its limit
    # is given up and the turn continues without it (a plain text answer); the whole turn must finish by the budget.
    education_shape_timeout_s: float = 3.0       # the LLM that classifies an open question when the keyword rules cannot
    education_kb_block_timeout_s: float = 3.0    # the LLM that builds a card from the retrieved text
    education_turn_budget_s: float = 9.0         # the agent emits "done" by then, with the best text it has
    # P4 B2: background pre-warm of the clinic org cache + one OpenAI
    # warm-up call at container start (see clinic_prewarm.py). Additive,
    # config-level rollback (vision §8.12) — default on, off flips the lane
    # back to today's cold-first-turn behaviour with no code change.
    enable_clinic_prewarm: bool = True

    @model_validator(mode="after")
    def fix_database_url(self):
        if self.database_url.startswith("postgresql://"):
            self.database_url = self.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
        return self

    # App
    api_secret_key: str = "change-this-in-production"
    allowed_origins: str = "http://localhost:3000,http://localhost:5173"

    # Query settings
    max_query_length: int = 500
    top_k_chunks: int = 5
    confidence_threshold: float = 0.25
    # Skip the rerank LLM call when it cannot change which chunks are kept (no more candidates than slots): it would only reorder them.
    # true (default) = skip; false = always rerank in the ambiguous zone, as before.
    search_rerank_skip_no_trim: bool = True

    # LLM Configuration
    llm_provider: str = "openai"  # Future: anthropic, azure, etc.
    llm_model: str = "gpt-4o-mini"  # Default: cheap, fast model
    llm_model_premium: str = "gpt-4o"  # Premium: for complex/enterprise queries
    llm_temperature: float = 0.3
    # SBAL-Z13 F7: bound on the voice knowledge prefetch (seconds). A real
    # setting (env VOICE_KNOWLEDGE_PREFETCH_TIMEOUT_S) so F7 can be tuned or
    # effectively switched off (large value) as a config flip with rollback.
    voice_knowledge_prefetch_timeout_s: float = 1.5
    llm_max_tokens: int = 500
    # SBAL demo-hardening (review on #127): the clinic agent's non-voice
    # retry (clinic_agent.py) uses a DIFFERENT model than the one that just
    # timed out, since a same-model retry is more likely to hit the same
    # stalled infra. gpt-4.1-mini: same cost/quality tier as the gpt-4o-mini
    # default, solid tool-calling, different model family/serving path.
    clinic_agent_fallback_model: str = "gpt-4.1-mini"

    # SMTP / Email verification
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""

    # Stripe
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""

    # eSewa
    esewa_merchant_code: str = ""
    esewa_secret_key: str = ""
    esewa_sandbox: bool = True

    # Khalti
    khalti_secret_key: str = ""
    khalti_sandbox: bool = True

    # Embeddings
    embedding_model: str = "text-embedding-3-large"
    embedding_dimensions: int = 3072

    # Agenticom Sync (legacy global secret; per-tenant credentials in tenant_backend_credentials)
    agenticom_api_url: str = ""  # e.g., https://api-agenticom.zunkireelabs.com
    agenticom_sync_secret: str = ""  # Shared secret for X-Sync-Secret header (legacy fallback only)

    # Per-tenant backend credentials encryption (Z2)
    backend_credentials_encryption_key: str = ""  # Fernet key, required before any per-tenant credential row is created

    # Z6 — per-tenant admin API for Stella callers
    master_admin_key: str = ""  # Required for tenant create/delete; empty → master endpoints hard-fail 401 master_admin_key_not_configured
    widget_script_base_url: str = ""  # Vercel CDN base for the embed bundle, e.g. https://zunkiree-search-v1.vercel.app
    # Public API URL embedded into widget_script's data-api-url attribute so
    # shopper widgets call the right backend. Stage VPS sets to
    # https://staging-api.zunkireelabs.com; prod VPS sets to
    # https://api.zunkireelabs.com. Empty falls back to prod URL with a logged
    # warning (preserves Z6 behavior on misconfigured deploys).
    widget_data_api_url: str = ""

    # ClinicMD integration (clinic website_type agent). Optional — clinic
    # tools return a clean error if unset. Anon key only, never service_role.
    clinicmd_supabase_url: str | None = None
    clinicmd_supabase_anon_key: str | None = None

    # Zennly integration (clinic website_type agent, tenant_backend_credentials.backend_type
    # == "zennly" — e.g. SBAL). Sibling of the ClinicMD config above: optional, anon key only,
    # never service_role. See app/services/zennly_client.py.
    zennly_supabase_url: str | None = None
    zennly_supabase_anon_key: str | None = None

    # SBAL-Z2: the clinic lane's internal URL, for the prod API's chatbot DM
    # path to reach POST /api/v1/query/stream on it. Only the prod API uses
    # this — it must NOT import/run clinic_agent itself (one worker per
    # process is required for the in-process confirmation gate; the prod API
    # runs 2). Private-network address, e.g. http://zunkiree-clinic-prod:8000
    # (docker-compose.yml). Optional — a clinic DM returns a polite fallback,
    # never silence, when unset.
    clinic_lane_url: str = ""
    clinic_lane_timeout_seconds: float = 20.0

    # edgeX quotation lead-submit (HR Goel demo, website_type == "it_solutions").
    # Optional — hr_goel_tools returns a clean error if unset. Integration key
    # is server-side only: never logged, never sent to the client.
    edgex_stage_base: str = ""
    edgex_hrgoel_tenant_slug: str = ""
    edgex_hrgoel_form_slug: str = ""
    edgex_hrgoel_integration_key: str = ""
    # Shared secret EdgeX sends as X-EdgeX-Key when it calls /query/stream for an education tenant (website-chat AI replies).
    # Unset = the header is ignored and the endpoint behaves exactly as before.
    edgex_server_key: str = ""
    # Sites whose /query/stream accepts channel "whatsapp" (safe answers from the site's own pages; education_whatsapp.py),
    # comma-separated site ids. Empty (default) = off everywhere.
    education_whatsapp_sites: str = ""

    # Meta Messaging / Chatbot
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_verify_token: str = ""
    chatbot_encryption_key: str = ""  # Fernet key for encrypting page_access_tokens
    chatbot_max_history: int = 10
    chatbot_conversation_ttl_days: int = 7

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


@lru_cache()
def get_settings() -> Settings:
    return Settings()
