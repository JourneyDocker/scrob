"""Resolve real UTC episode air timestamps from Trakt or TVMaze.

Date-only TMDB/TheTVDB air dates cannot be converted between timezones
meaningfully. When an actual timestamp is available we prefer Trakt for users
with a connected Trakt account and fall back to TVMaze otherwise. Timestamps
are cached in `episode_air_times`; calendar entries and episode/season APIs
carry them to the frontend, which formats them in the viewer's timezone.
"""

import asyncio
import logging
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core import trakt as trakt_client
from core.timeutil import utcnow
from models.episode_air_time import EpisodeAirTime
from models.users import UserSettings

logger = logging.getLogger(__name__)

TVMAZE_BASE = "https://api.tvmaze.com"
HTTP_TIMEOUT = 20.0
TVMAZE_USER_AGENT = "Scrob (+https://github.com/ellite/scrob)"
AIR_TIME_CACHE_TTL = timedelta(days=7)
_AIR_TIME_FETCH_CONCURRENCY = 4
_TVMAZE_MAX_CALLS = 18
_TVMAZE_PERIOD_SECONDS = 10.0


class _RateLimiter:
    """Sliding-window limiter for TVMaze's 20 calls / 10 seconds per IP."""

    def __init__(self, max_calls: int, period: float) -> None:
        self._max_calls = max_calls
        self._period = period
        self._calls: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= self._period:
                    self._calls.popleft()
                if len(self._calls) < self._max_calls:
                    self._calls.append(now)
                    return
                delay = self._period - (now - self._calls[0])
                await asyncio.sleep(max(delay, 0.0))


_TVMAZE_LIMITER = _RateLimiter(_TVMAZE_MAX_CALLS, _TVMAZE_PERIOD_SECONDS)


