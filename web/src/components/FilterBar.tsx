import type { ReactNode } from "react";
import type { FilterKey } from "../api/generated";
import {
  BLOCKERS_FILTERS,
  COLUMNS,
  DEFAULT_STATE,
  PRESETS,
  SPEND_DAYS,
  WINDOWS,
  type Column,
  type View,
  type ViewState,
} from "../logic/viewState";
import type { Counts } from "../store/selectors";
import { useApp, useAppStore } from "../store/StoreContext";
import { WORK_PRIORITIES, WORK_STATUSES } from "../logic/workLayout";
import { StableSelect } from "./StableSelect";

// The order of the tabs. It is not the default view: that is `DEFAULT_STATE.view`.
const ORDER: View[] = ["proposals", "tasks", "stacked", "review", "agents", "self", "aggregate", "spend"];

const VIEW_LABELS: Record<View, { label: string; title: string }> = {
  stacked: {
    label: "Branches",
    title: "Cards by repo and stack, with the stack drawn; what the filters leave out stays as a slim stub",
  },
  aggregate: {
    label: "Aggregate",
    title: "How work is flowing: throughput, lead time and where tasks wait, over time",
  },
  spend: {
    label: "Spend",
    title: "Tokens and cost of Claude Code on this machine, by window, model and task",
  },
  agents: {
    label: "Agents",
    title: "Autonomous agents: what they are on, what they may take next, and why they are not on the rest",
  },
  proposals: {
    label: "Proposals",
    title: "Work agents propose from your connected systems, for you to approve or reject",
  },
  tasks: {
    label: "Tasks",
    title: "Work items (tt work): priority, what blocks them and who holds them. Create, edit, close and delete them here",
  },
  self: {
    label: "Self",
    title: "A daily report from an agent on how you worked with agents over the last 24 hours: themes, frustrations, unproductivity and a recommendation",
  },
  review: {
    label: "Review",
    title: "The changes between two revisions of a repo, as a structural diff with hover and go to definition",
  },
};

const BLOCKER_OPTIONS = [
  { value: "", label: "Any" },
  ...BLOCKERS_FILTERS.map((blocker) => ({
    value: blocker,
    label: PRESETS.find((preset) => preset.blockers === blocker)?.label ?? blocker,
  })),
  { value: "none", label: "Done" },
];

const COLUMN_LABELS: Record<Column, string> = {
  repo: "Repo",
  branch: "Branch",
  next: "Next",
  pr: "PR",
  ci: "CI",
  review: "Review",
  comments: "Comments",
  merge: "Merge",
  task: "Task",
};

/** A text field that applies its value on Enter or blur: changing a revision loads a whole diff. */
function RevisionInput({
  label,
  value,
  placeholder,
  onCommit,
}: {
  label: string;
  value: string;
  placeholder: string;
  onCommit: (value: string) => void;
}) {
  return (
    <label>
      {label}
      <input
        key={value}
        type="text"
        defaultValue={value}
        placeholder={placeholder}
        onBlur={(event) => event.target.value !== value && onCommit(event.target.value.trim())}
        onKeyDown={(event) => event.key === "Enter" && event.currentTarget.blur()}
      />
    </label>
  );
}

/**
 * The top controls, in two rows that keep their place across views: the view
 * selector alone first (so it never moves), then the options of the current
 * view: the shared Repo filter, then the view's own (the stack filters, sort,
 * done/clear for the Branches view; the window for the
 * aggregate, plus whatever it passes as `aggregate`, its refresh and fetch
 * time).
 */
