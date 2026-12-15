from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Player(Base):
    __tablename__ = "players"

    puuid: Mapped[str] = mapped_column(String(100), primary_key=True)
    game_name: Mapped[str] = mapped_column(String(64), nullable=False)
    tag_line: Mapped[str] = mapped_column(String(16), nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False, default="tw2")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Match(Base):
    __tablename__ = "matches"

    match_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown", index=True)
    patch: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown", index=True)
    elo_bucket: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown", index=True
    )
    game_datetime: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    game_version: Mapped[str] = mapped_column(String(128), nullable=False)
    tft_set_number: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    queue_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    participants: Mapped[list["Participant"]] = relationship(
        back_populates="match", cascade="all, delete-orphan"
    )


class Participant(Base):
    __tablename__ = "participants"

    match_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("matches.match_id", ondelete="CASCADE"), primary_key=True
    )
    puuid: Mapped[str] = mapped_column(String(100), primary_key=True, index=True)
    placement: Mapped[int] = mapped_column(Integer, nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    gold_left: Mapped[int] = mapped_column(Integer, nullable=False)
    last_round: Mapped[int] = mapped_column(Integer, nullable=False)
    total_damage_to_players: Mapped[int] = mapped_column(Integer, nullable=False)
    units: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    traits: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)

    match: Mapped["Match"] = relationship(back_populates="participants")


class StaticAsset(Base):
    __tablename__ = "static_assets"

    category: Mapped[str] = mapped_column(String(32), primary_key=True)
    api_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    locale: Mapped[str] = mapped_column(String(16), primary_key=True, default="zh_TW")
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    icon_url: Mapped[str | None] = mapped_column(String(512))
    ddragon_version: Mapped[str] = mapped_column(String(32), nullable=False)
    extra: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TrackedPlayer(Base):
    """High-elo ladder players or custom-tracked pros/streamers for dataset crawling."""

    __tablename__ = "tracked_players"

    puuid: Mapped[str] = mapped_column(String(100), primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    league_points: Mapped[int | None] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TeamPlannerCode(Base):
    """Official champion -> numeric Team Planner Code mapping per TFT set."""

    __tablename__ = "team_planner_codes"

    tft_set: Mapped[str] = mapped_column(String(32), primary_key=True)
    character_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    planner_code: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PatchRelease(Base):
    """Official TFT patch & hotfix releases with timestamps and structured balance changes."""

    __tablename__ = "patch_releases"

    patch_tag: Mapped[str] = mapped_column(String(64), primary_key=True)
    base_patch: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    is_hotfix: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    released_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    source_url: Mapped[str] = mapped_column(String(512), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    raw_summary: Mapped[str] = mapped_column(String(4000), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
