// Renders the agent's Markdown as React elements (never as HTML).
import { memo, type ReactNode } from "react";
import { parseMarkdown, type Block, type Inline } from "../../logic/runChat/markdown";
import { CopyButton } from "../CopyButton";

function Inlines({ nodes }: { nodes: Inline[] }): ReactNode {
  return nodes.map((node, i) => {
    switch (node.t) {
      case "text":
        return node.v;
      case "code":
        return <code key={i}>{node.v}</code>;
      case "strong":
        return (
          <strong key={i}>
            <Inlines nodes={node.c} />
          </strong>
        );
      case "em":
        return (
          <em key={i}>
            <Inlines nodes={node.c} />
          </em>
        );
      case "link":
        return (
          <a key={i} href={node.href} target="_blank" rel="noopener noreferrer">
            <Inlines nodes={node.c} />
          </a>
        );
    }
  });
}

function BlockView({ block }: { block: Block }) {
  switch (block.t) {
    case "p":
      return (
        <p>
          <Inlines nodes={block.c} />
        </p>
      );
    case "h": {
      const Tag = `h${Math.min(block.level + 2, 6)}` as "h3" | "h4" | "h5" | "h6";
      return (
        <Tag>
          <Inlines nodes={block.c} />
        </Tag>
      );
    }
    case "code":
      return (
        <div className="md-code">
          <div className="md-code-bar">
            <span>{block.lang}</span>
            <CopyButton text={block.v} what="code" />
          </div>
          <pre>
            <code>{block.v}</code>
          </pre>
        </div>
      );
    case "list": {
      const Tag = block.ordered ? "ol" : "ul";
      return (
        <Tag start={block.ordered ? block.start : undefined}>
          {block.items.map((item, i) => (
            <li key={i} style={item.depth ? { marginLeft: `${item.depth * 1.25}rem` } : undefined}>
              <Inlines nodes={item.c} />
            </li>
          ))}
        </Tag>
      );
    }
    case "quote":
      return (
        <blockquote>
          {block.c.map((inner, i) => (
            <BlockView key={i} block={inner} />
          ))}
        </blockquote>
      );
    case "table":
      return (
        <div className="md-table">
          <table>
            <thead>
              <tr>
                {block.head.map((cell, i) => (
                  <th key={i}>
                    <Inlines nodes={cell} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, r) => (
                <tr key={r}>
                  {row.map((cell, i) => (
                    <td key={i}>
                      <Inlines nodes={cell} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "hr":
      return <hr />;
  }
}

export const Markdown = memo(function Markdown({ text }: { text: string }) {
  return (
    <div className="md">
      {parseMarkdown(text).map((block, i) => (
        <BlockView key={i} block={block} />
      ))}
    </div>
  );
});
