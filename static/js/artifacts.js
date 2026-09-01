// artifacts.js — rendering for plan / walkthrough documents.
//
// Built ON TOP of md() rather than replacing it: the base renderer already
// escapes everything and handles fences, tables and lists, and a second
// independent renderer would be a second place for an escaping bug to live.
// This adds only what a plan document needs that chat prose does not —
// callouts, diagram blocks, clickable local file links, and the [NEW]/[MODIFY]/
// [DELETE] change tags.
import { md } from "./markdown.js";
import { esc } from "./store.js";

const ALERTS = {
  NOTE:      { cls: "note",      label: "Note" },
  TIP:       { cls: "tip",       label: "Tip" },
  IMPORTANT: { cls: "important", label: "Important" },
  WARNING:   { cls: "warning",   label: "Warning" },
  CAUTION:   { cls: "caution",   label: "Caution" },
};

// GitHub-style callouts. Rewritten to a marker BEFORE md() runs, because md()
// turns "> ..." into a <blockquote> and the type would be lost inside it.
function extractAlerts(text, sink) {
  return text.replace(
    /(^>\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$\n(?:^>.*$\n?)*)/gim,
    (block) => {
      const type = block.match(/\[!(\w+)\]/)[1].toUpperCase();
      const body = block.replace(/^>\s*\[!\w+\]\s*$\n?/im, "")
                        .replace(/^>\s?/gm, "").trim();
      sink.push({ type, body });
      // Private-use sentinels, not bare digits: a plain number
      // placeholder would collide with every "3" in the plan.
      return `\n\n${sink.length - 1}\n\n`;
    });
}

// Mermaid is rendered only if a vendored copy is present. Aeve's whole pitch is
// that client code never leaves the building, so pulling a renderer off a CDN
// at runtime is not an option here; without the local library the source is
// shown in a labelled block, which is still readable and still honest about
// what it is.
function diagramBlock(code) {
  const has = typeof window !== "undefined" && window.mermaid;
  return `<figure class="art-diagram${has ? " live" : ""}">
      <figcaption>diagram</figcaption>
      <pre class="mermaid">${esc(code.trim())}</pre>
    </figure>`;
}

function extractDiagrams(text, sink) {
  return text.replace(/```mermaid\n([\s\S]*?)```/g, (_, code) => {
    sink.push(code);
    return `\n\n${sink.length - 1}\n\n`;
  });
}

// [MODIFY] path — why  ->  a tagged row. Done after md() on the rendered HTML
// so the path text has already been escaped exactly once.
function tagChanges(html) {
  return html.replace(/<li>\s*\[(NEW|MODIFY|DELETE)\]\s*/g,
    (_, tag) => `<li class="chg ${tag.toLowerCase()}"><span class="chg-tag">${tag}</span> `);
}

// file:/// links are safe to activate: they point at the user's own disk, and
// the desktop shell opens them. http(s) links md() has already handled.
function localFileLinks(html) {
  return html.replace(/\[([^\]\n]+)\]\(file:\/\/\/([^\s)]+)\)/g,
    (_, label, path) =>
      `<a class="file-link" href="file:///${path}" data-path="${path}" title="${path}">${label}</a>`);
}

export function renderArtifact(text) {
  const alerts = [], diagrams = [];
  let t = String(text || "");
  t = extractAlerts(t, alerts);
  t = extractDiagrams(t, diagrams);

  let html = md(t);
  html = tagChanges(html);
  html = localFileLinks(html);

  html = html.replace(/(\d+)/g, (_, i) => {
    const a = alerts[+i], meta = ALERTS[a.type] || ALERTS.NOTE;
    return `<div class="art-alert ${meta.cls}">
        <div class="art-alert-h">${meta.label}</div>
        <div class="art-alert-b">${md(a.body)}</div>
      </div>`;
  });
  html = html.replace(/(\d+)/g, (_, i) => diagramBlock(diagrams[+i]));

  // md() wrapped each lone marker in <p>…</p>; strip those wrappers so the
  // callout/diagram is a block element rather than a block inside a paragraph.
  html = html.replace(/<p>\s*(<div class="art-alert[\s\S]*?<\/div>\s*<\/div>)\s*<\/p>/g, "$1")
             .replace(/<p>\s*(<figure class="art-diagram[\s\S]*?<\/figure>)\s*<\/p>/g, "$1");
  return `<div class="artifact">${html}</div>`;
}

//: Status chip shown next to a plan's title.
export function statusChip(status) {
  const map = {
    pending:  ["pending",  "Awaiting your decision"],
    approved: ["approved", "Approved"],
    rejected: ["rejected", "Rejected"],
    changes:  ["changes",  "Changes requested"],
  };
  const [cls, label] = map[status] || map.pending;
  return `<span class="art-chip ${cls}">${label}</span>`;
}
