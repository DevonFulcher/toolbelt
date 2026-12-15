// What git says about a branch's worktree (see api WorktreeGitState): the
// operation it is stopped in the middle of, the changes not committed (the
// kinds a shell prompt names: conflicted, staged, modified, deleted, renamed,
// untracked) and the distance from its upstream. It is about the files, not
// about who holds the worktree.
import type { Tone, WorktreeGitState } from "../api/generated";
import { Pill } from "./presentation";

const OPERATION: Record<
  NonNullable<WorktreeGitState["operation"]>,
  { text: string; title: string }
> = {
  rebase: {
    text: "mid-rebase",
    title:
      "A rebase is stopped in this worktree (git rebase --continue or --abort)",
  },
  merge: {
    text: "mid-merge",
    title:
      "A merge is stopped in this worktree (git merge --continue or --abort)",
  },
  cherry_pick: {
    text: "mid-cherry-pick",
    title: "A cherry-pick is stopped in this worktree",
  },
  revert: { text: "mid-revert", title: "A revert is stopped in this worktree" },
  bisect: {
    text: "bisecting",
    title: "A git bisect is running in this worktree",
  },
  am: { text: "mid-am", title: "A git am is stopped in this worktree" },
};

const CHANGES = [
  ["conflicted", "conflicted", "Files in a merge conflict", "red"],
  ["staged", "staged", "Files with a change in the index", "teal"],
  [
    "modified",
    "modified",
    "Files changed in the working tree and not staged",
    "amber",
  ],
  ["deleted", "deleted", "Files deleted", "amber"],
  ["renamed", "renamed", "Files renamed", "teal"],
  ["untracked", "untracked", "Files git does not track yet", "gray"],
] as const satisfies readonly (readonly [
  keyof WorktreeGitState,
  string,
  string,
  Tone,
])[];

export function WorktreeStateChips({ state }: { state: WorktreeGitState }) {
  const operation =
    state.operation === null ? null : OPERATION[state.operation];
  const changes = CHANGES.filter(([key]) => state[key] > 0);
  const ahead = state.ahead ?? 0;
  const behind = state.behind ?? 0;
  const clean = operation === null && changes.length === 0;
  return (
    <span className="worktree-state">
      {operation && (
        <Pill tone="amber" title={operation.title}>
          {operation.text}
        </Pill>
      )}
      {changes.map(([key, word, title, tone]) => (
        <Pill key={key} tone={tone} title={title}>
          {`${state[key]} ${word}`}
        </Pill>
      ))}
      {clean && <span className="muted">clean</span>}
      {ahead > 0 && (
        <Pill tone="gray" title="Commits not pushed to the upstream branch">
          {`↑${ahead}`}
        </Pill>
      )}
      {behind > 0 && (
        <Pill
          tone="gray"
          title="Commits on the upstream branch this one does not have"
        >
          {`↓${behind}`}
        </Pill>
      )}
    </span>
  );
}
