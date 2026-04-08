import uuid

from sqlalchemy import Column, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import UUID

from app.db.session import Base


class Creator(Base):
    __tablename__ = "creators"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    youtube_channel_id = Column(String, unique=True, nullable=True, index=True)
    handle_normalized = Column(String, unique=True, nullable=True, index=True)  # canonical input key
    name = Column(String, nullable=True)
    handle = Column(String, nullable=True)
    thumbnail_url = Column(Text, nullable=True)

    # Social handles — persisted across analyses for profile display + re-use
    instagram_username = Column(String, nullable=True)
    twitter_handle = Column(String, nullable=True)
    tiktok_handle = Column(String, nullable=True)
    facebook_url = Column(String, nullable=True)
    linkedin_url = Column(String, nullable=True)

    analysis_cooldown_until = Column(DateTime(timezone=True), nullable=True)    # CIBIL-like lock
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
