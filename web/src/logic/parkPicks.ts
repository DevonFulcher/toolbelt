/**
 * The quick picks of the Park dialog: times in the user's own time zone, worked
 * out from a clock the caller passes in (so tests need no fake timers).
 */

export interface ParkPick {
  key: string;
  label: string;
  at: Date;
}

const MORNING_HOUR = 9;

const atMorning = (day: Date): Date => new Date(day.getFullYear(), day.getMonth(), day.getDate(), MORNING_HOUR);

const addDays = (day: Date, days: number): Date =>
  new Date(day.getFullYear(), day.getMonth(), day.getDate() + days, day.getHours(), day.getMinutes());

/** Tomorrow 9am, next Monday 9am (the Monday after today, even on a Monday), and in one week at the current time. */
export function parkPicks(now: Date): ParkPick[] {
  const untilMonday = ((1 - now.getDay() + 7) % 7) || 7;
  return [
    { key: "tomorrow", label: "Tomorrow 9am", at: atMorning(addDays(now, 1)) },
    { key: "monday", label: "Next Monday 9am", at: atMorning(addDays(now, untilMonday)) },
    { key: "week", label: "In 1 week", at: addDays(now, 7) },
  ];
}

const two = (value: number): string => String(value).padStart(2, "0");

/** The value of an `<input type="datetime-local">`: local time to the minute, no zone. */
export function toLocalInput(at: Date): string {
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}T${two(at.getHours())}:${two(at.getMinutes())}`;
}

/** The instant a `datetime-local` value means in the user's zone (`null`: empty or not a date). */
export function fromLocalInput(value: string): Date | null {
  if (!value) return null;
  const at = new Date(value);
  return Number.isNaN(at.getTime()) ? null : at;
}

export interface ParkText {
  /** "Parked until Mon, Dec 21, 9:00 AM", "Parked until #123 merges", "Parked until feature-x is merged". */
  until: string;
  note: string;
}

/** What a park waits for, in words. */
export function parkText(park: {
  until: "time" | "pr_merged" | "task_done";
  at: string | null;
  target: string | null;
  target_pr_number: number | null;
  note: string;
}): ParkText {
  let until: string;
  if (park.until === "time" && park.at) {
    until = `Parked until ${new Date(park.at).toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}`;
  } else if (park.until === "pr_merged") {
    until = `Parked until ${park.target}${park.target_pr_number !== null ? ` (#${park.target_pr_number})` : ""} merges`;
  } else {
    until = `Parked until ${park.target} is merged`;
  }
  return { until, note: park.note };
}
