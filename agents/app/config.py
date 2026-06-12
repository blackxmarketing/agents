from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven configuration for the orchestrator service."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Supabase project (service role bypasses RLS — keep this key secret)
    supabase_url: str = ""
    supabase_service_role_key: str = ""

    # Shared secret the Next.js app sends in X-API-Key
    orchestrator_api_key: str = "dev-key-change-me"

    # Gate policy
    budget_escalation_threshold_cents: int = 500_000  # $5,000
    superlative_terms: str = "#1,best,greatest,top-rated,number one"

    # Optional ad platform credentials (used by the paid-ads worker)
    google_ads_developer_token: str = ""
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""


settings = Settings()
