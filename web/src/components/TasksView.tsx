// The Tasks view: the work items of `tt work`, as cards indented by parent
// with the same rails as the Branches view. Read-only: items are created and
// changed with `tt work`. The server pushes the whole list on every change;
// the page asks for it once when it has not been pushed yet.
import { Fragment, useEffect, useMemo, useState, type CSSProperties } from "react";
import { fetchWork } from "../api/client";
import type { Tone, WorkItem } from "../api/generated";
import { formatAge } from "../logic/format";
import { railGuides } from "../logic/layout";
import { workCounts, workLayout, workStateOf, type WorkFilters } from "../logic/workLayout";
import type { Counts } from "../store/selectors";
import { useApp, useAppStore } from "../store/StoreContext";
import { Rails, StubRow } from "./Card";
import { FilterBar } from "./FilterBar";
import { Pill } from "./presentation";
import { useNow } from "./useNow";

const PRIORITY_TONE: Record<number, Tone> = { 0: "red", 1: "amber", 2: "accent", 3: "teal", 4: "gray" };
/** A description longer than this starts collapsed. */
const LONG_DESCRIPTION = 280;

export function TasksPage({ counts }: { counts: Counts }) {
  const store = useAppStore();
  const items = useApp((s) => s.work);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (store.getState().work === null) {
      fetchWork()
        .then((list) => store.getState().workChanged(list.items))
        .catch((failure: unknown) => setError(failure instanceof Error ? failure.message : String(failure)));
    }
  }, [store]);
  return (
    <>
      <FilterBar counts={counts} />
      {items === null ? (
        <div className="empty">{error ? `Could not load the tasks: ${error}` : "Loading the tasks…"}</div>
      ) : (
        <TasksBody items={items} />
      )}
    </>
  );
}

function TasksBody({ items }: { items: WorkItem[] }) {
  const view = useApp((s) => s.view);
  const filters: WorkFilters = useMemo(() => ({ ...view.work, q: view.q }), [view.work, view.q]);
  const entries = useMemo(() => workLayout(items, filters), [items, filters]);
  const guides = useMemo(() => railGuides(entries), [entries]);
  const byId = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
  const { shown, total } = workCounts(items, filters);
  if (items.length === 0) {
    return (
      <div className="empty">
        {"No tasks yet. Create one with "}
        <code>tt work create &quot;title&quot; -p 1</code>
        {". This tab is read-only: tasks are created and changed with "}
        <code>tt work</code>.
      </div>
    );
  }
  return (
    <div className="cards-wrap" id="tasks-wrap">
      <div className="tasks-count" aria-live="polite">{`${shown} of ${total} tasks`}</div>
      {entries.length === 0 && <div className="empty">No tasks match the current filters.</div>}
      <div className="cards cards-stacked" id="tasks">
        {entries.map((entry, index) => {
          const item = byId.get(entry.id);
          if (!item) return null;
          return (
            <Fragment key={entry.id}>
              {entry.context ? (
                <StubRow
                  id={entry.id}
                  depth={entry.depth}
                  rails={guides[index]}
                  title="Not shown as a card: closed, or left out by the filters. Kept so its children stay under it."
                >
                  <span>↳</span>
                  <span className="branch">{entry.id}</span>
                  <span>{item.title}</span>
                  <span>{item.status === "closed" ? "closed" : "open"}</span>
                </StubRow>
              ) : (
                <WorkCard item={item} byId={byId} depth={entry.depth} rails={guides[index]} />
              )}
            </Fragment>
          );
        })}
      </div>
    </div>
  );
}

