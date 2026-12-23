import { Fragment, type ReactNode } from "react";


/**
 * The coach writes for Telegram's Markdown: *bold*, _italic_, `code` and
 * plain line breaks. Drawn as React elements, never as HTML, so nothing in
 * a message can become markup.
 */
export function Rich({ text }: { text: string }): ReactNode {
  return text.split("\n").map((line, i, all) => (
    <Fragment key={i}>
      {inline(line)}
      {i < all.length - 1 && <br />}
    </Fragment>
  ));
}

const INLINE = /(\*[^*\n]+\*|_[^_\n]+_|`[^`\n]+`)/g;

function inline(line: string): ReactNode[] {
  return line.split(INLINE).map((part, i) => {
    if (part.length > 2 && part.startsWith("*") && part.endsWith("*")) return <b key={i}>{part.slice(1, -1)}</b>;
    if (part.length > 2 && part.startsWith("_") && part.endsWith("_")) return <i key={i}>{part.slice(1, -1)}</i>;
    if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) return <code key={i}>{part.slice(1, -1)}</code>;
    return part;
  });
}
