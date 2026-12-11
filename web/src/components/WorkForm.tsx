// The fields of a task, shared by the "New task" form and a card's editor:
// title, priority, kind, description, notes, parent, the tasks it waits on and
// its external reference. Pickers choose from the tasks that exist, by id and
// title. The form around it decides what Enter and Escape do.
import type { WorkItem, WorkKind } from "../api/generated";
import { WORK_KINDS, WORK_PRIORITIES } from "../logic/workLayout";
import type { WorkDraft } from "../logic/workOps";
import { StableSelect } from "./StableSelect";

const LABEL_LENGTH = 70;

/** "w-3 · Title", cut short for a select. */
export function taskLabel(item: Pick<WorkItem, "id" | "title">): string {
  const text = `${item.id} · ${item.title}`;
  return text.length > LABEL_LENGTH ? `${text.slice(0, LABEL_LENGTH - 1)}…` : text;
}

export function WorkFields({
  draft,
  onChange,
  candidates,
  disabled,
  autoFocus,
}: {
  draft: WorkDraft;
  onChange: (draft: WorkDraft) => void;
  /** The tasks a parent or a dependency can be chosen from (not the task itself). */
  candidates: readonly WorkItem[];
  disabled: boolean;
  autoFocus?: boolean;
}) {
  const set = (change: Partial<WorkDraft>) => onChange({ ...draft, ...change });
  const byId = new Map(candidates.map((item) => [item.id, item]));
  // The chosen parent stays in the list even when it is closed.
  const parentOptions = [
    { value: "", label: "No parent" },
    ...candidates.filter((item) => item.status === "open" || item.id === draft.parent_id).map((item) => ({ value: item.id, label: taskLabel(item) })),
  ];
  const waitOptions = [
    { value: "", label: "Add a task it waits on…" },
    ...candidates
      .filter((item) => item.status === "open" && !draft.waits_on.includes(item.id))
      .map((item) => ({ value: item.id, label: taskLabel(item) })),
  ];
  return (
    <div className="work-fields">
      <label className="work-field work-field-title">
        Title
        <input
          type="text"
          name="title"
          value={draft.title}
          disabled={disabled}
          autoFocus={autoFocus}
          required
          onChange={(event) => set({ title: event.target.value })}
        />
      </label>
      <div className="work-field-row">
        <label className="work-field">
          Priority
          <StableSelect
            name="priority"
            ariaLabel="Priority"
            value={String(draft.priority)}
            disabled={disabled}
            options={WORK_PRIORITIES.map((p) => ({ value: String(p), label: `P${p}` }))}
            onChange={(value) => set({ priority: Number(value) })}
          />
        </label>
        <label className="work-field">
          Kind
          <StableSelect
            name="kind"
            ariaLabel="Kind"
            value={draft.kind}
            disabled={disabled}
            options={WORK_KINDS.map((value) => ({ value, label: value }))}
            onChange={(value) => set({ kind: value as WorkKind })}
          />
        </label>
        <label className="work-field">
          External ref
          <input
            type="text"
            name="external_ref"
            value={draft.external_ref}
            placeholder="ticket or PR"
            disabled={disabled}
            onChange={(event) => set({ external_ref: event.target.value })}
          />
        </label>
      </div>
      <label className="work-field">
        Description
        <textarea
          name="description"
          rows={3}
          value={draft.description}
          disabled={disabled}
          onChange={(event) => set({ description: event.target.value })}
        />
      </label>
      <label className="work-field">
        Notes
        <textarea name="notes" rows={2} value={draft.notes} disabled={disabled} onChange={(event) => set({ notes: event.target.value })} />
      </label>
      <label className="work-field">
        Parent
        <StableSelect
          name="parent_id"
          ariaLabel="Parent"
          value={draft.parent_id}
          disabled={disabled}
          options={parentOptions}
          onChange={(value) => set({ parent_id: value })}
        />
      </label>
      <div className="work-field">
        <span>Waits on</span>
        <span className="work-chosen">
          {draft.waits_on.map((id) => (
            <button
              key={id}
              type="button"
              className="work-dep"
              disabled={disabled}
              title={`${byId.get(id)?.title ?? id}: stop waiting on it`}
              aria-label={`Stop waiting on ${id}`}
              onClick={() => set({ waits_on: draft.waits_on.filter((other) => other !== id) })}
            >
              {`${id} ✕`}
            </button>
          ))}
        </span>
        <StableSelect
          name="waits_on"
          ariaLabel="Waits on"
          value=""
          disabled={disabled}
          options={waitOptions}
          onChange={(value) => value && set({ waits_on: [...draft.waits_on, value] })}
        />
      </div>
    </div>
  );
}
