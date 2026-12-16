// Provider air dates (TMDB/TheTVDB) are date-only strings (YYYY-MM-DD). Episode
// pages render them as UTC-midnight instants in the viewer's timezone (the
// same as `new Date("YYYY-MM-DD")`), so a viewer west of UTC can see one local
// day earlier. The calendar and Airing Today bucket entries with that same
// conversion so every surface agrees on which day an episode airs.

const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;

function dateKeyParts(date: Date, timeZone?: string): string {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(date);
  const get = (type: Intl.DateTimeFormatPartTypes) => parts.find((part) => part.type === type)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")}`;
}

/** The viewer-local calendar day (YYYY-MM-DD) for a date-only air date. */
export function airDateInTimeZone(airDate: string, timeZone?: string): string {
  if (!DATE_ONLY.test(airDate)) return airDate;
  const instant = new Date(`${airDate}T00:00:00Z`);
  if (Number.isNaN(instant.getTime())) return airDate;
  return dateKeyParts(instant, timeZone);
}

/** The viewer-local calendar day (YYYY-MM-DD) for an instant, defaulting to now. */
export function todayIsoInTimeZone(timeZone?: string, now: Date = new Date()): string {
  return dateKeyParts(now, timeZone);
}
