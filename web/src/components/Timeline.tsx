import { memo, useMemo } from "react";
import type { Catalog, LaneState, LoadedStatus, TimelineLane } from "../api/generated";
import { laneRows } from "../logic/lanes";
import { endTip, nowStates, trackLayout, trackStart, type Track } from "../logic/timeline";
import { DayGrid } from "./DayGrid";
import { TipSource } from "./Tooltip";

/**
 * What the axis of a loaded status is drawn from. `startedAt` is when the task
 * started (the branch's own, `null` when it predates tracking it).
 */
export function trackOf(status: LoadedStatus, startedAt: string | null, lanes: readonly TimelineLane[]): Track {
  const { detail } = status;
  return {
    // A PR whose history is unavailable has nothing to put the start next to.
    started: detail || status.pr === "none" ? startedAt : null,
    created: detail ? detail.created : null,
    ended: detail ? detail.ended : null,
    state: status.pr,
    lanes,
  };
}

interface TimelineProps {
  status: LoadedStatus;
  /** When the branch's task started (null: not recorded). */
  startedAt: string | null;
  catalog: Catalog;
  /** The history of each lane (PR, review, CI, agent runs, claims, Slack, ...). */
  lanes: readonly TimelineLane[];
  /** Every lane's current state: what the end cap's tooltip lists. */
  laneStates: readonly LaneState[];
  /** Current time (ms); a new minute re-draws. */
  now: number;
}

/**
 * One card's timeline: an axis (ticks, weekday lines, an end cap whose tooltip
 * lists each lane's current state) and one row per lane with history, each
 * under the lane's label, drawn as the lane's coloured spans.
 */
export const Timeline = memo(function Timeline({ status, startedAt, catalog, lanes, laneStates, now }: TimelineProps) {
  const track = useMemo(() => trackOf(status, startedAt, lanes), [status, startedAt, lanes]);

  if (trackStart(track) === null) {
    // No start recorded and no PR yet, or no history for it: nothing to put on
    // a time axis.
    return (
      <div className="tl">
        <div className="tl-body">
          <div className="tl-left">
            <div className="tl-ends">
              {track.state === "none" ? "no PR yet: no history to draw" : "PR history unavailable"}
            </div>
          </div>
        </div>
      </div>
    );
  }

  const layout = trackLayout(track, now);
  // The end cap (the "now" line, or the end of a merged/closed PR) says what
  // each lane's state is at that moment.
  const states = nowStates(laneStates, catalog);
  const capTip = endTip(layout, states);
  const rows = laneRows(lanes, catalog, layout.start, layout.end, now);

  return (
    <div className="tl">
      <div className="tl-body">
        <div className="tl-left">
          <div className="tl-ends">
            <span className="tl-start">{layout.startLabel}</span>
            <span className="tl-end">{layout.endLabel}</span>
          </div>
          <div className="tl-lane tl-axis-row">
            <span className="tl-lane-label" />
            <div className="tl-track">
              <DayGrid start={layout.start} end={layout.end} />
              <div className="tl-axis" />
              {layout.ticks.map((tick) => (
                <span key={tick.x} className="tl-tick" style={{ left: `${tick.x * 100}%` }}>
                  {tick.label}
                </span>
              ))}
              <TipSource
                tip={capTip}
                label={`${capTip.title}: ${states.join(", ")}`}
                className={layout.now !== null ? "tl-now" : "tl-end-cap"}
              />
            </div>
          </div>
          {rows.map((row) => (
            <div key={row.lane} className={`tl-lane tl-lane-${row.lane}`}>
              <span
                className="tl-lane-label"
                title={row.clipped ? `${row.label}: older history is not shown` : row.label}
              >
                {row.label}
                {row.clipped && " …"}
              </span>
              <div className="tl-lane-track">
                {row.phases.map((phase, index) => (
                  <TipSource
                    key={`${phase.kind}-${phase.tip.type === "phase" ? phase.tip.t0 : index}-${index}`}
                    tip={phase.tip}
                    label={phase.tip.type === "phase" ? phase.tip.label : phase.title}
                    className={`tl-lane-phase tl-lane-phase-${phase.kind} tone-${phase.tone}`}
                    style={{
                      left: `${phase.x0 * 100}%`,
                      width: `${Math.max((phase.x1 - phase.x0) * 100, 0.4)}%`,
                    }}
                  />
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
});
