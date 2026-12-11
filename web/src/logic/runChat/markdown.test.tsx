import { render } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import { Markdown } from "../../components/runChat/Markdown";
import { parseInline, parseMarkdown, safeHref } from "./markdown";

describe("parseMarkdown", () => {
  test("headings, paragraphs, lists, quotes and rules", () => {
    const blocks = parseMarkdown("# Title\n\nSome *text* and `code`.\n\n- a\n- b\n\n1. one\n2. two\n\n> quoted\n\n---");
    expect(blocks.map((b) => b.t)).toEqual(["h", "p", "list", "list", "quote", "hr"]);
    const list = blocks[3];
    expect(list.t === "list" && list.ordered).toBe(true);
  });

  test("a fenced block keeps its text and language, and an unclosed one runs to the end", () => {
    const [closed] = parseMarkdown("```py\nprint(1)\n```");
    expect(closed).toEqual({ t: "code", lang: "py", v: "print(1)" });
    const [open] = parseMarkdown("```\nstill going\nmore");
    expect(open).toEqual({ t: "code", lang: "", v: "still going\nmore" });
  });

  test("a table", () => {
    const [table] = parseMarkdown("| a | b |\n|---|---|\n| 1 | 2 |");
    expect(table.t === "table" && table.rows).toHaveLength(1);
  });

  test("inline: bold, italics, links, bare urls", () => {
    expect(parseInline("**b** and _i_ and [x](https://a.test) and https://b.test.").map((n) => n.t)).toEqual(["strong", "text", "em", "text", "link", "text", "link", "text"]);
  });
});

describe("safety", () => {
  test("only http(s) and mailto links are kept", () => {
    expect(safeHref("javascript:alert(1)")).toBeNull();
    expect(safeHref("data:text/html,x")).toBeNull();
    expect(safeHref("https://a.test")).toBe("https://a.test");
  });

  test("HTML in a message is shown as text, never inserted", () => {
    const { container } = render(<Markdown text={'<script>window.hacked = 1</script> <img src=x onerror="window.hacked = 2"> [bad](javascript:window.hacked=3) **<b>x</b>**\n\n```\n<div id="in-code"></div>\n```'} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("#in-code")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(container.textContent).toContain("<script>window.hacked = 1</script>");
    expect(container.textContent).toContain("<div id=\"in-code\"></div>");
    expect((window as unknown as { hacked?: number }).hacked).toBeUndefined();
  });

  test("links open in a new tab without an opener", () => {
    const { container } = render(<Markdown text="[x](https://a.test)" />);
    const a = container.querySelector("a");
    expect(a?.getAttribute("rel")).toBe("noopener noreferrer");
    expect(a?.getAttribute("target")).toBe("_blank");
  });
});
