// The transcript's rows: chat bubbles, folded thinking, compact tool-call rows
// that expand into the full input and result, and muted rows for what the
// harness reports. Every entry has a "Raw" fold with its source JSON.
import { memo, useId, useState, type ReactNode } from "react";
import {
  CLIP_LINES,
  GAP_SECONDS,
  callsOf,
  TOOL_GROUP_MIN,
  clipLines,
  gapLabel,
  lineCount,
  prettyJson,
  toolEdits,
  itemEntries,
  toolGroupSummary,
  toolLine,
  type Item,
} from "../../logic/runChat/entries";
import type { ChatEntry, MetaEntry, PendingSend, PromptEntry, TextEntry, ThinkingEntry, ToolEntry } from "../../logic/runChat/types";
import { formatAbsolute } from "../../logic/format";
import { CopyButton } from "../CopyButton";
import { Markdown } from "./Markdown";

/** A header that opens and closes its body; the body is not drawn while it is closed. */
export function Fold({
  label,
  summary,
  className = "",
  defaultOpen = false,
  children,
}: {
  label: ReactNode;
  summary?: ReactNode;
  className?: string;
  defaultOpen?: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = useId();
  return (
    <div className={`chat-fold ${open ? "open" : ""} ${className}`}>
      <button type="button" className="chat-fold-head" aria-expanded={open} aria-controls={bodyId} onClick={() => setOpen(!open)}>
        <span className="chat-caret" aria-hidden="true" />
        <span className="chat-fold-label">{label}</span>
        {summary !== undefined && <span className="chat-fold-summary">{summary}</span>}
      </button>
      {open && (
        <div id={bodyId} className="chat-fold-body">
          {children}
        </div>
      )}
    </div>
  );
}

export function Stamp({ at }: { at: string | null }) {
  if (at === null) return null;
  const ms = Date.parse(at);
  if (Number.isNaN(ms)) return null;
  return (
    <time className="chat-time" dateTime={at} title={formatAbsolute(ms)}>
      {new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
    </time>
  );
}

export function RawFold({ value }: { value: unknown }) {
  return (
    <Fold label="Raw" className="chat-raw">
      <pre className="chat-pre">{prettyJson(value)}</pre>
    </Fold>
  );
}

/** Text in a monospace block: the first lines, "Show all N lines" for the rest, and a copy button. */
export function ClippedBlock({ text, what, tone = "" }: { text: string; what: string; tone?: "" | "error" }) {
  const [all, setAll] = useState(false);
  const { text: clipped, total, clipped: isClipped } = clipLines(text, CLIP_LINES);
  return (
    <div className={`chat-block ${tone}`}>
      <CopyButton text={text} what={what} />
      <pre className="chat-pre">{all || !isClipped ? text : clipped}</pre>
      {isClipped && (
        <button type="button" className="chat-link" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Show fewer lines" : `Show all ${total} lines`}
        </button>
      )}
    </div>
  );
}

function Gap({ gap }: { gap: number }) {
  return <div className="chat-gap" role="separator">{gapLabel(gap)}</div>;
}

function Bubble({ side, label, at, children, state }: { side: "left" | "right"; label: string; at: string | null; children: ReactNode; state?: string }) {
  return (
    <div className={`chat-row ${side}`}>
      <div className={`chat-bubble ${side}`} aria-label={label}>
        {children}
        <div className="chat-bubble-foot">
          {state ? <span className="chat-sending">{state}</span> : <Stamp at={at} />}
        </div>
      </div>
    </div>
  );
}

export const TaskPrompt = memo(function TaskPrompt({ entry }: { entry: PromptEntry }) {
  return (
    <div className="chat-row right">
      <Fold label={`Task prompt (${lineCount(entry.text)} lines)`} summary={<Stamp at={entry.at} />} className="chat-task">
        <ClippedBlock text={entry.text} what="task prompt" />
        <RawFold value={entry.raw} />
      </Fold>
    </div>
  );
});

export const UserMessage = memo(function UserMessage({ entry }: { entry: PromptEntry }) {
  if (entry.origin === "subagent") {
    // What the agent told one of its subagents: not the user's.
    return (
      <div className="chat-row left">
        <Fold label="Subagent task" className="chat-thinking" summary={<Stamp at={entry.at} />}>
          <ClippedBlock text={entry.text} what="subagent task" />
          <RawFold value={entry.raw} />
        </Fold>
      </div>
    );
  }
  return (
    <Bubble side="right" label={entry.origin === "answer" ? "You (answer)" : "You"} at={entry.at}>
      {entry.origin === "answer" && <div className="chat-bubble-tag">Answer to the agent's question</div>}
      <p className="chat-plain">{entry.text}</p>
      {entry.images > 0 && <p className="chat-plain muted">{`${entry.images} image${entry.images === 1 ? "" : "s"} (in Raw)`}</p>}
    </Bubble>
  );
});

export function PendingMessage({ send }: { send: PendingSend }) {
  return (
    <Bubble side="right" label="You (sending)" at={null} state="Sending…">
      <p className="chat-plain">{send.text}</p>
    </Bubble>
  );
}

export const AssistantMessage = memo(function AssistantMessage({ entry }: { entry: TextEntry }) {
  return (
    <Bubble side="left" label="Agent" at={entry.at}>
      <Markdown text={entry.text} />
      <RawFold value={entry.raw} />
    </Bubble>
  );
});

export const Thinking = memo(function Thinking({ entry }: { entry: ThinkingEntry }) {
  return (
    <div className="chat-row left">
      <Fold label="Thinking…" className="chat-thinking" summary={<Stamp at={entry.at} />}>
        <p className="chat-plain muted">{entry.redacted ? "The model's thinking is not readable (the transcript holds only a signature)." : entry.text}</p>
        <RawFold value={entry.raw} />
      </Fold>
    </div>
  );
});

function Spinner() {
  return <span className="chat-spinner" role="status" aria-label="Running" />;
}

function ToolInput({ tool }: { tool: ToolEntry }) {
  const edits = toolEdits(tool.name, tool.input);
  if (tool.name === "Bash" && typeof tool.input.command === "string") {
    return <ClippedBlock text={tool.input.command} what="command" />;
  }
  if (edits) {
    return (
      <div className="chat-diff" aria-label="Edit">
        {edits.map((edit, i) => (
          <div key={i} className="chat-diff-edit">
            {edit.before !== "" && <pre className="chat-pre del">{edit.before.split("\n").map((l) => `- ${l}`).join("\n")}</pre>}
            {edit.after !== "" && <pre className="chat-pre add">{edit.after.split("\n").map((l) => `+ ${l}`).join("\n")}</pre>}
          </div>
        ))}
      </div>
    );
  }
  if (tool.name === "Write" && typeof tool.input.content === "string") {
    return <ClippedBlock text={tool.input.content} what="file content" />;
  }
  return <ClippedBlock text={prettyJson(tool.input)} what="input" />;
}

export const ToolRow = memo(function ToolRow({ tool }: { tool: ToolEntry }) {
  const headline = toolLine(tool);
  const status = tool.pending ? <Spinner /> : tool.is_error ? <span className="chat-badge error">failed</span> : null;
  return (
    <Fold
      className={`chat-tool ${tool.is_error ? "error" : ""} ${tool.pending ? "pending" : ""}`}
      label={
        <>
          <span className="chat-tool-name">{tool.name}</span>
          <span className="chat-tool-arg">{headline}</span>
        </>
      }
      summary={
        <>
          {status}
          <Stamp at={tool.at} />
        </>
      }
    >
      <div className="chat-tool-section">Input</div>
      <ToolInput tool={tool} />
      <div className="chat-tool-section">Result</div>
      {tool.pending ? (
        <p className="chat-plain muted">Waiting for the result…</p>
      ) : tool.result === null || tool.result === "" ? (
        <p className="chat-plain muted">No output.</p>
      ) : (
        <ClippedBlock text={tool.result} what="result" tone={tool.is_error ? "error" : ""} />
      )}
      {tool.result_images > 0 && <p className="chat-plain muted">{`${tool.result_images} image${tool.result_images === 1 ? "" : "s"} in the result (in Raw)`}</p>}
      <RawFold value={tool.raw} />
    </Fold>
  );
});

const sameEntries = (a: unknown[], b: unknown[]): boolean => a.length === b.length && a.every((entry, i) => entry === b[i]);

/** One member of a tool-call item: a call, or the thinking or system row between calls. */
function Member({ entry }: { entry: ChatEntry }) {
  if (entry.kind === "tool") return <ToolRow tool={entry} />;
  if (entry.kind === "thinking") return <Thinking entry={entry} />;
  if (entry.kind === "system" || entry.kind === "other") return <MetaRows entries={[entry]} />;
  return null;
}

export const ToolCalls = memo(
  function ToolCalls({ entries }: { entries: ChatEntry[] }) {
    const calls = callsOf(entries);
    const members = (
      <div className="chat-tools">
        {entries.map((entry) => (
          <Member key={entry.index} entry={entry} />
        ))}
      </div>
    );
    if (calls.length < TOOL_GROUP_MIN) return <div className="chat-row left wide">{members}</div>;
    const running = calls.some((t) => t.pending);
    return (
      <div className="chat-row left wide">
        <Fold
          className="chat-tool-group"
          label={
            <>
              {running && <Spinner />}
              {`${calls.length} tool calls`}
            </>
          }
          summary={toolGroupSummary(calls)}
        >
          {members}
        </Fold>
      </div>
    );
  },
  (a, b) => sameEntries(a.entries, b.entries),
);

function metaTitle(entry: MetaEntry): string {
  if (entry.kind === "system") return `System: ${entry.subtype}`;
  return `Other${entry.row_type ? `: ${entry.row_type}` : ""}`;
}

function MetaOne({ entry }: { entry: MetaEntry }) {
  return (
    <Fold label={metaTitle(entry)} className="chat-meta" summary={<Stamp at={entry.at} />}>
      {/* A system entry's data is its source; another row is kept whole in raw. */}
      <ClippedBlock text={prettyJson(entry.kind === "system" ? entry.data : entry.raw)} what="details" />
    </Fold>
  );
}

/** What the harness reports, folded: one row, or one fold over a run of them. */
export const MetaRows = memo(
  function MetaRows({ entries }: { entries: MetaEntry[] }) {
    if (entries.length === 1) {
      return (
        <div className="chat-row center">
          <MetaOne entry={entries[0]} />
        </div>
      );
    }
    const kinds = [...new Set(entries.map((e) => (e.kind === "system" ? e.subtype : e.row_type ?? "other")))];
    return (
      <div className="chat-row center">
        <Fold label={`${entries.length} system entries`} className="chat-meta" summary={kinds.join(", ")}>
          {entries.map((entry) => (
            <MetaOne key={entry.index} entry={entry} />
          ))}
        </Fold>
      </div>
    );
  },
  (a, b) => sameEntries(a.entries, b.entries),
);

/** One display item of the transcript, with its time gap. */
export const ItemView = memo(
  function ItemView({ item }: { item: Item }) {
    const side = itemEntries(item)[0].sidechain;
    return (
      <div className={side ? "chat-side" : undefined}>
        {item.gap >= GAP_SECONDS && <Gap gap={item.gap} />}
        {item.kind === "task" ? (
          <TaskPrompt entry={item.entry} />
        ) : item.kind === "user" ? (
          <UserMessage entry={item.entry} />
        ) : item.kind === "assistant" ? (
          <AssistantMessage entry={item.entry} />
        ) : item.kind === "thinking" ? (
          <Thinking entry={item.entry} />
        ) : item.kind === "tools" ? (
          <ToolCalls entries={item.entries} />
        ) : (
          <MetaRows entries={item.entries} />
        )}
      </div>
    );
  },
  (a, b) => a.item.gap === b.item.gap && sameEntries(itemEntries(a.item), itemEntries(b.item)),
);
