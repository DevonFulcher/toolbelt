import { describe, expect, test } from "vitest";
import type { BranchClaim, ClaimHolder, Link } from "../api/generated";
import { sessionLink } from "./claimSession";

const link = (href: string): Link => ({ label: "Open session", href });
const holder = (kind: ClaimHolder["kind"], state: ClaimHolder["state"], href: string | null): ClaimHolder =>
  ({ holder: `${kind}-${state}`, kind, state, link: href ? link(href) : null }) as ClaimHolder;
const claim = (...holders: ClaimHolder[]): BranchClaim => ({ holders });

describe("sessionLink", () => {
  test("has no link when nothing holds the branch", () => {
    expect(sessionLink(claim())).toBeNull();
  });

  test("uses the live agent's session", () => {
    expect(sessionLink(claim(holder("agent", "working", "claude://live")))).toEqual(link("claude://live"));
  });

  test("takes a working holder before an idle or blocked one", () => {
    const holders = claim(
      holder("agent", "idle", "claude://idle"),
      holder("agent", "blocked", "claude://blocked"),
      holder("agent", "working", "claude://working"),
    );
    expect(sessionLink(holders)).toEqual(link("claude://working"));
  });

  test("ignores holders that are not agents or have no session", () => {
    const holders = claim(holder("human", "working", "claude://human"), holder("agent", "working", null));
    expect(sessionLink(holders)).toBeNull();
  });
});
