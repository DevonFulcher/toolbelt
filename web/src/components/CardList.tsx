import { Fragment, useMemo } from "react";
import { railGuides, stackedLayout } from "../logic/layout";
import type { Row } from "../logic/rows";
import { useApp, useAppStore } from "../store/StoreContext";
import { Card, Stub } from "./Card";
import { CapControl } from "./CapControl";

/**
 * The stacked view: one section per repo, indented by stack depth with rails
 * to the parents; a branch the filters leave out is a slim stub in place.
 * Sections are collapsible with sticky headers.
 */
export function CardList({ rows }: { rows: Row[] }) {
  const store = useAppStore();
  const view = useApp((s) => s.view);
  const collapsed = useApp((s) => s.collapsed);
  const folded = useApp((s) => s.folded);
  const sections = useMemo(() => stackedLayout(rows, view, new Set(folded)), [rows, view, folded]);

  return (
    <div className="cards-wrap" id="cards-wrap">
      <div className="cards cards-stacked" id="cards">
        {sections.map((section) => {
          const isCollapsed = collapsed.includes(section.key);
          const guides = railGuides(section.entries);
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
                    const rails = guides[index];
                    const depth = entry.depth;
                    if (entry.context || entry.folded) {
                      return (
                        <Stub
                          key={`stub:${entry.id}`}
                          id={entry.id}
                          depth={depth}
                          rails={rails}
                          folded={!entry.context}
                        />
                      );
                    }
                    return (
                      <Fragment key={entry.id}>
                        <Card
                          id={entry.id}
                          depth={depth}
                          rails={rails}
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
