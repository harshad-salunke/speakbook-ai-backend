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

    # Where generated PDFs/HTML live when Supabase Storage is not configured.
    storage_dir: str = "./storage"

    # A voice session's in-memory state (pending confirmation, follow-up slot) lives this long.
    session_ttl_seconds: int = 900
    conversation_retention_days: int = 30

    @property
    def ai_enabled(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def is_dev(self) -> bool:
        return self.app_env in ("dev", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
