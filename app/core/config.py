"""Environment-driven settings. Every variable is listed in backend/.env.example."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # str_strip_whitespace: values pasted into hosting dashboards often carry a trailing newline.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", str_strip_whitespace=True)

    app_env: str = "dev"  # dev | prod (test is used only by the pytest harness)
    app_secret: str = "dev-secret-change-me"  # signs short public document links
    cors_origins: str = ""
    public_base_url: str = "http://localhost:8000"  # used to build PDF share links

    # Supabase Postgres is the only database (dev and prod). Use the session pooler:
    # postgresql+asyncpg://postgres.<ref>:<pass>@aws-0-ap-south-1.pooler.supabase.com:5432/postgres
    database_url: str = ""
    db_pool_size: int = 5
    db_max_overflow: int = 5

    # Supabase auth. JWKS (ES256/RS256) verification in prod; empty in dev = unverified decode
    # plus "dev:<uuid>" device tokens so the app runs with no Supabase project at all.
    supabase_url: str = ""
    supabase_jwks_url: str = ""
    supabase_service_key: str = ""  # optional: Storage uploads for documents
    supabase_storage_bucket: str = "documents"

    # Gemini. Without a key, language features answer "AI key not set" and the rules engine
    # keeps logging, questions and bills working.
    gemini_api_key: str = ""
    gemini_model_primary: str = "gemini-3.5-flash-lite"
    gemini_model_fallback: str = "gemini-3.1-flash-lite"
    gemini_vision_model: str = "gemini-3.1-flash-lite"
    gemini_tts_model: str = "gemini-3.8-flash-tts"
    gemini_tts_voice: str = "Kore"
    # Who speaks the answers: "cloud" = Gemini voice (same natural voice on every phone, needs
    # internet), "device" = the phone's own Android voice (instant, offline, quality varies).
    # Either way the other one is used as a fallback.
    tts_provider: str = "cloud"

    # Speaky (AI counter assistant). Ears + brain = Gemini (the turn's audio, held in memory for
    # that turn only, is heard and understood in one call); mouth = Gemini TTS, one voice per
    # language: GEMINI_TTS_VOICE_<LANG> (e.g. GEMINI_TTS_VOICE_KN=Kore), else GEMINI_TTS_VOICE.
    # Empty SPEAKY_AUDIO_MODEL = GEMINI_MODEL_PRIMARY (it must accept audio input).
    speaky_audio_model: str = ""
    # Longest Speaky turn accepted, in seconds of 16 kHz audio (the phone stops at 60 s).
    speaky_max_turn_seconds: int = 65
    # Speaky turns not linked to a bill are deleted after this many days.
    speaky_retention_days: int = 30

    # Where generated PDFs/HTML live when Supabase Storage is not configured.
    storage_dir: str = "./storage"

    # A voice session's state (pending confirmation, follow-up slot) lives this long.
    session_ttl_seconds: int = 900
    # Where that state lives: "db" (voice_sessions table; works with many workers/replicas)
    # or "memory" (one process only, slightly faster).
    session_store: str = "db"
    conversation_retention_days: int = 30

    # Per user, per minute, on routes that call Gemini (voice turns, agents, extraction…).
    # 0 turns the limit off. "memory": each worker counts on its own (limit × workers); "db": one count
    # shared by every worker and replica, in the database (PLAN F14, DECISIONS D46).
    # One spoken turn can make 2–3 counted calls (/v1/turn + /v1/tts…): 120 ≈ 40+ turns a minute,
    # which no owner reaches, while still capping abuse (finale audit BUG-06: 30 blocked fast testers).
    ai_rate_limit_per_min: int = 120
    rate_limit_store: str = "memory"

    # Protects POST /v1/jobs/* (daily scheme check, insight rebuild) called by a cron.
    jobs_token: str = ""
    # Official feeds the daily scheme job reads (comma separated https URLs). Default: the
    # Press Information Bureau (Government of India) press-release RSS feed. Override with the
    # SCHEME_SOURCES env var to add or replace sources.
    scheme_sources: str = "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3"
    # Firebase Cloud Messaging server key (legacy HTTP API). Empty = notifications are stored and
    # shown in the app / by the phone's daily check instead of being pushed.
    fcm_server_key: str = ""
    # Screenshots / bill photos the owner did not save are deleted after this many days.
    scan_retention_days: int = 30

    @property
    def ai_enabled(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"

    @property
    def jwks_url(self) -> str:
        """SUPABASE_JWKS_URL, or the project's standard JWKS endpoint from SUPABASE_URL."""
        if self.supabase_jwks_url:
            return self.supabase_jwks_url
        if self.supabase_url.startswith("http"):
            return self.supabase_url.rstrip("/") + "/auth/v1/.well-known/jwks.json"
        return ""

    def problems(self) -> list[str]:
        """Settings that make a deployment unsafe. In prod the server refuses to start with any."""
        out = []
        if self.app_env not in ("dev", "test", "prod"):
            out.append(f"APP_ENV must be dev, test or prod (got {self.app_env!r})")
        if self.is_prod:
            if self.app_secret in ("", "dev-secret-change-me") or len(self.app_secret) < 32:
                out.append("APP_SECRET must be a random string of at least 32 characters "
                           "(it signs public document links)")
            if not self.jwks_url.startswith("https://"):
                out.append("SUPABASE_URL or SUPABASE_JWKS_URL (https) is required to verify sign-ins")
            if self.database_url.startswith("sqlite"):
                out.append("DATABASE_URL must be the Supabase Postgres connection string")
        return out

    @property
    def is_dev(self) -> bool:
        return self.app_env in ("dev", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
