import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("SECRET_KEY", "test-secret-key-that-is-at-least-32-bytes-long")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from core import air_times
from core.air_times import (
    attach_calendar_air_times,
    normalize_air_datetime,
    parse_trakt_episodes,
    parse_tvmaze_episodes,
    select_tvmaze_show_id,
    show_key_for_show,
)
from core.timeutil import utcnow


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return SimpleNamespace(all=lambda: list(self._rows))


class _FakeDb:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.added = []

    async def execute(self, _stmt):
        return _FakeResult(self.rows)

    def add(self, obj):
        self.added.append(obj)


class AirTimeParsingTests(unittest.TestCase):
    def test_normalize_air_datetime_converts_offsets_to_utc(self):
        self.assertEqual(normalize_air_datetime("2026-12-16T00:30:00+09:00"), "2026-12-15T15:30:00Z")
        self.assertEqual(normalize_air_datetime("2026-12-15T15:30:00.000Z"), "2026-12-15T15:30:00Z")

    def test_normalize_air_datetime_rejects_date_only_values(self):
        self.assertIsNone(normalize_air_datetime("2026-12-16"))
        self.assertIsNone(normalize_air_datetime(""))
        self.assertIsNone(normalize_air_datetime(None))
        self.assertIsNone(normalize_air_datetime("not a timestamp"))

    def test_parse_provider_rows_keeps_only_timed_episodes(self):
        trakt = parse_trakt_episodes([
            {"season": 1, "number": 11, "first_aired": "2026-12-15T15:30:00.000Z"},
            {"season": 1, "number": 12, "first_aired": None},
        ])
        self.assertEqual(trakt, {(1, 11): "2026-12-15T15:30:00Z"})

        tvmaze = parse_tvmaze_episodes([
            {"season": 1, "number": 11, "airstamp": "2026-12-15T15:30:00+00:00"},
            {"season": 1, "number": 12, "airstamp": None},
        ])
        self.assertEqual(tvmaze, {(1, 11): "2026-12-15T15:30:00Z"})

    def test_tvmaze_show_matching_is_exact_on_title_and_year(self):
        results = [
            {"show": {"id": 1, "name": "Other Show", "premiered": "2026-01-01"}},
            {"show": {"id": 2, "name": "Nia Liston: The Merciless Maiden", "premiered": "2025-01-01"}},
        ]
        self.assertEqual(
            select_tvmaze_show_id(results, "Nia Liston - The Merciless Maiden", "2026"),
            2,
        )
        self.assertIsNone(select_tvmaze_show_id(results, "Nia Liston", "2026"))
        self.assertIsNone(select_tvmaze_show_id(results, "Nia Liston: The Merciless Maiden", "2020"))

    def test_show_key_prefers_canonical_provider(self):
        tmdb_show = SimpleNamespace(tmdb_id=100, tvdb_id=200, canonical_source="tmdb")
        tvdb_show = SimpleNamespace(tmdb_id=100, tvdb_id=200, canonical_source="tvdb")
        tvdb_only = SimpleNamespace(tmdb_id=None, tvdb_id=200, canonical_source="tvdb")
        self.assertEqual(show_key_for_show(tmdb_show), ("tmdb", 100))
        self.assertEqual(show_key_for_show(tvdb_show), ("tvdb", 200))
        self.assertEqual(show_key_for_show(tvdb_only), ("tvdb", 200))


class AttachAirTimesTests(unittest.TestCase):
    def _entries(self):
        return [{
            "show_tmdb_id": 100,
            "show_tvdb_id": 200,
            "show_title": "Show",
            "season_number": 1,
            "episode_number": 11,
            "air_date": "2026-12-16",
        }]

    def test_attaches_and_persists_times_from_preferred_provider(self):
        db = _FakeDb()
        entries = self._entries()
        provider = AsyncMock(return_value={(1, 11): ("2026-12-15T15:30:00Z", "trakt")})
        with patch.object(air_times, "get_trakt_context", AsyncMock(return_value=("client", "token"))), \
             patch.object(air_times, "_attach_provider_times", provider):
            asyncio.run(attach_calendar_air_times(db, 1, entries, {("tmdb", 100): {"title": "Show"}}))

        self.assertEqual(entries[0]["air_datetime"], "2026-12-15T15:30:00Z")
        self.assertEqual(entries[0]["air_time_source"], "trakt")
        self.assertEqual(len(db.added), 1)
        row = db.added[0]
        self.assertEqual((row.show_source, row.show_external_id, row.season_number, row.episode_number), ("tmdb", 100, 1, 11))
        self.assertEqual(row.source, "trakt")

    def test_fresh_cached_row_skips_providers(self):
        db = _FakeDb([SimpleNamespace(
            show_source="tmdb", show_external_id=100, season_number=1, episode_number=11,
            air_datetime_utc="2026-12-15T15:30:00Z", source="trakt", fetched_at=utcnow(),
        )])
        entries = self._entries()
        provider = AsyncMock()
        with patch.object(air_times, "_attach_provider_times", provider):
            asyncio.run(attach_calendar_air_times(db, 1, entries, {}))

        provider.assert_not_awaited()
        self.assertEqual(entries[0]["air_datetime"], "2026-12-15T15:30:00Z")
        self.assertEqual(db.added, [])

    def test_trakt_partial_result_falls_back_to_tvmaze_for_remaining_episodes(self):
        trakt_fetch = AsyncMock(return_value={(1, 11): "2026-12-15T15:30:00Z"})
        tvmaze_fetch = AsyncMock(return_value={(1, 12): "2026-12-16T15:30:00Z"})
        with patch.object(air_times, "_fetch_trakt_group", trakt_fetch), \
             patch.object(air_times, "_fetch_tvmaze_group", tvmaze_fetch):
            found = asyncio.run(air_times._attach_provider_times(
                object(), ("client", "token"), {"title": "Show"}, "tmdb", 100, {(1, 11), (1, 12)}
            ))
        self.assertEqual(found, {
            (1, 11): ("2026-12-15T15:30:00Z", "trakt"),
            (1, 12): ("2026-12-16T15:30:00Z", "tvmaze"),
        })
        tvmaze_fetch.assert_awaited_once()
        self.assertEqual(tvmaze_fetch.await_args.args[4], {(1, 12)})


if __name__ == "__main__":
    unittest.main()
