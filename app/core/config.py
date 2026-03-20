from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # App
    app_name: str = "FanFolio"
    debug: bool = False
    secret_key: str = ""

    # Database
    database_url: str

    # YouTube
    youtube_api_key: str = ""

    # Instagram
    instagram_access_token: str = ""
    instagram_business_account_id: str = ""
    instagram_app_id: str = ""
    instagram_app_secret: str = ""

    # Apify (Instagram, TikTok, X, LinkedIn scraping)
    apify_api_key: str = ""

    # News & Search
    news_api_key: str = ""
    serper_api_key: str = ""
    tavily_api_key: str = ""

    # Reddit (optional)
    reddit_client_id: str = ""
    reddit_client_secret: str = ""
    reddit_user_agent: str = "FanFolio/1.0"

    # X / Twitter (optional)
    twitter_bearer_token: str = ""

    # SocialBlade (optional)
    socialblade_api_key: str = ""

    # AI
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"
    grok_api_key: str = ""
    grok_model: str = "grok-2"
    openrouter_api_key: str = ""
    openrouter_model: str = "google/gemma-3-27b-it:free"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"

    # Instagram API
    instagram_api_version: str = "v19.0"

    # Apify actor IDs
    apify_actor_twitter: str = "apidojo/tweet-scraper"
    apify_actor_tiktok: str = "clockworks/tiktok-profile-scraper"
    apify_actor_linkedin: str = "curious_coder/linkedin-profile-scraper"
    apify_actor_instagram: str = "apify/instagram-profile-scraper"

    class Config:
        env_file = ".env"


settings = Settings()