export function FilterBar({ counts, aggregate }: { counts: Counts; aggregate?: ReactNode }) {
  const store = useAppStore();
  const newTaskOpen = useApp((s) => s.workFormOpen);
  const view = useApp((s) => s.view);
  const repos = useApp((s) => s.repos);
  const filters = useApp((s) => s.filters);
  const set = (patch: Partial<ViewState>): void => store.getState().setView({ ...view, ...patch });
  const isAggregate = view.view === "aggregate";
  const isSpend = view.view === "spend";
  const isAgents = view.view === "agents";
  const isProposals = view.view === "proposals";
  const isReview = view.view === "review";
  const isTasks = view.view === "tasks";
  const isSelf = view.view === "self";
  const pendingProposals = useApp((s) => s.proposalsView?.proposals.filter((p) => p.status === "pending").length ?? 0);

  return (
    <form id="controls" onSubmit={(event) => event.preventDefault()}>
      <div className="controls-row controls-views">
        <span className="seg" role="group" aria-label="View">
          {ORDER.map((name) => (
            <button
              key={name}
              type="button"
              data-view={name}
              aria-pressed={view.view === name}
              title={VIEW_LABELS[name].title}
              onClick={() => set({ view: name, run: "" })}
            >
              {VIEW_LABELS[name].label}
              {name === "proposals" && pendingProposals > 0 ? ` (${pendingProposals})` : ""}
            </button>
          ))}
        </span>
      </div>
      <div className="controls-row controls-options">
        {!isSpend && !isAgents && !isProposals && !isTasks && !isSelf && (
          <label>
            Repo
            <StableSelect
              name="repo"
              value={view.repo}
              options={[{ value: "", label: "All" }, ...repos.map((repo) => ({ value: String(repo.id), label: repo.name }))]}
              onChange={(repo) => set({ repo })}
            />
          </label>
        )}
        {isAgents || isProposals || isSelf ? null : isTasks ? (
          <>
            <label>
              Filter
              <input
                type="search"
                name="q"
                placeholder="id, title, description…"
                autoComplete="off"
                value={view.q}
                onChange={(event) => set({ q: event.target.value })}
              />
            </label>
            {(
              [
                ["status", "Status", WORK_STATUSES.map((value) => ({ value, label: value[0].toUpperCase() + value.slice(1) }))],
                ["priority", "Priority", [{ value: "", label: "Any" }, ...WORK_PRIORITIES.map((p) => ({ value: String(p), label: `P${p}` }))]],
                [
                  "state",
                  "State",
                  [
                    { value: "", label: "Any" },
                    { value: "ready", label: "Ready" },
                    { value: "blocked", label: "Blocked" },
                    { value: "in_progress", label: "In progress" },
                  ],
                ],
              ] as const
            ).map(([key, label, options]) => (
              <label key={key}>
                {label}
                <StableSelect
                  name={key}
                  value={view.work[key]}
                  options={[...options]}
                  onChange={(value) => set({ work: { ...view.work, [key]: value } })}
                />
              </label>
            ))}
            <button
              type="button"
              id="clear"
              onClick={() => store.getState().setView({ ...DEFAULT_STATE, view: view.view })}
            >
              Clear
            </button>
            <button
              type="button"
              id="new-task"
              aria-expanded={newTaskOpen}
              onClick={() => store.getState().setWorkFormOpen(!newTaskOpen)}
            >
              New task
            </button>
          </>
        ) : isReview ? (
          <>
            <RevisionInput label="Base" value={view.base} placeholder="main" onCommit={(base) => set({ base, file: "" })} />
            <RevisionInput label="Head" value={view.head} placeholder="branch" onCommit={(head) => set({ head, file: "" })} />
          </>
        ) : isSpend ? (
          <span className="seg" role="group" aria-label="Breakdown window">
            {SPEND_DAYS.map((days) => (
              <button
                key={days}
                type="button"
                data-days={days}
                aria-pressed={view.days === days}
                title={`By model and by task over the last ${days === 1 ? "day" : `${days} days`}`}
                onClick={() => set({ days })}
              >
                {days === 1 ? "1 day" : `${days} days`}
              </button>
            ))}
          </span>
        ) : isAggregate ? (
          <>
            <span className="seg" role="group" aria-label="Window">
              {WINDOWS.map((weeks) => (
                <button
                  key={weeks}
                  type="button"
                  data-weeks={weeks}
                  aria-pressed={view.weeks === weeks}
                  title={`The last ${weeks} weeks`}
                  onClick={() => set({ weeks })}
                >
                  {`${weeks} weeks`}
                </button>
              ))}
            </span>
            {aggregate}
          </>
        ) : (
          <>
            <label>
              Filter
              <input
                type="search"
                name="q"
                placeholder="branch, PR #, task…"
                autoComplete="off"
                value={view.q}
                onChange={(event) => set({ q: event.target.value })}
              />
            </label>
            {filters.map((filter) => (
              <label key={filter.key}>
                {filter.label}
                <StableSelect
                  name={filter.key}
                  value={view[filter.key as FilterKey]}
                  options={[{ value: "", label: "Any" }, ...filter.options.map(({ value, label }) => ({ value, label }))]}
                  onChange={(value) => set({ [filter.key]: value })}
                />
              </label>
            ))}
            {view.view === "stacked" && (
              <label>
                Blockers
                <StableSelect
                  name="blockers"
                  value={view.blockers}
                  options={BLOCKER_OPTIONS}
                  onChange={(blockers) => set({ blockers: blockers as ViewState["blockers"] })}
                />
              </label>
            )}
            <label>
              Sort
              <StableSelect
                name="sort"
                value={view.sort}
                options={[{ value: "", label: "Stack order" }, ...COLUMNS.map((column) => ({ value: column, label: COLUMN_LABELS[column] }))]}
                onChange={(sort) => set({ sort: sort as Column | "", dir: "asc" })}
              />
            </label>
            <button
              type="button"
              id="done"
              aria-pressed={view.done === "1"}
              title="Show merged and closed branches"
              onClick={() => set({ done: view.done ? "" : "1" })}
            >
              Include done
            </button>
            <button
              type="button"
              id="clear"
              onClick={() =>
                store.getState().setView({
                  ...DEFAULT_STATE,
                  view: view.view,
                  root: view.root,
                })
              }
            >
              Clear
            </button>
            <span id="count" aria-live="polite">
              {`${counts.visible} of ${counts.inRepo} branches`}
              {counts.doneHidden > 0 ? ` (${counts.doneHidden} done hidden)` : ""}
            </span>
          </>
        )}
      </div>
      {view.view === "stacked" && (
        <div className="controls-row controls-presets">
          <span className="seg" role="group" aria-label="Saved filters">
            <button type="button" data-preset="all" aria-pressed={view.blockers === ""} title="Every branch" onClick={() => set({ blockers: "" })}>
              All
            </button>
            {PRESETS.map((preset) => (
              <button
                key={preset.key}
                type="button"
                data-preset={preset.key}
                aria-pressed={view.blockers === preset.blockers}
                title={preset.title}
                onClick={() => set({ blockers: preset.blockers })}
              >
                {preset.label}
              </button>
            ))}
          </span>
        </div>
      )}
    </form>
  );
}
