// Park a task from its card (see docs/parking.md): a Park button opens a dialog
// to choose when it comes back (a time, another task's PR merging, another task
// being done) and why; a parked card has Unpark. Parking is a quick write: the
// button is disabled and says what it is doing while the request is out, and
// the card changes through the live stream.
import { useState } from "react";
import { parkBranch, unparkBranch } from "../api/client";
import type { ParkInfo, ParkUntil } from "../api/generated";
import { fromLocalInput, parkPicks, toLocalInput } from "../logic/parkPicks";
import { useApp } from "../store/StoreContext";
import { Dialog } from "./Dialog";
import { StableSelect } from "./StableSelect";
import { PillButton } from "./presentation";

export function ParkControls({ id, name, park }: { id: string; name: string; park: ParkInfo | null }) {
  const [open, setOpen] = useState(false);
  const [working, setWorking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const unpark = (): void => {
    setWorking(true);
    setProblem(null);
    unparkBranch(id)
      .catch((error: unknown) => setProblem(error instanceof Error ? error.message : String(error)))
      .finally(() => setWorking(false));
  };

  return (
    <>
      {park === null ? (
        <PillButton title="Set this task aside until a time, a PR merging or a task being done" onClick={() => setOpen(true)}>
          Park
        </PillButton>
      ) : (
        <PillButton disabled={working} title="Take this task back now" onClick={unpark}>
          {working ? "Unparking…" : "Unpark"}
        </PillButton>
      )}
      {problem && (
        <div className="error" role="alert">
          {problem}
        </div>
      )}
      {open && <ParkDialog id={id} name={name} onClose={() => setOpen(false)} />}
    </>
  );
}

/** The tracked branches this one can wait for, as `id\tlabel` lines in one string so the selector's result is stable. */
function useTargets(id: string, until: ParkUntil): { id: string; label: string }[] {
  const joined = useApp((s) => {
    const mine = s.branchesById[id];
    if (!mine) return "";
    return s.branches
      .filter((other) => {
        const status = s.statuses[other.id];
        if (other.id === id || other.removed || status?.load !== "loaded") return false;
        if (status.next.kind === "done") return false;
        // A PR to merge needs a PR; a task to finish only needs a task.
        return until === "pr_merged" ? status.pr_number !== null : true;
      })
      .map((other) => {
        const status = s.statuses[other.id];
        const pr = status?.load === "loaded" && status.pr_number !== null ? ` (#${status.pr_number})` : "";
        return `${other.id}\t${other.name}${pr}`;
      })
      .join("\n");
  });
  return joined === ""
    ? []
    : joined.split("\n").map((line) => {
        const [targetId, label] = line.split("\t");
        return { id: targetId, label };
      });
}

function ParkDialog({ id, name, onClose }: { id: string; name: string; onClose: () => void }) {
  const [until, setUntil] = useState<ParkUntil>("time");
  const [at, setAt] = useState("");
  const [target, setTarget] = useState("");
  const [note, setNote] = useState("");
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const targets = useTargets(id, until);
  const chosen = targets.some((option) => option.id === target) ? target : "";
  const when = fromLocalInput(at);
  const ready = until === "time" ? when !== null && when.getTime() > Date.now() : chosen !== "";

  const send = (): void => {
    setSending(true);
    setProblem(null);
    parkBranch({
      id,
      until,
      at: until === "time" && when ? when.toISOString() : null,
      target: until === "time" ? null : chosen,
      note: note.trim(),
    })
      .then(onClose)
      .catch((error: unknown) => {
        setProblem(error instanceof Error ? error.message : String(error));
        setSending(false);
      });
  };

  return (
    <Dialog title={`Park ${name}`} onClose={onClose}>
      <p>
        Set {name} aside: it stops asking for you (it leaves Priorities) until the condition below is met. CI, the PR and
        reviewers carry on, and a question from an agent ends the park.
      </p>
      <fieldset className="park-choice" disabled={sending}>
        <label>
          <input type="radio" name="park-until" checked={until === "time"} onChange={() => setUntil("time")} /> Until a
          time
        </label>
        <label>
          <input type="radio" name="park-until" checked={until === "pr_merged"} onChange={() => setUntil("pr_merged")} />{" "}
          Until a PR is merged
        </label>
        <label>
          <input type="radio" name="park-until" checked={until === "task_done"} onChange={() => setUntil("task_done")} />{" "}
          Until a task is done
        </label>
      </fieldset>
      {until === "time" ? (
        <>
          <p className="park-picks">
            {parkPicks(new Date()).map((pick) => (
              <button
                key={pick.key}
                type="button"
                className="agents-toggle"
                disabled={sending}
                aria-pressed={at === toLocalInput(pick.at)}
                onClick={() => setAt(toLocalInput(pick.at))}
              >
                {pick.label}
              </button>
            ))}
          </p>
          <p>
            <label>
              Until{" "}
              <input type="datetime-local" value={at} disabled={sending} onChange={(event) => setAt(event.target.value)} />
            </label>
          </p>
        </>
      ) : (
        <p>
          <label>
            {until === "pr_merged" ? "PR of" : "Task"}{" "}
            <StableSelect
              value={chosen}
              disabled={sending}
              ariaLabel={until === "pr_merged" ? "Branch whose PR to wait for" : "Task to wait for"}
              options={[
                { value: "", label: "Choose a branch…" },
                ...targets.map((option) => ({ value: option.id, label: option.label })),
              ]}
              onChange={setTarget}
            />
          </label>
        </p>
      )}
      <p>
        <label>
          Why (optional){" "}
          <input
            type="text"
            value={note}
            disabled={sending}
            placeholder="Waiting on the API change"
            onChange={(event) => setNote(event.target.value)}
          />
        </label>
      </p>
      {problem && (
        <p className="error" role="alert">
          {problem}
        </p>
      )}
      <p>
        <button type="button" className="merge-button" disabled={sending || !ready} onClick={send}>
          {sending ? "Parking…" : "Park"}
        </button>{" "}
        <button type="button" className="agents-toggle" disabled={sending} onClick={onClose}>
          Cancel
        </button>
      </p>
    </Dialog>
  );
}
