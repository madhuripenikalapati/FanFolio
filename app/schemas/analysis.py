from datetime import datetime

from pydantic import BaseModel


class AnalysisJobOut(BaseModel):
    analysis_id: str
    creator_id: str
    status: str
    message: str = "Analysis started. Poll /analysis/{analysis_id} for results."


class AnalysisResultOut(BaseModel):
    analysis_id: str
    creator_id: str
    status: str

    # Raw signals
    youtube_data: dict | None = None
    instagram_data: dict | None = None
    trends_data: dict | None = None
    news_data: dict | None = None
    social_data: dict | None = None
    life_events: dict | None = None
    controversy_signals: dict | None = None

    # Scores — blended (rules × weight + LLM judge × weight)
    scores: dict | None = None

    # Prediction — trajectory + blended forecast (replaces old simple forecast)
    forecast: dict | None = None  # now contains: predicted_views, trajectory, blend_metadata

    # Revenue
    revenue_proxy: dict | None = None

    # Narrative & transparency
    narrative: str | None = None
    signal_quality: dict | None = None
    error: str | None = None

    created_at: datetime | None = None
    updated_at: datetime | None = None

    class Config:
        from_attributes = True
