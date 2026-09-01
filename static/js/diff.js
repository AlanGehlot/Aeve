// diff.js — line diffs for tool cards.
//
// A "Wrote main.py" card used to render the entire new file as one green block.
// For a 468-line file that is a wall of text the user has to scroll past to
// reach the next step, and it hides the only thing they actually want to know:
// what changed. This produces the -/+ view instead, with counts, truncated to
// something readable and expandable when it is not.
//
// Deliberately not a full Myers implementation. Common prefix/suffix trimming
// handles the shape of a real edit (a few lines changed in the middle of a
// file) almost perfectly, and the LCS pass covers the rest. Above the size
// guard it degrades to a block diff rather than locking the UI on an O(n²)
// table — a slightly coarser diff is a much better outcome than a frozen tab.
import { esc } from "./store.js";

const LCS_LIMIT = 400;          // lines per side before we stop being clever

export function splitLines(text) {
  const s = String(text ?? "");
  if (!s) return [];
  return s.replace(/\r\n/g, "\n").replace(/\n$/, "").split("\n");
}

/**
 * @returns {Array<{type:'ctx'|'add'|'del', text:string}>}
 */
export function lineDiff(oldText, newText) {
  const a = splitLines(oldText), b = splitLines(newText);

  // common prefix / suffix — the cheap win, and the common case
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length, endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }

  const head = a.slice(0, start).map(text => ({ type: "ctx", text }));
  const tail = a.slice(endA).map(text => ({ type: "ctx", text }));
  const midA = a.slice(start, endA), midB = b.slice(start, endB);

  let mid;
  if (!midA.length) mid = midB.map(text => ({ type: "add", text }));
  else if (!midB.length) mid = midA.map(text => ({ type: "del", text }));
  else if (midA.length > LCS_LIMIT || midB.length > LCS_LIMIT) {
    mid = midA.map(text => ({ type: "del", text }))
      .concat(midB.map(text => ({ type: "add", text })));
  } else {
    mid = lcsDiff(midA, midB);
  }
  return head.concat(mid, tail);
}

function lcsDiff(a, b) {
  const n = a.length, m = b.length;
  // table[i][j] = length of the LCS of a[i:] and b[j:]
  const table = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      table[i][j] = a[i] === b[j]
        ? table[i + 1][j + 1] + 1
        : Math.max(table[i + 1][j], table[i][j + 1]);
    }
  }
  const out = [];
  let i = 0, j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { out.push({ type: "ctx", text: a[i] }); i++; j++; }
    else if (table[i + 1][j] >= table[i][j + 1]) { out.push({ type: "del", text: a[i] }); i++; }
    else { out.push({ type: "add", text: b[j] }); j++; }
  }
  while (i < n) out.push({ type: "del", text: a[i++] });
  while (j < m) out.push({ type: "add", text: b[j++] });
  return out;
}

export function counts(rows) {
  let add = 0, del = 0;
  for (const r of rows) { if (r.type === "add") add++; else if (r.type === "del") del++; }
  return { add, del };
}

/**
 * Drop runs of unchanged lines, keeping `pad` lines of context around each
 * change — the reason to show context at all is orientation, and twenty
 * identical lines orient nobody.
 */
export function collapseContext(rows, pad = 2) {
  const keep = new Array(rows.length).fill(false);
  rows.forEach((r, i) => {
    if (r.type === "ctx") return;
    for (let k = Math.max(0, i - pad); k <= Math.min(rows.length - 1, i + pad); k++) keep[k] = true;
  });
  const out = [];
  let skipped = 0;
  rows.forEach((r, i) => {
    if (keep[i]) {
      if (skipped) { out.push({ type: "gap", text: `${skipped} unchanged line${skipped === 1 ? "" : "s"}` }); skipped = 0; }
      out.push(r);
    } else skipped++;
  });
  if (skipped) out.push({ type: "gap", text: `${skipped} unchanged line${skipped === 1 ? "" : "s"}` });
  return out;
}

const SIGN = { add: "+", del: "-", ctx: " ", gap: "" };

//: Ceiling on rows put in the DOM per card, expanded or not. Hiding 456 rows
//: behind `hidden` still builds 456 elements, and a timeline with twenty such
//: cards is the same "one file buried the page" problem in DOM form. Past this
//: the card stops pretending to be a review surface and points at the file.
const HARD_CAP = 200;

const row = (r) =>
  r.type === "gap"
    ? `<div class="dl gap">⋯ ${esc(r.text)}</div>`
    : `<div class="dl ${r.type}"><span class="sg">${SIGN[r.type]}</span>${esc(r.text) || "&nbsp;"}</div>`;

export function renderRows(rows, { maxLines = 14 } = {}) {
  const body = rows.slice(0, maxLines).map(row).join("");
  const hidden = rows.length - Math.min(rows.length, maxLines);
  if (hidden <= 0) return `<div class="dl-body">${body}</div>`;

  const tail = rows.slice(maxLines, maxLines + HARD_CAP);
  const dropped = hidden - tail.length;
  const label = `${hidden} more line${hidden === 1 ? "" : "s"}`;
  return `<div class="dl-body">${body}` +
    `<button class="dl-more" data-more data-label="${label}">${label}</button>` +
    `<div class="dl-rest" hidden>${tail.map(row).join("")}` +
    (dropped > 0
      ? `<div class="dl gap">⋯ ${dropped} further line${dropped === 1 ? "" : "s"} not shown — open the file to see them</div>`
      : "") +
    `</div></div>`;
}

export function statLine(add, del, file = "") {
  return `<div class="dl-stat">
      ${file ? `<span class="dl-file">${esc(file)}</span>` : ""}
      ${add ? `<span class="dl-add">+${add}</span>` : ""}
      ${del ? `<span class="dl-del">-${del}</span>` : ""}
      ${!add && !del ? `<span class="dl-none">no changes</span>` : ""}
    </div>`;
}

/** Full card for an edit where both sides are known. */
export function renderDiff(oldText, newText, { file = "", maxLines = 14, pad = 2 } = {}) {
  const rows = lineDiff(oldText, newText);
  const { add, del } = counts(rows);
  return `<div class="dl-card">${statLine(add, del, file)}${
    renderRows(collapseContext(rows, pad), { maxLines })}</div>`;
}

/** Card for a NEW file: every line is an addition, so only the count and a
 *  readable head are useful — nobody reads 468 green lines in a tool card. */
export function renderAdditions(text, { file = "", maxLines = 12 } = {}) {
  const rows = splitLines(text).map(t => ({ type: "add", text: t }));
  return `<div class="dl-card">${statLine(rows.length, 0, file)}${
    renderRows(rows, { maxLines })}</div>`;
}

/** Wire the "N more lines" expanders inside a container. */
export function bindExpanders(root) {
  root.querySelectorAll("[data-more]").forEach(btn => {
    if (btn.dataset.bound) return;
    btn.dataset.bound = "1";
    btn.onclick = () => {
      const rest = btn.nextElementSibling;
      if (!rest) return;
      rest.hidden = !rest.hidden;
      btn.textContent = rest.hidden ? btn.dataset.label : "Show less";
    };
  });
}
