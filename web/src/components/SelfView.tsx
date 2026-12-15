// The Self view: a daily agent reads the last 24 hours of your interactive and
// autonomous agent sessions and adds a finding to the table: what worked well,
// what did not work well in the system's behavior, and a recommendation. The server pushes the data
// whenever it changes (a review starting, ending or adding a finding); the page
// fetches it on opening, in case an event was missed meanwhile.
import { useCallback, useEffect, useState } from "react";
import { fetchSelfReview, runSelfReview } from "../api/client";
import type { SelfFinding, SelfReview } from "../api/generated";
import { formatAbsolute } from "../logic/format";
import type { Counts } from "../store/selectors";
import { useApp, useAppStore } from "../store/StoreContext";
import { ActOnFinding } from "./ActOnFinding";
import { ChatLink } from "./AgentsView";
import { FilterBar } from "./FilterBar";
import { Markdown } from "./runChat/Markdown";
import "./self.css";

function useSelfReview(): { review: SelfReview | null; error: string | null } {
  const store = useAppStore();
  const review = useApp((s) => s.selfReviewView);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(() => {
    fetchSelfReview()
      .then((data) => store.getState().selfReviewChanged(data))
      .catch((failure: unknown) =>
        setError(failure instanceof Error ? failure.message : String(failure)),
      );
  }, [store]);
  useEffect(reload, [reload]);
  return { review, error };
}

export function SelfPage({ counts }: { counts: Counts }) {
  const { review, error } = useSelfReview();
  return (
    <>
      <FilterBar counts={counts} />
      {review === null ? (
        <div className="empty">
          {error ? `Could not load the self-review: ${error}` : "Loading the self-review…"}
        </div>
      ) : (
        <div className="self">
          <SelfStatus review={review} />
          {review.findings.length === 0 ? (
            <div className="empty">
              No findings yet. The first review runs once the agents may run, or press Run now.
            </div>
          ) : (
            <FindingsTable findings={review.findings} />
          )}
        </div>
      )}
    </>
  );
}

function SelfStatus({ review }: { review: SelfReview }) {
  const [starting, setStarting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const busy = starting || review.running;
  const runNow = (): void => {
    setStarting(true);
    setProblem(null);
    runSelfReview()
      .catch((failure: unknown) =>
        setProblem(failure instanceof Error ? failure.message : String(failure)),
      )
      .finally(() => setStarting(false));
  };
  const last = review.last_run_at
    ? `${formatAbsolute(Date.parse(review.last_run_at))} (${review.last_run_state})`
    : "never";
  const next = review.next_run_at
    ? formatAbsolute(Date.parse(review.next_run_at))
    : "when the agents may run";
  return (
    <div className="self-status">
      <div>
        <strong>{review.status}</strong>
        <p>
          {`Last review: ${last}. Next: ${next}. Runs every ${review.cadence_hours} hours.`}
          {review.last_run_id && (
            <>
              {" "}
              <ChatLink runId={review.last_run_id}>Last run</ChatLink>
            </>
          )}
        </p>
        {review.last_run_error && review.last_run_state !== "succeeded" && (
          <p className="self-problem">{`The last review failed: ${review.last_run_error}`}</p>
        )}
        {problem && <p className="self-problem">{problem}</p>}
      </div>
      <button type="button" disabled={busy} onClick={runNow}>
        {starting ? "Starting…" : review.running ? "Reviewing…" : "Run now"}
      </button>
    </div>
  );
}

function Items({ items }: { items: string[] }) {
  if (items.length === 0) return <span className="self-none">None</span>;
  return (
    <ul>
      {items.map((item, index) => (
        <li key={index}>{item}</li>
      ))}
    </ul>
  );
}

function FindingsTable({ findings }: { findings: SelfFinding[] }) {
  return (
    <table className="self-findings">
      <thead>
        <tr>
          <th>Date</th>
          <th>Worked well</th>
          <th>Did not work well</th>
          <th>Recommendation</th>
        </tr>
      </thead>
      <tbody>
        {findings.map((finding) => (
          <tr key={finding.id}>
            <td className="self-date">
              <strong>{formatAbsolute(Date.parse(finding.created_at))}</strong>
              <span>{finding.period}</span>
              {finding.run_id && <ChatLink runId={finding.run_id} />}
            </td>
            <td>
              <Items items={finding.worked_well} />
            </td>
            <td>
              <Items items={finding.did_not_work} />
            </td>
            <td className="self-recommendation">
              <Markdown text={finding.recommendation} />
              <ActOnFinding finding={finding} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
