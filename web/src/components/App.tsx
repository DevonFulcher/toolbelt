import { lazy, Suspense, useEffect, useState } from "react";
import { useCounts, useRows } from "../store/selectors";
import { useApp } from "../store/StoreContext";
import { AggregatePage } from "./AggregateView";
import { CardList } from "./CardList";
import { FilterBar } from "./FilterBar";
import { FocusBar } from "./FocusBar";
import { LiveIndicator } from "./LiveIndicator";
import { AgentsPage } from "./AgentsView";
import { RunChatPage } from "./runChat/RunChatPage";
import { ProposalsPage } from "./ProposalsView";
import { SelfPage } from "./SelfView";
import { SpendPage } from "./SpendView";
import { TasksPage } from "./TasksView";
import { TooltipProvider } from "./Tooltip";
import { UntrackedCallout } from "./UntrackedCallout";
import { UpdateNotice } from "./UpdateNotice";
import { ClockContext, NowContext } from "./useNow";

// CodeMirror is most of the review view's size: load it when the view is opened.
const ReviewPage = lazy(() => import("./ReviewView").then((module) => ({ default: module.ReviewPage })));

/** How often ages and timeline tracks are re-drawn between server updates. */
const CLOCK_MS = 30_000;

export function App({ clock = Date.now }: { clock?: () => number }) {
  const [now, setNow] = useState(() => clock());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(clock()), CLOCK_MS);
    return () => window.clearInterval(timer);
  }, [clock]);
  return (
    <ClockContext.Provider value={clock}>
    <NowContext.Provider value={now}>
      <TooltipProvider>
        <header>
          <h1>toolbelt factory</h1>
          <LiveIndicator />
          <UpdateNotice />
        </header>
        <main>
          <Content />
        </main>
      </TooltipProvider>
    </NowContext.Provider>
    </ClockContext.Provider>
  );
}

function Content() {
  const ready = useApp((s) => s.ready);
  const error = useApp((s) => s.error);
  const repos = useApp((s) => s.repos);
  const view = useApp((s) => s.view.view);
  const run = useApp((s) => s.view.run);
  const rows = useRows();
  const counts = useCounts(rows);

  if (!ready) {
    return error ? (
      <div className="empty error">{`Could not load the stacks: ${error}`}</div>
    ) : (
      <div className="empty">Loading…</div>
    );
  }
  if (view === "aggregate") {
    // History does not need tracked stacks: archived tasks and PRs count.
    return (
      <AggregatePage counts={counts} />
    );
  }
  if (view === "spend") {
    // Spend is about this machine's sessions, not the tracked stacks.
    return <SpendPage counts={counts} />;
  }
  if (view === "agents" && run) {
    return <RunChatPage counts={counts} runId={run} />;
  }
  if (view === "agents") {
    return <AgentsPage counts={counts} />;
  }
  if (view === "proposals") {
    return <ProposalsPage counts={counts} />;
  }
  if (view === "self") {
    return <SelfPage counts={counts} />;
  }
  if (view === "tasks") {
    // Tasks are `tt work` items, not tracked stacks.
    return <TasksPage counts={counts} />;
  }
  if (view === "review") {
    // Review reads git directly: it does not need tracked stacks either.
    return (
      <Suspense fallback={<div className="empty">Loading…</div>}>
        <ReviewPage counts={counts} />
      </Suspense>
    );
  }
  if (rows.length === 0) {
    return (
      <div className="empty">
        No tracked stacks. Use <code>tt g append</code> to start one.
      </div>
    );
  }
  return (
    <>
      <FilterBar counts={counts} />
      <div id="notices">
        {repos
          .filter((repo) => repo.path_missing)
          .map((repo) => (
            <div className="notice" key={repo.id}>
              {`${repo.name}: checkout no longer exists at ${repo.path}; PR status unavailable.`}
            </div>
          ))}
      </div>
      <UntrackedCallout />
      {/* The Branches view draws the stack as a tree and can be focused on a branch. */}
      <FocusBar rows={rows} />
      <CardList rows={rows} />
      {counts.visible === 0 && counts.inRepo > 0 && (
        <div id="no-match" className="empty">
          No branches match the current filters.
        </div>
      )}
    </>
  );
}
