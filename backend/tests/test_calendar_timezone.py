import asyncio
import os
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("SECRET_KEY", "test-secret-key-that-is-at-least-32-bytes-long")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers import calendar as calendar_router
from routers import media as media_router
from routers.calendar import _air_date_in_timezone, _requested_timezone, _trim_window


class _NoCacheDb:
    async def execute(self, *args, **kwargs):
        result = MagicMock()
        result.scalars.return_value.first.return_value = None
        result.scalars.return_value.all.return_value = []
        return result


class AirDateTimezoneTests(unittest.TestCase):
    def test_date_only_air_dates_follow_the_viewers_local_day(self):
        self.assertEqual(_air_date_in_timezone("2026-12-16", "America/Chicago"), "2026-12-15")
        self.assertEqual(_air_date_in_timezone("2026-12-15", "America/Chicago"), "2026-12-14")
        self.assertEqual(_air_date_in_timezone("2026-12-16", "UTC"), "2026-12-16")
        self.assertEqual(_air_date_in_timezone("2026-12-16", "Asia/Tokyo"), "2026-12-16")
        self.assertIsNone(_air_date_in_timezone(None, "UTC"))
        self.assertEqual(_air_date_in_timezone("not-a-date", "UTC"), "not-a-date")

    def test_requested_timezone_rejects_unknown_or_path_like_names(self):
        self.assertEqual(_requested_timezone("America/Chicago"), "America/Chicago")
        self.assertIsNone(_requested_timezone(""))
        self.assertIsNone(_requested_timezone("Not/AZone"))
        self.assertIsNone(_requested_timezone("../../etc/passwd"))

    def test_trim_window_uses_the_viewer_day_for_date_only_air_dates(self):
        payload = {
            "calendar": {
                "today": "2026-12-16",
                "entries": [
                    {"air_date": "2026-12-14"},
                    {"air_date": "2026-12-15"},
                    {"air_date": "2026-12-16"},
                    {"air_date": "2026-12-17"},
                ],
            }
        }
        with patch.object(calendar_router, "_today_in_timezone", return_value=date(2026, 12, 15)):
            got = _trim_window(payload, 1, "America/Chicago")
        self.assertEqual(got["calendar"]["today"], "2026-12-15")
        # Raw 2026-12-16 is local 2026-12-15 (today), so it belongs in the
        # window; raw 2026-12-17 is local tomorrow and is trimmed out.
        self.assertEqual(
            [e["air_date"] for e in got["calendar"]["entries"]],
            ["2026-12-14", "2026-12-15", "2026-12-16"],
        )
        self.assertEqual(payload["calendar"]["today"], "2026-12-16")


class AiringTodayTimezoneTests(unittest.TestCase):
    def _entries(self):
        return [
            {"air_date": "2026-12-15", "episode_name": "Nia", "show_title": "Nia",
             "show_tmdb_id": 1, "season_number": 1, "episode_number": 11, "poster_path": None},
            {"air_date": "2026-12-16", "episode_name": "Mage", "show_title": "Mage",
             "show_tmdb_id": 2, "season_number": 1, "episode_number": 11, "poster_path": None},
            {"air_date": "2026-12-16", "episode_name": "Witch", "show_title": "Witch",
             "show_tmdb_id": 3, "season_number": 1, "episode_number": 11, "poster_path": None},
        ]

    def _call(self, timezone: str):
        async def fake_load(db, user_id, force):
            return {"calendar": {"entries": self._entries()}}

        with patch.object(calendar_router, "_load_or_compute", AsyncMock(side_effect=fake_load)), \
             patch.object(calendar_router, "_today_in_timezone", return_value=date(2026, 12, 15)), \
             patch.object(media_router, "enrich_with_state", AsyncMock()):
            return asyncio.run(media_router.airing_today_collected(
                timezone=timezone,
                db=_NoCacheDb(),
                current_user=SimpleNamespace(id=1),
            ))

    def test_viewer_timezone_selects_the_same_local_day_as_the_calendar(self):
        result = self._call("America/Chicago")
        self.assertEqual([r["title"] for r in result["results"]], ["Mage", "Witch"])

    def test_default_utc_keeps_the_provider_day(self):
        result = self._call("UTC")
        self.assertEqual([r["title"] for r in result["results"]], ["Nia"])


if __name__ == "__main__":
    unittest.main()
