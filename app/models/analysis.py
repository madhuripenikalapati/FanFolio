import uuid

from sqlalchemy import Column, DateTime, Enum, ForeignKey, Text, func
from sqlalchemy.dialects.postgresql import JSON, UUID
from sqlalchemy.orm import relationship

from app.db.session import Base


class AnalysisStatus:
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class CreatorAnalysis(Base):
    __tablename__ = "creator_analyses"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    creator_id = Column(UUID(as_uuid=True), ForeignKey("creators.id"), nullable=False, index=True)
    status = Column(
        Enum("pending", "processing", "completed", "failed", name="analysis_status"),
        default="pending",
        nullable=False,
    )

    # Input context
    upcoming_video = Column(JSON, nullable=True)    # optional upcoming video details

    # Raw signals from each collector
    youtube_data = Column(JSON, nullable=True)
    instagram_data = Column(JSON, nullable=True)
    twitter_data = Column(JSON, nullable=True)       # X / Twitter
    facebook_data = Column(JSON, nullable=True)      # Facebook page / profile
    trends_data = Column(JSON, nullable=True)
    news_data = Column(JSON, nullable=True)
    social_data = Column(JSON, nullable=True)        # Apify: TikTok, LinkedIn, etc.
    life_events = Column(JSON, nullable=True)
    controversy_signals = Column(JSON, nullable=True)

    # Processed output
    scores = Column(JSON, nullable=True)            # per-category scores
    forecast = Column(JSON, nullable=True)          # P10/P50/P90
    revenue_proxy = Column(JSON, nullable=True)
    narrative = Column(Text, nullable=True)         # LLM-generated thesis
    underwriting_report = Column(JSON, nullable=True)  # full AI Underwriting Report
    error = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    creator = relationship("Creator", backref="analyses")
