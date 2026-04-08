from pydantic import BaseModel


class UpcomingVideoInput(BaseModel):
    title: str | None = None
    description: str | None = None
    publish_date: str | None = None
    format: str | None = None


class AnalyzeRequest(BaseModel):
    channel_input: str          # YouTube channel ID, handle (@name), or full URL
    instagram_username: str | None = None
    twitter_handle: str | None = None
    tiktok_handle: str | None = None
    linkedin_url: str | None = None
    facebook_url: str | None = None
    upcoming_video: UpcomingVideoInput | None = None


class CreatorOut(BaseModel):
    id: str
    youtube_channel_id: str | None
    name: str | None
    handle: str | None
    thumbnail_url: str | None
    instagram_username: str | None = None
    twitter_handle: str | None = None
    tiktok_handle: str | None = None
    facebook_url: str | None = None
    linkedin_url: str | None = None

    class Config:
        from_attributes = True
