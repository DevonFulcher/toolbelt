import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { groupedLayout, prioritiesLayout, railGuides, stackedLayout, type Section } from "../logic/layout";
import type { Row } from "../logic/rows";
import { useApp, useAppStore } from "../store/StoreContext";
import { Card, Stub } from "./Card";
import { CapControl } from "./CapControl";

const NO_RAILS: never[] = [];

/**
 * The card views: `stacked` (one section per repo, indented by stack depth
 * with rails to the parents) and `grouped` (sections by what happens next).
 * Sections are collapsible with sticky headers; a card whose section changed
 * since the last layout (its next action moved it) flashes.
 */
export function CardList({ rows }: { rows: Row[] }) {
  const store = useAppStore();
  const view = useApp((s) => s.view);
  const collapsed = useApp((s) => s.collapsed);
  const folded = useApp((s) => s.folded);
  const stacked = view.view === "stacked";
  const sections = useMemo(
    () =>
      stacked
        ? stackedLayout(rows, view, new Set(folded))
        : view.view === "priorities"
          ? prioritiesLayout(rows, view)
          : groupedLayout(rows, view),
    [rows, view, stacked, folded],
  );

  // Where each card is placed (section keys: a grouped card can be in several,
  // the first is where "open in stack" takes it).
  const placement = useMemo(() => {
    const placed = new Map<string, Section>();
    const keys = new Map<string, string[]>();
    for (const section of sections) {
      for (const entry of section.entries) {
        if (entry.context) continue;
        if (!placed.has(entry.id)) placed.set(entry.id, section);
        keys.set(entry.id, [...(keys.get(entry.id) ?? []), section.key]);
      }
    }
    return { placed, keys };
  }, [sections]);

  // A card that was in other sections last time, and is in this one now,
  // moved because what it is blocked on did. (A different view starts afresh.)
  const lastSections = useRef<{ view: string; keys: Map<string, string[]> }>({
    view: view.view,
    keys: new Map(),
  });
  const moved = useMemo(() => {
    const out = new Set<string>();
    const last = lastSections.current;
    if (last.view !== view.view) return out;
    for (const [id, keys] of placement.keys) {
      const before = last.keys.get(id);
      if (before === undefined) continue;
      for (const key of keys) if (!before.includes(key)) out.add(`${key}\u0000${id}`);
    }
    return out;
    // `lastSections` is read-only here; it is updated after the commit.
  }, [placement, view.view]);
  useEffect(() => {
    lastSections.current = { view: view.view, keys: placement.keys };
  }, [placement, view.view]);

  // Highlighting a card opened in its stack.
  const [jump, setJump] = useState<{ id: string; section: string; n: number } | null>(null);
  // A leaf card's "open in stacked view": once the stacked layout is there,
  // scroll to the card and highlight it among its stack.
  const reveal = useRef<string | null>(null);
  const onOpenInStack = useCallback(
    (id: string, root: string) => {
      reveal.current = id;
      store.getState().focusRoot(root, "stacked");
    },
    [store],
  );
  useEffect(() => {
    const id = reveal.current;
    const section = id ? placement.placed.get(id) : undefined;
    if (!id || !stacked || !section) return;
    reveal.current = null;
    store.getState().expandSection(section.key);
    setJump((previous) => ({ id, section: section.key, n: (previous?.n ?? 0) + 1 }));
  }, [placement, stacked, store]);
  useEffect(() => {
    if (!jump) return undefined;
    const section = [...document.querySelectorAll<HTMLElement>(".cards-section")].find(
      (el) => el.dataset.key === jump.section,
    );
    const target = [...(section?.querySelectorAll<HTMLElement>("[data-id]") ?? [])].find(
      (el) => el.dataset.id === jump.id,
    );
    target?.scrollIntoView?.({ block: "center", behavior: "smooth" });
    const timer = window.setTimeout(() => setJump(null), 1800);
    return () => window.clearTimeout(timer);
  }, [jump]);

  return (
    <div className="cards-wrap" id="cards-wrap">
      <div className={`cards${stacked ? " cards-stacked" : ""}`} id="cards">
        {sections.map((section) => {
          const isCollapsed = collapsed.includes(section.key);
          const guides = stacked ? railGuides(section.entries) : [];
          const count = section.entries.filter((entry) => !entry.context).length;
          return (
            <section
              key={section.key}
              className={`cards-section${isCollapsed ? " collapsed" : ""}`}
              data-key={section.key}
              data-tone={section.tone || undefined}
            >
              <h2 className="cards-group">
                <button
                  type="button"
                  aria-expanded={!isCollapsed}
                  onClick={() => store.getState().toggleSection(section.key)}
                >
                  <span className="cg-caret" aria-hidden="true" />
                  <span className="cg-label">{section.label}</span>
                  <span className="cg-count">{count}</span>
                  {section.meaning && <span className="cg-meaning">{section.meaning}</span>}
                </button>
              </h2>
              {!isCollapsed && (
                <div className="cards-section-body">
                  {section.entries.map((entry, index) => {
                    const rails = stacked ? guides[index] : NO_RAILS;
                    const depth = stacked ? entry.depth : 0;
                    if (entry.context) {
                      return (
                        <Stub
                          key={`stub:${entry.id}`}
                          id={entry.id}
                          depth={depth}
                          rails={rails}
                          highlighted={jump?.id === entry.id && jump.section === section.key}
                        />
                      );
                    }
                    return (
                      <Fragment key={entry.id}>
                        <Card
                          id={entry.id}
                          depth={depth}
                          rails={rails}
                          moved={moved.has(`${section.key}\u0000${entry.id}`)}
                          also={entry.also}
                          highlighted={jump?.id === entry.id}
                          onOpenInStack={onOpenInStack}
                        />
                        {entry.hidden && (
                          <CapControl id={entry.id} depth={depth} hidden={entry.hidden} />
                        )}
                      </Fragment>
                    );
                  })}
                </div>
              )}
            </section>
          );
        })}
      </div>
    </div>
  );
}
