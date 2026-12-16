from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base
from core.timeutil import utcnow


class EpisodeAirTime(Base):
    """UTC air timestamp for one episode, keyed by its provider show identity.

    The calendar computation resolves these from Trakt (when the user is
    connected) or TVMaze and caches them so episode/season pages can render
    the same timezone-aware local date without calling either provider on
    every page view. Date-only provider air dates remain the fallback when no
    timestamp is known.
    """

    __tablename__ = "episode_air_times"
    __table_args__ = (
        UniqueConstraint(
            "show_source", "show_external_id", "season_number", "episode_number",
            name="uq_episode_air_times_key",
        ),
        Index("ix_episode_air_times_show", "show_source", "show_external_id"),
    )

    id               : Mapped[int]      = mapped_column(Integer, primary_key=True)
    show_source      : Mapped[str]      = mapped_column(String(10), nullable=False)  # "tmdb" | "tvdb"
    show_external_id : Mapped[int]      = mapped_column(Integer, nullable=False)
    season_number    : Mapped[int]      = mapped_column(Integer, nullable=False)
    episode_number   : Mapped[int]      = mapped_column(Integer, nullable=False)
    air_datetime_utc : Mapped[str]      = mapped_column(String(32), nullable=False)  # ISO 8601 UTC
    source           : Mapped[str]      = mapped_column(String(20), nullable=False)  # "trakt" | "tvmaze"
    fetched_at       : Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
