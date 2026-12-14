// Comments in a diff editor: click a line number (shift-click, or drag down the
// numbers, for a range) to open a box under the line; your comments and the PR's threads show under their
// lines. The widgets are React trees rendered into CodeMirror's block widgets.
import { type EditorState, type Extension, type Range, StateEffect, StateField } from "@codemirror/state";
import { type BlockInfo, Decoration, type DecorationSet, EditorView, WidgetType } from "@codemirror/view";
import type { ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import type { InlineItem } from "../logic/reviewComments";
import { CommentCard, CommentForm, type CommentActions, ThreadCard } from "./ReviewComments";

/** The lines of a box being written, 1-based and inclusive, and the line the
 * range started from (a shift-click extends from it). */
interface Open {
  from: number;
  to: number;
  anchor: number;
}

const setItems = StateEffect.define<InlineItem[]>();
const openBox = StateEffect.define<Open | null>();
/** The lines being dragged over, or null when no drag is going. */
const dragLines = StateEffect.define<{ from: number; to: number } | null>();

const roots = new WeakMap<HTMLElement, Root>();

/** A block widget showing a React element. Two widgets with the same ``key``
 * show the same thing, so CodeMirror keeps the first one's DOM (and what was
 * typed in it). */
class ReactWidget extends WidgetType {
  constructor(
    private readonly key: string,
    private readonly element: (view: EditorView) => ReactElement,
  ) {
    super();
  }

  override eq(other: ReactWidget): boolean {
    return other.key === this.key;
  }

  override toDOM(view: EditorView): HTMLElement {
    const dom = document.createElement("div");
    dom.className = "review-inline";
    const root = createRoot(dom);
    roots.set(dom, root);
    root.render(this.element(view));
    return dom;
  }

  override destroy(dom: HTMLElement): void {
    const root = roots.get(dom);
    roots.delete(dom);
    // CodeMirror destroys widgets while it updates, which may be during a render.
    queueMicrotask(() => root?.unmount());
  }

  // Typing, clicking and selecting inside a widget are the widget's.
  override ignoreEvent(): boolean {
    return true;
  }
}

export interface CommentEditorConfig {
  /** The side of the diff this editor shows. */
  side: "old" | "new";
  /** The file's path now, and where it was (a renamed file). */
  path: string;
  oldPath: string | null;
  items: InlineItem[];
  /** Read when a widget acts, so a new set of actions needs no new editor. */
  actions: () => CommentActions;
}

export interface CommentEditor {
  extension: Extension;
  /** The line-number gutter's mousedown handler. */
  onLineNumber: (view: EditorView, line: BlockInfo, event: Event) => boolean;
}

/** The comment extension of one editor. */
export function commentEditor(config: CommentEditorConfig): CommentEditor {
  const { side, path, oldPath, actions } = config;
  const clamp = (state: EditorState, line: number): number => Math.min(Math.max(line, 1), state.doc.lines);

  function build(
    state: EditorState,
    items: InlineItem[],
    open: Open | null,
    drag: { from: number; to: number } | null,
  ): DecorationSet {
    const ranges: Range<Decoration>[] = [];
    if (drag !== null) {
      for (let n = clamp(state, drag.from); n <= clamp(state, drag.to); n++) {
        ranges.push(Decoration.line({ class: "review-selecting-line" }).range(state.doc.line(n).from));
      }
    }
    const lineClass = { comment: "review-commented-line", thread: "review-thread-line" };
    const place = (from: number, to: number, kind: "comment" | "thread", widget: Decoration): void => {
      for (let n = clamp(state, from); n <= clamp(state, to); n++) {
        ranges.push(Decoration.line({ class: lineClass[kind] }).range(state.doc.line(n).from));
      }
      ranges.push(widget.range(state.doc.line(clamp(state, to)).to));
    };
    for (const item of items) {
      if (item.kind === "comment") {
        const comment = item.comment;
        const key = `comment:${comment.id}:${comment.start_line}-${comment.end_line}:${comment.body}:${comment.state}:${comment.reply ?? ""}:${comment.error ?? ""}`;
        place(
          comment.start_line,
          comment.end_line,
          "comment",
          Decoration.widget({ widget: new ReactWidget(key, () => <CommentCard comment={comment} actions={actions()} />), block: true, side: 1 }),
        );
      } else {
        const thread = item.thread;
        const key = `thread:${thread.path}:${thread.line}:${thread.comments.length}:${thread.resolved}`;
        place(
          thread.line ?? 1,
          thread.line ?? 1,
          "thread",
          Decoration.widget({ widget: new ReactWidget(key, () => <ThreadCard thread={thread} />), block: true, side: 1 }),
        );
      }
    }
    if (open !== null) {
      const { from, to } = open;
      const where = from === to ? `line ${from}` : `lines ${from}-${to}`;
      ranges.push(
        Decoration.widget({
          widget: new ReactWidget(`open:${from}-${to}`, (view) => (
            <CommentForm
              placeholder={`Comment on ${where}${side === "old" ? " (old)" : ""}`}
              save="Comment"
              saving="Sending…"
              onSubmit={(body) =>
                actions()
                  .add({ path, old_path: oldPath, side, start_line: from, end_line: to, body })
                  .then(() => view.dispatch({ effects: openBox.of(null) }))
              }
              onCancel={() => view.dispatch({ effects: openBox.of(null) })}
            />
          )),
          block: true,
          side: 2,
        }).range(state.doc.line(clamp(state, to)).to),
      );
    }
    return Decoration.set(ranges, true);
  }

  interface Held {
    items: InlineItem[];
    open: Open | null;
    drag: { from: number; to: number } | null;
    decorations: DecorationSet;
  }
  const field = StateField.define<Held>({
    create: (state) => ({
      items: config.items,
      open: null,
      drag: null,
      decorations: build(state, config.items, null, null),
    }),
    update(held, transaction) {
      let { items, open, drag } = held;
      let changed = transaction.docChanged;
      for (const effect of transaction.effects) {
        if (effect.is(setItems)) {
          items = effect.value;
          changed = true;
        } else if (effect.is(openBox)) {
          open = effect.value;
          changed = true;
        } else if (effect.is(dragLines)) {
          drag = effect.value;
          changed = true;
        }
      }
      return changed ? { items, open, drag, decorations: build(transaction.state, items, open, drag) } : held;
    },
    provide: (f) => EditorView.decorations.from(f, (held) => held.decorations),
  });

  return {
    extension: field,
    onLineNumber: (view, line, event) => {
      const number = view.state.doc.lineAt(line.from).number;
      const open = view.state.field(field).open;
      const mouse = event as MouseEvent;
      const anchor = mouse.shiftKey && open !== null ? open.anchor : number;
      // Keep the page from selecting text while the pointer moves down the numbers.
      mouse.preventDefault();
      const range = (end: number): { from: number; to: number } => ({
        from: Math.min(anchor, end),
        to: Math.max(anchor, end),
      });
      let end = number;
      view.dispatch({ effects: [openBox.of(null), dragLines.of(range(end))] });
      const move = (e: MouseEvent): void => {
        const pos = view.posAtCoords({ x: e.clientX, y: e.clientY }, false);
        end = view.state.doc.lineAt(pos).number;
        view.dispatch({ effects: dragLines.of(range(end)) });
      };
      const up = (): void => {
        document.removeEventListener("mousemove", move);
        document.removeEventListener("mouseup", up);
        const { from, to } = range(end);
        view.dispatch({ effects: [dragLines.of(null), openBox.of({ from, to, anchor })] });
      };
      document.addEventListener("mousemove", move);
      document.addEventListener("mouseup", up);
      return true;
    },
  };
}

/** Replaces what the editor shows under lines. */
export function showItems(view: EditorView, items: InlineItem[]): void {
  view.dispatch({ effects: setItems.of(items) });
}

/** Scrolls the editor's line to the middle of the screen. */
export function scrollToLine(view: EditorView, line: number): void {
  const found = view.state.doc.line(Math.min(Math.max(line, 1), view.state.doc.lines));
  view.dispatch({ effects: EditorView.scrollIntoView(found.from, { y: "center" }) });
}
