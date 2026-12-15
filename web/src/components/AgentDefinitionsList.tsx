// Every kind of autonomous agent: what it does, what it may use, what starts
// it, its model and (collapsed) the instruction text it is given. The list
// comes from the server's single registry (`autonomous_agents.definitions`).
import { useEffect, useState } from "react";
import { fetchAgentDefinitions } from "../api/client";
import type { AgentCaps, AgentDefinition } from "../api/generated";
import { Markdown } from "./runChat/Markdown";

const STARTED_BY: Record<AgentDefinition["started_by"], string> = {
  automatic: "Automatic",
  on_demand: "On demand",
  daily: "Daily",
};

function tools(definition: AgentDefinition): string {
  const allowed =
    definition.tools_allowed === null
      ? "any tool not disallowed"
      : definition.tools_allowed.length === 0
        ? "no tools"
        : definition.tools_allowed.join(", ");
  const disallowed =
    definition.tools_disallowed.length > 0
      ? `; disallowed: ${definition.tools_disallowed.join(", ")}`
      : "";
  return `${allowed}${disallowed}`;
}

function capsText(caps: AgentCaps): string {
  const parts = [`$${caps.usd.toFixed(2)}`];
  if (caps.turns !== null) {
    parts.push(`${caps.turns} ${caps.turns === 1 ? "turn" : "turns"}`);
  }
  if (caps.timeout_seconds !== null) {
    const seconds = caps.timeout_seconds;
    parts.push(
      seconds % 60 !== 0
        ? `${seconds} seconds`
        : `${seconds / 60} ${seconds === 60 ? "minute" : "minutes"}`,
    );
  }
  if (caps.usd_per_day !== null) {
    parts.push(`$${caps.usd_per_day.toFixed(2)} per day in all`);
  }
  return parts.join(", ");
}

function Definition({ definition }: { definition: AgentDefinition }) {
  return (
    <div className="card agent-definition" data-agent={definition.id}>
      <div className="agent-definition-head">
        <strong>{definition.name}</strong>
        <code>{definition.id}</code>
        <span className="pill tone-gray">
          {STARTED_BY[definition.started_by]}
        </span>
        <span className="pill tone-gray">
          {definition.read_only ? "Read-only" : "Can change files"}
        </span>
      </div>
      <p className="agents-description">{definition.description}</p>
      <dl className="agent-definition-facts">
        <dt>Started</dt>
        <dd>{definition.started_text}</dd>
        <dt>May use</dt>
        <dd>{tools(definition)}</dd>
        <dt>Model</dt>
        <dd>{definition.model}</dd>
        <dt>One run</dt>
        <dd>{capsText(definition.caps)}</dd>
        {definition.later_turn_caps !== null && (
          <>
            <dt>Each later turn</dt>
            <dd>{capsText(definition.later_turn_caps)}</dd>
          </>
        )}
      </dl>
      {definition.instructions !== null ? (
        <details className="agent-definition-instructions">
          <summary>Instructions</summary>
          <Markdown text={definition.instructions} />
        </details>
      ) : (
        definition.instructions_note !== null && (
          <p className="agents-description">{`Instructions: ${definition.instructions_note}`}</p>
        )
      )}
    </div>
  );
}

export function AgentDefinitionsList() {
  const [definitions, setDefinitions] = useState<AgentDefinition[] | null>(
    null,
  );
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    fetchAgentDefinitions()
      .then((loaded) => setDefinitions(loaded.definitions))
      .catch((failure: unknown) =>
        setError(failure instanceof Error ? failure.message : String(failure)),
      );
  }, []);
  return (
    <section className="agents-section" aria-label="Agent definitions">
      <h2>All agents</h2>
      {error !== null ? (
        <p className="agents-empty error">{`Could not load the agent definitions: ${error}`}</p>
      ) : definitions === null ? (
        <p className="agents-empty">Loading the agent definitions…</p>
      ) : (
        <div className="agents-cards">
          {definitions.map((definition) => (
            <Definition key={definition.id} definition={definition} />
          ))}
        </div>
      )}
    </section>
  );
}
