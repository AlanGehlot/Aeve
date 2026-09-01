// markdown.js — a compact renderer for assistant replies. Covers the pieces a
// coding agent actually emits: fenced code, inline code, headings, emphasis,
// links, lists, quotes, tables, rules. Everything is escaped first; only our
// own tags are reinjected, so model output cannot smuggle HTML into the DOM.
import { esc } from "./store.js";

export function md(text) {
  if (!text) return "";
  const fences = [];
  let t = String(text).replace(/\r\n/g, "\n");

  // pull code fences out before any other processing
  t = t.replace(/```([\w+-]*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    fences.push(`<pre><code${lang ? ` data-lang="${esc(lang)}"` : ""}>${esc(code.replace(/\n$/, ""))}</code></pre>`);
    return "\n\n\uE000" + (fences.length - 1) + "\uE001\n\n";
  });

  t = esc(t);

  // inline code
  t = t.replace(/`([^`\n]+)`/g, (_, c) => `<code>${c}</code>`);
  // headings
  t = t.replace(/^####\s+(.+)$/gm, "<h4>$1</h4>")
       .replace(/^###\s+(.+)$/gm, "<h3>$1</h3>")
       .replace(/^##\s+(.+)$/gm, "<h2>$1</h2>")
       .replace(/^#\s+(.+)$/gm, "<h1>$1</h1>");
  // horizontal rule
  t = t.replace(/^\s*(?:---+|\*\*\*+)\s*$/gm, "<hr>");
  // bold / italic (bold first)
  t = t.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
       .replace(/(^|[\s(])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  // links — http(s) only
  t = t.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
                '<a href="$2" target="_blank" rel="noopener">$1</a>');
  // blockquotes
  t = t.replace(/(^&gt;\s?.*$(\n^&gt;\s?.*$)*)/gm, (m) =>
    `<blockquote>${m.replace(/^&gt;\s?/gm, "")}</blockquote>`);

  // tables
  t = t.replace(/(^\|.+\|\s*$\n^\|[\s:|-]+\|\s*$(\n^\|.+\|\s*$)*)/gm, (block) => {
    const rows = block.trim().split("\n").map(r => r.trim());
    const cells = (r) => r.replace(/^\||\|$/g, "").split("|").map(c => c.trim());
    const head = cells(rows[0]);
    const body = rows.slice(2).map(cells);
    return `<table><thead><tr>${head.map(h => `<th>${h}</th>`).join("")}</tr></thead>` +
      `<tbody>${body.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
  });

  // lists (grouped runs of - / * / 1. lines)
  t = t.replace(/((?:^[ \t]*(?:[-*]|\d+\.)\s+.+$\n?)+)/gm, (block) => {
    const ordered = /^\s*\d+\./.test(block);
    const items = block.trimEnd().split("\n")
      .map(l => l.replace(/^[ \t]*(?:[-*]|\d+\.)\s+/, ""))
      .map(l => `<li>${l}</li>`).join("");
    return `<${ordered ? "ol" : "ul"}>${items}</${ordered ? "ol" : "ul"}>\n`;
  });

  // paragraphs: split on blank lines; leave block-level chunks alone
  t = t.split(/\n{2,}/).map(chunk => {
    const c = chunk.trim();
    if (!c) return "";
    if (/^<(h\d|ul|ol|pre|blockquote|table|hr)/.test(c) || /^\uE000\d+\uE001$/.test(c)) return c;
    return `<p>${c.replace(/\n/g, "<br>")}</p>`;
  }).join("\n");

  // restore fences
  t = t.replace(/\uE000(\d+)\uE001/g, (_, i) => fences[+i]);
  return `<div class="md">${t}</div>`;
}
