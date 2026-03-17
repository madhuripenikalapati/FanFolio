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

    class Config:
        env_file = ".env"


settings = Settings()
