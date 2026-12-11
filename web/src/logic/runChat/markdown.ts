// A small Markdown parser for the agent's messages: headings, paragraphs,
// lists, quotes, tables, fenced code, inline code, bold, italics and links. It
// produces a tree that React renders as elements, so no text is ever inserted
// as HTML; a link is kept only when it is http(s) or mailto.

export type Inline =
  | { t: "text"; v: string }
  | { t: "code"; v: string }
  | { t: "strong"; c: Inline[] }
  | { t: "em"; c: Inline[] }
  | { t: "link"; href: string; c: Inline[] };

export type Block =
  | { t: "p"; c: Inline[] }
  | { t: "h"; level: number; c: Inline[] }
  | { t: "code"; lang: string; v: string }
  | { t: "list"; ordered: boolean; start: number; items: { depth: number; c: Inline[] }[] }
  | { t: "quote"; c: Block[] }
  | { t: "table"; head: Inline[][]; rows: Inline[][][] }
  | { t: "hr" };

export const safeHref = (href: string): string | null => (/^(https?:\/\/|mailto:)/i.test(href.trim()) ? href.trim() : null);

const INLINE = /(`+)([\s\S]*?[^`])\1(?!`)|\*\*([\s\S]+?)\*\*|(?<![\w*])\*([^*\s][^*]*?)\*(?![\w*])|(?<![\w])_([^_\s][^_]*?)_(?![\w])|\[([^\]]+)\]\(([^)\s]+)\)|(https?:\/\/[^\s<>)\]]+[^\s<>)\].,;:!?'"])/;

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  let rest = text;
  while (rest !== "") {
    const match = INLINE.exec(rest);
    if (match === null) {
      out.push({ t: "text", v: rest });
      break;
    }
    if (match.index > 0) out.push({ t: "text", v: rest.slice(0, match.index) });
    if (match[2] !== undefined) out.push({ t: "code", v: match[2].replace(/^ (.*) $/, "$1") });
    else if (match[3] !== undefined) out.push({ t: "strong", c: parseInline(match[3]) });
    else if (match[4] !== undefined) out.push({ t: "em", c: parseInline(match[4]) });
    else if (match[5] !== undefined) out.push({ t: "em", c: parseInline(match[5]) });
    else if (match[6] !== undefined) {
      const href = safeHref(match[7]);
      // An unsafe link keeps its text, not its target.
      if (href === null) out.push(...parseInline(match[6]));
      else out.push({ t: "link", href, c: parseInline(match[6]) });
    } else if (match[8] !== undefined) out.push({ t: "link", href: match[8], c: [{ t: "text", v: match[8] }] });
    rest = rest.slice(match.index + match[0].length);
  }
  return out;
}

const FENCE = /^\s*(`{3,}|~{3,})\s*([\w+#.-]*)/;
const HEADING = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
const BULLET = /^(\s*)([-*+])\s+(.*)$/;
const NUMBERED = /^(\s*)(\d+)[.)]\s+(.*)$/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const TABLE_SEPARATOR = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

const cells = (line: string): string[] => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());

export function parseMarkdown(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.trim() === "") {
      i += 1;
      continue;
    }
    const fence = FENCE.exec(line);
    if (fence) {
      const marker = fence[1];
      const body: string[] = [];
      i += 1;
      // An unclosed fence (a message still streaming, or cut off) runs to the end.
      while (i < lines.length && !lines[i].trim().startsWith(marker)) body.push(lines[i++]);
      i += 1;
      blocks.push({ t: "code", lang: fence[2], v: body.join("\n") });
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ t: "h", level: heading[1].length, c: parseInline(heading[2]) });
      i += 1;
      continue;
    }
    if (RULE.test(line)) {
      blocks.push({ t: "hr" });
      i += 1;
      continue;
    }
    if (line.startsWith(">")) {
      const quoted: string[] = [];
      while (i < lines.length && lines[i].startsWith(">")) quoted.push(lines[i++].replace(/^>\s?/, ""));
      blocks.push({ t: "quote", c: parseMarkdown(quoted.join("\n")) });
      continue;
    }
    if (line.includes("|") && i + 1 < lines.length && TABLE_SEPARATOR.test(lines[i + 1]) && lines[i + 1].includes("-")) {
      const head = cells(line).map(parseInline);
      i += 2;
      const rows: Inline[][][] = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim() !== "") rows.push(cells(lines[i++]).map(parseInline));
      blocks.push({ t: "table", head, rows });
      continue;
    }
    const first = BULLET.exec(line) ?? NUMBERED.exec(line);
    if (first) {
      const ordered = NUMBERED.test(line) && !BULLET.test(line);
      const items: { depth: number; c: Inline[] }[] = [];
      const start = ordered ? Number(NUMBERED.exec(line)?.[2]) : 1;
      while (i < lines.length) {
        const m = ordered ? NUMBERED.exec(lines[i]) : BULLET.exec(lines[i]);
        if (m) {
          items.push({ depth: Math.min(Math.floor(m[1].length / 2), 4), c: parseInline(m[3]) });
          i += 1;
        } else if (lines[i].trim() !== "" && /^\s{2,}\S/.test(lines[i]) && items.length > 0) {
          // A wrapped line of the previous item.
          const last = items[items.length - 1];
          last.c = [...last.c, { t: "text", v: ` ${lines[i].trim()}` }];
          i += 1;
        } else break;
      }
      blocks.push({ t: "list", ordered, start, items });
      continue;
    }
    // A paragraph runs to a blank line or the start of another block.
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !FENCE.test(lines[i]) &&
      !HEADING.test(lines[i]) &&
      !lines[i].startsWith(">") &&
      !(para.length > 0 && (BULLET.test(lines[i]) || NUMBERED.test(lines[i])))
    ) {
      para.push(lines[i++]);
    }
    blocks.push({ t: "p", c: parseInline(para.join("\n")) });
  }
  return blocks;
}
