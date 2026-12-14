import { describe, expect, test } from "vitest";
import { fromLocalInput, parkPicks, parkText, toLocalInput } from "./parkPicks";

describe("the Park dialog's quick picks", () => {
  test("tomorrow and next Monday are at 9am, a week is at the same time", () => {
    // Wednesday 2026-12-16 15:30 local time.
    const now = new Date(2026, 11, 16, 15, 30);
    const [tomorrow, monday, week] = parkPicks(now);
    expect(toLocalInput(tomorrow.at)).toBe("2026-12-17T09:00");
    expect(toLocalInput(monday.at)).toBe("2026-12-21T09:00");
    expect(toLocalInput(week.at)).toBe("2026-12-23T15:30");
  });

  test("next Monday is a week away when today is a Monday", () => {
    const [, monday] = parkPicks(new Date(2026, 11, 14, 8, 0));
    expect(toLocalInput(monday.at)).toBe("2026-12-21T09:00");
  });

  test("a Sunday's next Monday is tomorrow", () => {
    const [, monday] = parkPicks(new Date(2026, 11, 20, 20, 0));
    expect(toLocalInput(monday.at)).toBe("2026-12-21T09:00");
  });

  test("the datetime-local value round-trips", () => {
    const at = fromLocalInput("2026-12-17T09:05");
    expect(at && toLocalInput(at)).toBe("2026-12-17T09:05");
    expect(fromLocalInput("")).toBeNull();
    expect(fromLocalInput("nonsense")).toBeNull();
  });
});

describe("what a park waits for, in words", () => {
  const base = { at: null, target: null, target_pr_number: null, note: "API change" };
  test("a PR, a task and a time", () => {
    expect(parkText({ ...base, until: "pr_merged", target: "devon/api", target_pr_number: 12 }).until).toBe(
      "Parked until devon/api (#12) merges",
    );
    expect(parkText({ ...base, until: "task_done", target: "devon/api" }).until).toBe("Parked until devon/api is merged");
    const timed = parkText({ ...base, until: "time", at: "2026-12-21T09:00:00Z" });
    expect(timed.until.startsWith("Parked until ")).toBe(true);
    expect(timed.note).toBe("API change");
  });
});
