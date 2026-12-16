import assert from "node:assert/strict";
import test from "node:test";

import { airEntryDay, todayIsoInTimeZone } from "../src/lib/airDates.ts";

test("today uses the requested timezone rather than the runtime timezone", () => {
  const instant = new Date("2026-12-16T05:00:00Z");
  assert.equal(todayIsoInTimeZone("America/Chicago", instant), "2026-12-15");
  assert.equal(todayIsoInTimeZone("UTC", instant), "2026-12-16");
  assert.equal(todayIsoInTimeZone("Asia/Tokyo", instant), "2026-12-16");
});

test("calendar entries use their UTC timestamp converted to the viewer's day", () => {
  // Japan broadcast Dec 16 00:30 JST is Dec 15 15:30 UTC = Dec 15 09:30 CST.
  assert.equal(
    airEntryDay("2026-12-16", "2026-12-15T15:30:00Z", "America/Chicago"),
    "2026-12-15",
  );
  assert.equal(
    airEntryDay("2026-12-16", "2026-12-15T15:30:00Z", "Asia/Tokyo"),
    "2026-12-16",
  );
});

test("date-only entries without a timestamp stay on the raw date", () => {
  assert.equal(airEntryDay("2026-12-16", null, "America/Chicago"), "2026-12-16");
  assert.equal(airEntryDay("2026-12-16", undefined, "Asia/Tokyo"), "2026-12-16");
});
