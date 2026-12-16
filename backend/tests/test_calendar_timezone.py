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
from routers.calendar import _entry_calendar_day, _requested_timezone, _trim_window


class _NoCacheDb:
    async def execute(self, *args, **kwargs):
        result = MagicMock()
        result.scalars.return_value.first.return_value = None
        result.scalars.return_value.all.return_value = []
        return result


class CalendarTimezoneTests(unittest.TestCase):
    def test_requested_timezone_rejects_unknown_or_path_like_names(self):
        self.assertEqual(_requested_timezone("America/Chicago"), "America/Chicago")
        self.assertIsNone(_requested_timezone(""))
        self.assertIsNone(_requested_timezone("Not/AZone"))
        self.assertIsNone(_requested_timezone("../../etc/passwd"))

    def test_entry_day_uses_real_timestamp_but_keeps_date_only_values(self):
        timed = {"air_date": "2026-12-16", "air_datetime": "2026-12-15T15:30:00Z"}
        date_only = {"air_date": "2026-12-16"}
        self.assertEqual(_entry_calendar_day(timed, "America/Chicago"), "2026-12-15")
        self.assertEqual(_entry_calendar_day(timed, "Asia/Tokyo"), "2026-12-16")
        self.assertEqual(_entry_calendar_day(date_only, "America/Chicago"), "2026-12-16")

    def test_trim_window_uses_the_viewer_today_without_shifting_air_dates(self):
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
        # Air dates stay on the date they name; only the viewer's "today" moves.
        self.assertEqual(
            [e["air_date"] for e in got["calendar"]["entries"]],
            ["2026-12-14", "2026-12-15"],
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

        def fake_today(tz_name=None):
            return date(2026, 12, 15) if tz_name == "America/Chicago" else date(2026, 12, 16)

        with patch.object(calendar_router, "_load_or_compute", AsyncMock(side_effect=fake_load)), \
             patch.object(calendar_router, "_today_in_timezone", side_effect=fake_today), \
             patch.object(media_router, "enrich_with_state", AsyncMock()):
            return asyncio.run(media_router.airing_today_collected(
                timezone=timezone,
                db=_NoCacheDb(),
                current_user=SimpleNamespace(id=1),
            ))

    def test_viewer_timezone_chooses_today_but_keeps_air_dates_unshifted(self):
        chicago = self._call("America/Chicago")
        self.assertEqual([r["title"] for r in chicago["results"]], ["Nia"])
        utc = self._call("UTC")
        self.assertEqual([r["title"] for r in utc["results"]], ["Mage", "Witch"])


if __name__ == "__main__":
    unittest.main()