/** What the state pill says and its tone. */
export function stateOf(item: WorkItem, byId: ReadonlyMap<string, WorkItem>): { text: string; tone: Tone } | null {
  const state = workStateOf(item);
  if (state === "closed") return { text: item.close_reason ? `Closed: ${item.close_reason}` : "Closed", tone: "gray" };
  if (state === "in_progress") {
    return { text: `In progress by ${item.claims.map((claim) => claim.holder).join(", ")}`, tone: "purple" };
  }
  if (state === "blocked") return { text: `Blocked by ${openBlockers(item, byId).join(", ")}`, tone: "orange" };
  if (state === "ready") return { text: "Ready", tone: "green" };
  return null;
}

function openBlockers(item: WorkItem, byId: ReadonlyMap<string, WorkItem>): string[] {
  return item.depends_on
    .filter((dep) => dep.kind === "blocks" && byId.get(dep.id)?.status !== "closed")
    .map((dep) => dep.id);
}

/** Scrolls to and focuses the card of `id`; false when it is not on the page. */
function goTo(id: string): boolean {
  const card = document.querySelector<HTMLElement>(`#tasks [data-id="${CSS.escape(id)}"]`);
  if (!card) return false;
  card.tabIndex = -1;
  card.scrollIntoView({ block: "center" });
  card.focus({ preventScroll: true });
  return true;
}

function DependencyChips({ label, ids }: { label: string; ids: string[] }) {
  const store = useAppStore();
  if (ids.length === 0) return null;
  const open = (id: string) => {
    if (goTo(id)) return;
    // Filtered out: show everything, then go once it is drawn.
    const view = store.getState().view;
    store.getState().setView({ ...view, q: "", work: { status: "all", priority: "", kind: "", state: "" } });
    window.setTimeout(() => goTo(id), 0);
  };
  return (
    <span className="work-deps">
      <span className="work-deps-label">{label}</span>
      {ids.map((id) => (
        <button key={id} type="button" className="work-dep" title={`Go to ${id}`} onClick={() => open(id)}>
          {id}
        </button>
      ))}
    </span>
  );
}

function Description({ text }: { text: string }) {
  const long = text.length > LONG_DESCRIPTION || text.split("\n").length > 5;
  const [expanded, setExpanded] = useState(false);
  if (!text) return null;
  return (
    <div className="work-description">
      <p className={long && !expanded ? "clamped" : undefined}>{text}</p>
      {long && (
        <button type="button" className="work-more" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}

function WorkCard({
  item,
  byId,
  depth,
  rails,
}: {
  item: WorkItem;
  byId: ReadonlyMap<string, WorkItem>;
  depth: number;
  rails: ReturnType<typeof railGuides>[number];
}) {
  const now = useNow();
  const state = stateOf(item, byId);
  const age = (iso: string) => formatAge((now - Date.parse(iso)) / 1000);
  return (
    <article className="card work-card" data-id={item.id} style={{ "--depth": depth } as CSSProperties}>
      <Rails rails={rails} />
      <div className="work-head">
        <span className="work-id">{item.id}</span>
        <h3 className="work-title">{item.title}</h3>
        <Pill tone={PRIORITY_TONE[item.priority] ?? "gray"} title="Priority (P0 is the highest)">{`P${item.priority}`}</Pill>
        <span className="work-kind">{item.kind}</span>
        <span className="work-status">{item.status}</span>
        {state && <Pill tone={state.tone}>{state.text}</Pill>}
      </div>
      <Description text={item.description} />
      <div className="work-meta">
        <DependencyChips label="Waits on" ids={item.depends_on.filter((d) => d.kind === "blocks").map((d) => d.id)} />
        <DependencyChips label="Blocks" ids={item.blocks.filter((d) => d.kind === "blocks").map((d) => d.id)} />
        {item.comment_count > 0 && (
          <span>{`${item.comment_count} comment${item.comment_count === 1 ? "" : "s"}`}</span>
        )}
        {item.external_ref && <span className="work-ref">{item.external_ref}</span>}
        <span title={item.created_at}>{`created ${age(item.created_at)} ago`}</span>
        <span title={item.updated_at}>{`updated ${age(item.updated_at)} ago`}</span>
      </div>
    </article>
  );
}
