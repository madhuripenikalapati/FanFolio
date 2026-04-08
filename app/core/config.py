from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── App ───────────────────────────────────────────────────────────────────
    app_name: str = "FanFolio"
    debug: bool = False
    secret_key: str = ""

    # ── Auth / JWT ────────────────────────────────────────────────────────────
    # Generate with: python -c "import secrets; print(secrets.token_hex(32))"
    access_token_expire_minutes: int = Field(default=30, ge=1)
    refresh_token_expire_days: int = Field(default=30, ge=1)

    # ── Google OAuth ──────────────────────────────────────────────────────────
    # Set to your Web/Android/iOS Client ID to enforce audience validation
    google_client_id: str = ""

    # ── Analysis Cooldown (CIBIL-like: block re-analysis for N days) ──────────
    # Set ANALYSIS_COOLDOWN_DAYS=90 in .env to match a 90-day window
    analysis_cooldown_days: int = Field(default=90, ge=1, le=365)

    # ── Database ──────────────────────────────────────────────────────────────
    database_url: str
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=100)
    db_pool_timeout: int = Field(default=30, ge=5, le=120)
    db_pool_recycle: int = Field(default=1800, ge=300)   # seconds; recycle idle connections

    # ── YouTube Data API v3 ───────────────────────────────────────────────────
    youtube_api_key: str = ""

    # ── Instagram ─────────────────────────────────────────────────────────────
    instagram_access_token: str = ""
    instagram_business_account_id: str = ""
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    instagram_api_version: str = "v19.0"

    # ── Apify (X, TikTok, LinkedIn scraping) ─────────────────────────────────
    apify_api_key: str = ""
    apify_actor_twitter: str = "apidojo/tweet-scraper"
    apify_actor_tiktok: str = "clockworks/tiktok-profile-scraper"
    apify_actor_linkedin: str = "curious_coder/linkedin-profile-scraper"

    # ── News & Search ─────────────────────────────────────────────────────────
    news_api_key: str = ""
    serper_api_key: str = ""
    tavily_api_key: str = ""

    # ── Reddit (optional) ─────────────────────────────────────────────────────
    reddit_client_id: str = ""
    reddit_client_secret: str = ""
    reddit_user_agent: str = "FanFolio/1.0"

    # ── X / Twitter (optional) ────────────────────────────────────────────────
    twitter_bearer_token: str = ""

    # ── AI / LLM ──────────────────────────────────────────────────────────────
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    grok_api_key: str = ""
    grok_model: str = "grok-2"
    openrouter_api_key: str = ""
    openrouter_model: str = "google/gemma-3-27b-it:free"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"


settings = Settings()
