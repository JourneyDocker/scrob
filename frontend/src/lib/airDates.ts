// Date-only values (TMDB/TheTVDB air dates) name a calendar date, not an
// instant, and must stay on the date they name. A real UTC `air_datetime`
// timestamp (Trakt/TVMaze) is converted to the viewer's local calendar day;
// when absent, the raw air date is used unshifted.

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

/** The viewer-local calendar day (YYYY-MM-DD) for an instant, defaulting to now. */
export function todayIsoInTimeZone(timeZone?: string, now: Date = new Date()): string {
  return dateKeyParts(now, timeZone);
}

/** The viewer-local calendar day for a calendar entry: converted from its UTC
 *  timestamp when present, otherwise its date-only air_date unchanged. */
export function airEntryDay(airDate: string, airDatetime: string | null | undefined, timeZone?: string): string {
  if (airDatetime) {
    const instant = new Date(airDatetime);
    if (!Number.isNaN(instant.getTime())) return dateKeyParts(instant, timeZone);
  }
  return airDate;
}
