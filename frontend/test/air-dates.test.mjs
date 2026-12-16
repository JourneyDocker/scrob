import assert from "node:assert/strict";
import test from "node:test";

import { airDateInTimeZone, todayIsoInTimeZone } from "../src/lib/airDates.ts";

test("date-only air dates follow the viewer's local day", () => {
  // Raw provider dates 2026-12-15/16 land on Dec 14/15 for a US Central
  // viewer, matching how episode pages render the same date-only values.
  assert.equal(airDateInTimeZone("2026-12-15", "America/Chicago"), "2026-12-14");
  assert.equal(airDateInTimeZone("2026-12-16", "America/Chicago"), "2026-12-15");
  assert.equal(airDateInTimeZone("2026-12-16", "UTC"), "2026-12-16");
  assert.equal(airDateInTimeZone("2026-12-16", "Asia/Tokyo"), "2026-12-16");
});

test("non date-only and invalid values pass through unchanged", () => {
  assert.equal(airDateInTimeZone("", "America/Chicago"), "");
  assert.equal(airDateInTimeZone("2026-12-16T00:00:00Z", "America/Chicago"), "2026-12-16T00:00:00Z");
  assert.equal(airDateInTimeZone("not-a-date", "America/Chicago"), "not-a-date");
});

test("today uses the requested timezone rather than the runtime timezone", () => {
  const instant = new Date("2026-12-16T05:00:00Z");
  assert.equal(todayIsoInTimeZone("America/Chicago", instant), "2026-12-15");
  assert.equal(todayIsoInTimeZone("UTC", instant), "2026-12-16");
  assert.equal(todayIsoInTimeZone("Asia/Tokyo", instant), "2026-12-16");
});