def normalize_air_datetime(value: Any) -> str | None:
    """Normalise a provider ISO timestamp to canonical UTC (`...Z`), or None.

    Date-only strings are deliberately rejected: they are not instants and
    must keep using the raw `air_date` fallback.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or "T" not in text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def parse_trakt_episodes(rows: Any) -> dict[tuple[int, int], str]:
    out: dict[tuple[int, int], str] = {}
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        season = _as_int(row.get("season"))
        number = _as_int(row.get("number"))
        if season is None or number is None:
            continue
        stamp = normalize_air_datetime(row.get("first_aired"))
        if stamp:
            out[(season, number)] = stamp
    return out


def parse_tvmaze_episodes(rows: Any) -> dict[tuple[int, int], str]:
    out: dict[tuple[int, int], str] = {}
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        season = _as_int(row.get("season"))
        number = _as_int(row.get("number"))
        if season is None or number is None:
            continue
        stamp = normalize_air_datetime(row.get("airstamp"))
        if stamp:
            out[(season, number)] = stamp
    return out


def _title_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _year(value: Any) -> int | None:
    if value is None:
        return None
    match = re.match(r"\s*(\d{4})", str(value))
    return int(match.group(1)) if match else None


def select_tvmaze_show_id(results: Any, title: str, year: Any = None) -> int | None:
    """Pick a TVMaze search result only when its title (and year) match exactly.

    TVMaze's fuzzy search returns unrelated shows for ambiguous titles; a loose
    match would attach wrong air timestamps, so keep this deliberately strict.
    """
    if not isinstance(results, list):
        return None
    target = _title_key(title)
    if not target:
        return None
    target_year = _year(year)
    for entry in results:
        if not isinstance(entry, dict):
            continue
        show = entry.get("show") if isinstance(entry.get("show"), dict) else entry
        if not isinstance(show, dict) or _title_key(show.get("name")) != target:
            continue
        premiered_year = _year(show.get("premiered"))
        if target_year and premiered_year and abs(target_year - premiered_year) > 1:
            continue
        show_id = _as_int(show.get("id"))
        if show_id is not None:
            return show_id
    return None


def show_key_for_show(show: Any) -> tuple[str, int] | None:
    if show is None:
        return None
    tmdb_id = _as_int(getattr(show, "tmdb_id", None))
    tvdb_id = _as_int(getattr(show, "tvdb_id", None))
    canonical = getattr(show, "canonical_source", None)
    tvdb_canonical = canonical == "tvdb" or tmdb_id is None
    if tvdb_canonical and tvdb_id is not None:
        return ("tvdb", tvdb_id)
    if tmdb_id is not None:
        return ("tmdb", tmdb_id)
    if tvdb_id is not None:
        return ("tvdb", tvdb_id)
    return None


def show_key_for_entry(entry: dict) -> tuple[str, int] | None:
    tmdb_id = _as_int(entry.get("show_tmdb_id"))
    if tmdb_id is not None:
        return ("tmdb", tmdb_id)
    tvdb_id = _as_int(entry.get("show_tvdb_id"))
    if tvdb_id is not None:
        return ("tvdb", tvdb_id)
    return None


async def lookup_air_times(
    db: AsyncSession,
    show_source: str,
    show_external_id: int,
    season_number: int | None = None,
) -> dict[tuple[int, int], str]:
    """Return cached `{(season, episode): iso_utc}` for one show."""
    try:
        stmt = select(EpisodeAirTime).where(
            EpisodeAirTime.show_source == show_source,
            EpisodeAirTime.show_external_id == show_external_id,
        )
        if season_number is not None:
            stmt = stmt.where(EpisodeAirTime.season_number == season_number)
        result = await db.execute(stmt)
        rows = result.scalars().all()
    except Exception as exc:  # optional enrichment must never break a page
        logger.debug("Air time lookup failed for %s %s: %s", show_source, show_external_id, exc)
        return {}
    out: dict[tuple[int, int], str] = {}
    for row in rows or []:
        if getattr(row, "show_source", None) != show_source or getattr(row, "show_external_id", None) != show_external_id:
            continue
        season = getattr(row, "season_number", None)
        episode = getattr(row, "episode_number", None)
        stamp = getattr(row, "air_datetime_utc", None)
        if isinstance(season, int) and isinstance(episode, int) and isinstance(stamp, str):
            out[(season, episode)] = stamp
    return out


async def lookup_air_time(
    db: AsyncSession,
    show_source: str,
    show_external_id: int,
    season_number: int,
    episode_number: int,
) -> str | None:
    times = await lookup_air_times(db, show_source, show_external_id, season_number=season_number)
    return times.get((season_number, episode_number))


async def get_trakt_context(db: AsyncSession, user_id: int) -> tuple[str, str] | None:
    """Return `(client_id, access_token)` when the user has a usable Trakt connection."""
    try:
        result = await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))
        settings = result.scalar_one_or_none()
        client_id = getattr(settings, "trakt_client_id", None)
        access_token = getattr(settings, "trakt_access_token", None)
        if not isinstance(client_id, str) or not client_id.strip():
            return None
        if not isinstance(access_token, str) or not access_token.strip():
            return None
        from routers.trakt import ensure_valid_trakt_token_for_user

        token = await ensure_valid_trakt_token_for_user(user_id)
        return (client_id, token)
    except Exception as exc:
        logger.warning("Trakt connection unavailable for air times (user %s): %s", user_id, exc)
        return None


async def _tvmaze_get(client: httpx.AsyncClient, path: str, params: dict | None = None) -> Any:
    for attempt in range(3):
        await _TVMAZE_LIMITER.wait()
        response = await client.get(f"{TVMAZE_BASE}{path}", params=params or None)
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            try:
                delay = float(retry_after)
            except (TypeError, ValueError):
                delay = 2.0 * (attempt + 1)
            await asyncio.sleep(max(delay, 1.0))
            continue
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
    return None


async def _fetch_trakt_group(
    client: httpx.AsyncClient,
    trakt_ctx: tuple[str, str],
    meta: dict,
    show_source: str,
    show_external_id: int,
    target_keys: set[tuple[int, int]],
) -> dict[tuple[int, int], str]:
    client_id, access_token = trakt_ctx
    slug: str | None = None
    try:
        if show_source == "tmdb":
            slug = await trakt_client.resolve_trakt_id(
                client_id, "tmdb", show_external_id, "show", client=client
            )
        elif show_source == "tvdb":
            slug = await trakt_client.resolve_trakt_id(
                client_id, "tvdb", show_external_id, "show", client=client
            )
        if not slug and show_source == "tmdb" and meta.get("tvdb_id"):
            slug = await trakt_client.resolve_trakt_id(
                client_id, "tvdb", meta["tvdb_id"], "show", client=client
            )
        if not slug and show_source == "tvdb" and meta.get("tmdb_id"):
            slug = await trakt_client.resolve_trakt_id(
                client_id, "tmdb", meta["tmdb_id"], "show", client=client
            )
    except Exception as exc:
        logger.debug("Trakt show lookup failed for %s %s: %s", show_source, show_external_id, exc)
        return {}
    if not slug:
        return {}

    found: dict[tuple[int, int], str] = {}
    seasons = sorted({season for season, _episode in target_keys})
    for season in seasons:
        try:
            rows = await trakt_client.get_season_episodes(
                client_id, access_token, slug, season, client=client
            )
        except Exception as exc:
            logger.debug("Trakt episode air times failed for %s season %s: %s", slug, season, exc)
            continue
        for key, stamp in parse_trakt_episodes(rows).items():
            if key in target_keys:
                found[key] = stamp
    return found


async def _fetch_tvmaze_group(
    client: httpx.AsyncClient,
    meta: dict,
    show_source: str,
    show_external_id: int,
    target_keys: set[tuple[int, int]],
) -> dict[tuple[int, int], str]:
    show_id: int | None = None
    tvdb_id = _as_int(meta.get("tvdb_id"))
    if show_source == "tvdb":
        tvdb_id = _as_int(show_external_id)
    if tvdb_id is not None:
        try:
            data = await _tvmaze_get(client, "/lookup/shows", {"thetvdb": tvdb_id})
        except Exception as exc:
            logger.debug("TVMaze TVDB lookup failed for %s: %s", tvdb_id, exc)
            data = None
        if isinstance(data, dict):
            show_id = _as_int(data.get("id"))
    if show_id is None:
        title = meta.get("title") or ""
        if not title:
            return {}
        try:
            results = await _tvmaze_get(client, "/search/shows", {"q": title})
        except Exception as exc:
            logger.debug("TVMaze search failed for %r: %s", title, exc)
            return {}
        show_id = select_tvmaze_show_id(results, title, meta.get("year"))
    if show_id is None:
        return {}

    params = {"specials": 1} if any(season == 0 for season, _ep in target_keys) else None
    try:
        rows = await _tvmaze_get(client, f"/shows/{show_id}/episodes", params)
    except Exception as exc:
        logger.debug("TVMaze episode list failed for show %s: %s", show_id, exc)
        return {}
    return {key: stamp for key, stamp in parse_tvmaze_episodes(rows).items() if key in target_keys}


async def _attach_provider_times(
    client: httpx.AsyncClient,
    trakt_ctx: tuple[str, str] | None,
    meta: dict,
    show_source: str,
    show_external_id: int,
    missing: set[tuple[int, int]],
) -> dict[tuple[int, int], tuple[str, str]]:
    found: dict[tuple[int, int], tuple[str, str]] = {}
    if trakt_ctx:
        try:
            trakt_times = await _fetch_trakt_group(
                client, trakt_ctx, meta, show_source, show_external_id, missing
            )
        except Exception as exc:
            logger.warning("Trakt air time fetch failed for %s %s: %s", show_source, show_external_id, exc)
            trakt_times = {}
        for key, stamp in trakt_times.items():
            found[key] = (stamp, "trakt")

    remaining = missing - set(found)
    if remaining:
        try:
            tvmaze_times = await _fetch_tvmaze_group(
                client, meta, show_source, show_external_id, remaining
            )
        except Exception as exc:
            logger.warning("TVMaze air time fetch failed for %s %s: %s", show_source, show_external_id, exc)
            tvmaze_times = {}
        for key, stamp in tvmaze_times.items():
            found.setdefault(key, (stamp, "tvmaze"))
    return found


async def attach_calendar_air_times(
    db: AsyncSession,
    user_id: int,
    entries: list[dict],
    show_meta: dict[tuple[str, int], dict] | None = None,
) -> None:
    """Populate `air_datetime` on calendar entries, using Trakt or TVMaze.

    Mutates entries in place. Any failure is logged and swallowed so a slow or
    missing third-party provider only means falling back to date-only air dates.
    """
    if not entries:
        return
    show_meta = show_meta or {}
    groups: dict[tuple[str, int], set[tuple[int, int]]] = {}
    fallback_meta: dict[tuple[str, int], dict] = {}
    for entry in entries:
        key = show_key_for_entry(entry)
        season = _as_int(entry.get("season_number"))
        episode = _as_int(entry.get("episode_number"))
        if key is None or season is None or episode is None:
            continue
        groups.setdefault(key, set()).add((season, episode))
        fallback_meta.setdefault(key, {"title": entry.get("show_title") or "", "year": None})
    if not groups:
        return

    existing: dict[tuple[str, int, int, int], EpisodeAirTime] = {}
    try:
        conditions = [
            and_(EpisodeAirTime.show_source == source, EpisodeAirTime.show_external_id == external_id)
            for source, external_id in groups
        ]
        result = await db.execute(select(EpisodeAirTime).where(or_(*conditions)))
        rows = result.scalars().all()
        for row in rows or []:
            source = getattr(row, "show_source", None)
            external_id = getattr(row, "show_external_id", None)
            season = getattr(row, "season_number", None)
            episode = getattr(row, "episode_number", None)
            stamp = getattr(row, "air_datetime_utc", None)
            if not isinstance(source, str) or not isinstance(external_id, int) or not isinstance(season, int) or not isinstance(episode, int):
                continue
            if not isinstance(stamp, str):
                continue
            existing[(source, external_id, season, episode)] = row
    except Exception as exc:
        logger.warning("Could not load cached episode air times: %s", exc)

    cutoff = utcnow() - AIR_TIME_CACHE_TTL
    missing_groups: dict[tuple[str, int], set[tuple[int, int]]] = {}
    for key, target in groups.items():
        missing: set[tuple[int, int]] = set()
        for season, episode in target:
            row = existing.get((key[0], key[1], season, episode))
            fetched_at = getattr(row, "fetched_at", None) if row is not None else None
            if row is None or not isinstance(fetched_at, datetime) or fetched_at < cutoff:
                missing.add((season, episode))
        if missing:
            missing_groups[key] = missing

    if missing_groups:
        trakt_ctx = await get_trakt_context(db, user_id)
        semaphore = asyncio.Semaphore(_AIR_TIME_FETCH_CONCURRENCY)
        async with httpx.AsyncClient(
            timeout=HTTP_TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": TVMAZE_USER_AGENT},
        ) as client:
            async def process(key: tuple[str, int], missing: set[tuple[int, int]]):
                meta = {**fallback_meta.get(key, {}), **show_meta.get(key, {})}
                async with semaphore:
                    found = await _attach_provider_times(
                        client, trakt_ctx, meta, key[0], key[1], missing
                    )
                return key, found

            results = await asyncio.gather(
                *(process(key, missing) for key, missing in missing_groups.items()),
                return_exceptions=True,
            )
        for outcome in results:
            if isinstance(outcome, BaseException):
                logger.warning("Air time provider task failed: %s", outcome)
                continue
            key, found = outcome
            for (season, episode), (stamp, source) in found.items():
                if (season, episode) not in groups.get(key, set()):
                    continue
                full_key = (key[0], key[1], season, episode)
                row = existing.get(full_key)
                now = utcnow()
                if row is None:
                    row = EpisodeAirTime(
                        show_source=key[0],
                        show_external_id=key[1],
                        season_number=season,
                        episode_number=episode,
                        air_datetime_utc=stamp,
                        source=source,
                        fetched_at=now,
                    )
                    db.add(row)
                    existing[full_key] = row
                else:
                    row.air_datetime_utc = stamp
                    row.source = source
                    row.fetched_at = now

    for entry in entries:
        key = show_key_for_entry(entry)
        season = _as_int(entry.get("season_number"))
        episode = _as_int(entry.get("episode_number"))
        if key is None or season is None or episode is None:
            continue
        row = existing.get((key[0], key[1], season, episode))
        if row is None:
            continue
        stamp = getattr(row, "air_datetime_utc", None)
        if isinstance(stamp, str) and stamp:
            entry["air_datetime"] = stamp
            source = getattr(row, "source", None)
            if isinstance(source, str):
                entry["air_time_source"] = source
