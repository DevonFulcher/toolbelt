import { memo, useMemo, type CSSProperties } from "react";
import type { Catalog, LaneState, LoadedStatus, TimelineLane } from "../api/generated";
import { laneRows } from "../logic/lanes";
import { endTip, legendModel, nowStates, trackLayout, trackStart, type Track } from "../logic/timeline";
import { useApp } from "../store/StoreContext";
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
  /** The branch's card id (its UI state is kept in the store). */
  id: string;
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
 * lists each lane's current state, the legend toggle "?") and one row per lane
 * with history, each under the lane's label.
 */
export const Timeline = memo(function Timeline({ id, status, startedAt, catalog, lanes, laneStates, now }: TimelineProps) {
  const ui = useApp((s) => s.cardUi[id]);
  const patchCardUi = useApp((s) => s.patchCardUi);
  const legend = Boolean(ui?.legend);
  const track = useMemo(() => trackOf(status, startedAt, lanes), [status, startedAt, lanes]);

  const legendButton = (
    <button
      type="button"
      className="tl-legend-toggle"
      title="What do the glyphs, colours and spans mean?"
      aria-pressed={legend}
      onClick={() => patchCardUi(id, { legend: !legend })}
    >
      ?
    </button>
  );
  if (trackStart(track) === null) {
    // No start recorded and no PR yet, or no history for it: nothing to put on
    // a time axis.
    return (
      <div className="tl">
        <div className="tl-body">
          <div className="tl-left">
            <div className="tl-ends">
              {track.state === "none" ? "no PR yet: no history to draw" : "PR history unavailable"}
              <span className="tl-buttons">{legendButton}</span>
            </div>
          </div>
        </div>
        {legend && <Legend catalog={catalog} />}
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
            <span className="tl-buttons">{legendButton}</span>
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
                {row.events.map((event, index) => (
                  <TipSource
                    key={`${event.kind}-${event.x}-${index}`}
                    tip={event.tip}
                    label={event.title}
                    className={`tl-mark tl-lane-mark tl-k-${event.kind} tone-${event.tone}`}
                    style={{ left: `${event.x * 100}%` } as CSSProperties}
                  >
                    {event.glyph}
                  </TipSource>
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>
      {legend && <Legend catalog={catalog} />}
    </div>
  );
});

/** Everything the rows and the end-cap tooltip can show, generated from the catalog. */
export function Legend({ catalog }: { catalog: Catalog }) {
  const model = useMemo(() => legendModel(catalog), [catalog]);
  return (
    <div className="tl-legend">
      {model.lanes.map((lane) => (
        <section className="tl-legend-part" key={lane.lane}>
          <h4>{lane.label}</h4>
          {lane.events.map((info) => (
            <div className="tl-legend-row" key={info.kind}>
              <span className={`tl-sample tone-${info.tone}`}>{info.glyph}</span>
              <b>{info.label}</b>
              <span>{info.legend}</span>
            </div>
          ))}
          {lane.phases.map((info) => (
            <div className="tl-legend-row" key={info.kind}>
              <span className={`tl-sample tl-swatch tone-${info.tone}`} />
              <b>{info.label}</b>
              <span>{info.legend}</span>
            </div>
          ))}
        </section>
      ))}
      <section className="tl-legend-part">
        <h4>Days (decoration)</h4>
        <div className="tl-legend-row">
          <span className="tl-sample tl-swatch-day" />
          <b>Weekday line</b>
          <span>A line at each local midnight, labelled with the weekday that starts there (every day, or only Mondays when crowded).</span>
        </div>
        <div className="tl-legend-row">
          <span className="tl-sample tl-swatch-weekend" />
          <b>Weekend</b>
          <span>Saturday 00:00 to Monday 00:00, local time. Not a state; it only helps read durations.</span>
        </div>
      </section>
      <section className="tl-legend-part">
        <h4>Not shown</h4>
        {model.notRepresented.map((item) => (
          <div className="tl-legend-row" key={item.label}>
            <span className="tl-sample">–</span>
            <b>{item.label}</b>
            <span>{item.why}</span>
          </div>
        ))}
      </section>
    </div>
  );
}
