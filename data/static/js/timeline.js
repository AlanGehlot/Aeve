// timeline.js — turns the agent's event stream into VS-Code-style activity
// cards: "Analyzed file.py #L1-93", collapsible terminal output, mini diffs,
// "Thought for 7s" expanders, question cards. Used both for the live task
// (incremental appends) and for replaying saved conversations.
import { icon } from "./icons.js";
import { esc } from "./store.js";
import { md } from "./markdown.js";
import { renderDiff, renderAdditions, bindExpanders } from "./diff.js";

const base = (p) => String(p || "").replace(/\\/g, "/").split("/").filter(Boolean).pop() || p || "";
const firstLine = (s, n = 64) => {
  const l = String(s || "").trim().split("\n")[0];
  return l.length > n ? l.slice(0, n - 1) + "…" : l;
};
const secs = (ms) => ms >= 9500 ? `${Math.round(ms / 1000)}s` : `${(ms / 1000).toFixed(0)}s`;
const parseTs = (t) => { const v = Date.parse(t); return Number.isFinite(v) ? v : null; };

// ---- per-tool presentation --------------------------------------------------
export const TOOL_META = {
  read:          { ic: "file",      verb: "Analyzed",  label: a => base(a.path),
                   range: a => a.offset != null ? `#L${a.offset}${a.limit ? "-" + (Number(a.offset) + Number(a.limit) - 1) : ""}` : "" },
  aeve_read:     { ic: "symbol",    verb: "Analyzed",  label: a => base(a.file),
                   range: a => a.marker ? `· ${a.marker}` : "" },
  notebook_read: { ic: "book",      verb: "Read",      label: a => base(a.path) },
  find_symbol:   { ic: "search",    verb: "Looked up", label: a => `“${a.query}”` },
  grep:          { ic: "search",    verb: "Searched",  label: a => `/${a.pattern}/`,
                   range: a => a.include ? `in ${a.include}` : "" },
  glob:          { ic: "search",    verb: "Globbed",   label: a => a.pattern },
  ls:            { ic: "folder",    verb: "Listed",    label: a => a.path || "." },
  bash:          { ic: "terminal",  verb: "",          label: a => firstLine(a.command), mono: true, terminal: true },
  bash_background:{ ic: "terminal", verb: "Started",   label: a => firstLine(a.command), mono: true, terminal: true },
  bash_output:   { ic: "terminal",  verb: "Job output",label: a => a.job_id || "all jobs", terminal: true },
  bash_kill:     { ic: "terminal",  verb: "Stopped job", label: a => a.job_id || "" },
  aeve_edit:     { ic: "edit",      verb: "Edited",    label: a => base(a.file), edit: true,
                   range: a => a.batches?.length ? `batch ${a.batches.join(", ")}` : "" },
  multi_edit:    { ic: "edit",      verb: "Edited",    label: a => `${(a.edits || []).length} files together`, edit: true,
                   range: a => (a.edits || []).slice(0, 3).map(e => base(e.file)).join(", ") + ((a.edits || []).length > 3 ? "…" : "") },
  list_checkpoints:   { ic: "clock",  verb: "Listed",   label: () => "checkpoints" },
  restore_checkpoint: { ic: "undo",   verb: "Restored", label: a => `checkpoint ${String(a.checkpoint_id || "").slice(0, 10)}`, edit: true, danger: true },
  patch:         { ic: "edit",      verb: "Patched",   label: a => base(a.file_path), edit: true },
  write_file:    { ic: "filePlus",  verb: "Wrote",     edit: true,
                   label: a => a.files?.length ? `${a.files.length} files` : base(a.file),
                   range: a => a.files?.length ? a.files.slice(0, 3).map(f => base(f.file)).join(", ") + (a.files.length > 3 ? "…" : "") : "" },
  make_dir:      { ic: "folderPlus",verb: "Created",   label: a => (a.path || "") + "/" },
  move_path:     { ic: "move",      verb: "Moved",     label: a => `${a.src} → ${a.dst}`, edit: true },
  delete_path:   { ic: "trash",     verb: "Deleted",   label: a => a.path, edit: true, danger: true },
  check_syntax:  { ic: "check",     verb: "Checked",   label: a => base(a.file_path) },
  fetch_memory:  { ic: "memory",    verb: "Recalled",  label: a => `memory #${a.entry_id}` },
  agent:         { ic: "bot",       verb: "Subagent",  label: a => firstLine(a.prompt, 56) },
  ask_user:      { ic: "question",  verb: "Asked",     label: a => firstLine(a.question, 56) },
};
const DEFAULT_META = { ic: "tool", verb: "Ran", label: (a, name) => name };

//: tools whose success suggests the working tree changed
export const EDIT_TOOLS = new Set(Object.keys(TOOL_META).filter(k => TOOL_META[k].edit));

// ---- event stream -> item list ---------------------------------------------
export function createTimeline() {
  return { items: [], openByTool: new Map(), lastBash: null };
}

export function ingest(tl, ev) {
  const { type, payload = {} } = ev;
  const ts = parseTs(ev.timestamp) ?? Date.now();

  // Token-by-token assistant text, streamed while the model is generating.
  // Rendered as a live "Writing…" block; the SAME text arrives afterwards as
  // a normal AGENT_THINKING (or the final reply), which absorbs the stream
  // item below so nothing renders twice.
  if (type === "ASSISTANT_DELTA") {
    const last = tl.items[tl.items.length - 1];
    if (last && last.kind === "stream" && !last.closed && !payload.start) {
      last.text = (last.text + (payload.text || "")).slice(-24000);
      last.t1 = ts; last.dirty = true; return last;
    }
    if (last && last.kind === "stream" && !last.closed) last.closed = true;
    const item = { kind: "stream", text: payload.text || "", t0: ts, t1: ts,
                   closed: false };
    tl.items.push(item); return item;
  }
  if (type === "ASSISTANT_STREAM_END") {
    for (let i = tl.items.length - 1; i >= 0; i--) {
      const it = tl.items[i];
      if (it.kind === "stream" && !it.closed) {
        it.closed = true; it.t1 = ts; it.dirty = true; return it;
      }
    }
    return null;
  }

  if (type === "AGENT_THINKING") {
    // absorb the just-streamed version of this text: the stream block becomes
    // the thinking block instead of a duplicate render above it
    const tail = tl.items[tl.items.length - 1];
    if (tail && tail.kind === "stream") {
      tl.items.pop();
      if (tail.el) tail.el.remove();
    }
    const last = tl.items[tl.items.length - 1];
    if (last && last.kind === "thinking" && !last.closed) {
      last.texts.push(payload.message || ""); last.t1 = ts; return last;
    }
    const item = { kind: "thinking", texts: [payload.message || ""], t0: ts, t1: ts, closed: false };
    tl.items.push(item); return item;
  }

  // any non-thinking event closes the open thinking group / stream block
  const lastItem = tl.items[tl.items.length - 1];
  if ((lastItem?.kind === "thinking" || lastItem?.kind === "stream") &&
      !lastItem.closed) { lastItem.closed = true; lastItem.t1 = ts; lastItem.dirty = true; }

  if (type === "TOOL_CALL") {
    const name = payload.tool_name;
    if (name === "bash:stream") {
      const tgt = tl.lastBash;
      if (tgt && !tgt.done) {
        tgt.stream = ((tgt.stream || "") + (payload.args?.text ?? "")).slice(-20000);
        tgt.dirty = true; return tgt;
      }
      return null;
    }
    const item = { kind: "tool", name, args: payload.args || {}, t0: ts,
                   done: false, error: false, result: null };
    tl.items.push(item);
    if (!tl.openByTool.has(name)) tl.openByTool.set(name, []);
    tl.openByTool.get(name).push(item);
    if (name === "bash" || name === "bash_background") tl.lastBash = item;
    return item;
  }

  if (type === "TOOL_RESULT") {
    const q = tl.openByTool.get(payload.tool_name);
    const item = q?.length ? q.shift() : null;
    if (item) {
      item.done = true; item.t1 = ts;
      item.result = String(payload.result ?? "");
      item.error = /^\s*(Error|⚠)/.test(item.result);
      item.dirty = true;
      return item;
    }
    return null;
  }

  // A pipeline stage starting or finishing. Without these, a slow turn looks
  // like one undifferentiated wait; with them you can see which stage is
  // running right now, and what each one cost once it lands.
  if (type === "PHASE") {
    const name = payload.name || "phase";
    if (payload.state === "start") {
      const item = { kind: "phase", name, t0: ts, done: false, secs: 0,
                     detail: payload.detail || "" };
      tl.items.push(item); return item;
    }
    for (let i = tl.items.length - 1; i >= 0; i--) {
      const it = tl.items[i];
      if (it.kind === "phase" && it.name === name && !it.done) {
        it.done = true; it.secs = payload.seconds || 0;
        it.detail = payload.detail || it.detail; it.dirty = true; return it;
      }
    }
    // an "end" with no matching "start" (a replayed partial log) still renders
    const item = { kind: "phase", name, t0: ts, done: true,
                   secs: payload.seconds || 0, detail: payload.detail || "" };
    tl.items.push(item); return item;
  }

  if (type === "ERROR") {
    const item = { kind: "error", message: payload.message || "Unknown error", t0: ts };
    tl.items.push(item); return item;
  }
  if (type === "TRADE_OFF_MATRIX") {
    const item = { kind: "matrix", matrix: payload, t0: ts };
    tl.items.push(item); return item;
  }
  if (type === "QUESTION") {
    // an open ask_user TOOL_CALL already shows this question as a tool row
    // (and its TOOL_RESULT will carry the answer) — don't render it twice
    const openAsk = (tl.openByTool.get("ask_user") || [])[0];
    if (openAsk && payload?.question &&
        String(payload.question).includes(String(openAsk.args?.question || "").slice(0, 80))) {
      return null;
    }
    const item = { kind: "question", q: payload, answered: null, t0: ts };
    tl.items.push(item); return item;
  }
  if (type === "QUESTION_ANSWERED") {
    for (let i = tl.items.length - 1; i >= 0; i--) {
      const it = tl.items[i];
      if (it.kind === "question" && it.answered == null) {
        it.answered = payload.answer ?? ""; it.dirty = true; return it;
      }
    }
    return null;
  }
  return null; // TASK_* and friends are handled by the chat view
}

export function buildTimeline(events) {
  const tl = createTimeline();
  for (const ev of events || []) ingest(tl, ev);
  const last = tl.items[tl.items.length - 1];
  if (last?.kind === "thinking") last.closed = true;
  // saved timelines: anything still "running" simply never finished
  for (const it of tl.items) if (it.kind === "tool" && !it.done) it.done = true;
  return tl;
}

// ---- rendering --------------------------------------------------------------
export function renderItem(item, { live = false } = {}) {
  const el = document.createElement("div");
  el.className = "titem";
  item.el = el;
  paintItem(item, { live });
  return el;
}

export function paintItem(item, { live = false } = {}) {
  const el = item.el; if (!el) return;
  el.classList.toggle("open", !!item.open);

  if (item.kind === "stream") {
    // the reply, appearing as it is generated
    el.classList.add("thinking", "open");
    const running = live && !item.closed;
    setHead(el, {
      ic: running ? `<span class="spinner"></span>` : icon.spark,
      html: `<span class="t-label" style="font-weight:480">${running
        ? `<span class="shimmer">Writing…</span>` : "Wrote"}</span>`,
      chev: true,
    });
    setBody(el, md(item.text || ""));
    return;
  }

  if (item.kind === "thinking") {
    el.classList.add("thinking");
    const dur = Math.max(0, (item.t1 ?? item.t0) - item.t0);
    const running = live && !item.closed;
    const title = running
      ? `<span class="shimmer">Thinking…</span>`
      : `Thought${dur >= 1500 ? ` for ${secs(dur)}` : ""}`;
    setHead(el, {
      ic: running ? `<span class="spinner"></span>` : icon.spark,
      html: `<span class="t-label" style="font-weight:480">${title}</span>`,
      chev: true,
    });
    setBody(el, item.texts.filter(Boolean).map(t => md(t)).join(""));
    return;
  }

  if (item.kind === "tool") {
    const meta = TOOL_META[item.name] || DEFAULT_META;
    const label = esc(String(meta.label(item.args || {}, item.name) ?? ""));
    const range = meta.range ? esc(String(meta.range(item.args || {}) ?? "")) : "";
    const running = live && !item.done;
    const stateIc = running ? `<span class="spinner"></span>`
      : item.error ? `<span class="t-ic err">${icon.x}</span>`
      : `<span class="t-ic ${meta.danger ? "err" : ""}">${icon[meta.ic] || icon.tool}</span>`;
    setHead(el, {
      ic: stateIc,
      html: `${meta.verb ? `<span class="t-verb">${meta.verb}</span>` : ""}
             <span class="t-label ${meta.mono ? "mono" : ""}">${label}</span>
             ${range ? `<span class="t-range">${range}</span>` : ""}`,
      chev: true,
    });
    setBody(el, toolBody(item, meta, running));
    return;
  }

  if (item.kind === "phase") {
    const LABEL = {
      triage:    "Routing",
      chat:      "Replying",
      memory:    "Recalling",
      retrieval: "Finding relevant code",
      web:       "Searching the web",
      diagnose:  "Diagnosing",
      research:  "Researching",
      planning:  "Planning",
      tradeoff:  "Weighing options",
      execution: "Executing",
      "build-check": "Checking it runs",
      verify:    "Verifying",
      completion: "Checking it's complete",
      git:       "Committing",
      saving:    "Saving memory",
    };
    // What each stage IS, so clicking a row answers "what is it doing" even
    // before the run has produced a per-run detail string.
    const ABOUT = {
      triage:    "Deciding how much of the pipeline this message needs: a plain reply, a read-only look at the code, or a full change.",
      chat:      "Conversational turn — one model call, no tools, no code read or changed.",
      memory:    "Searching long-term memory for past work relevant to this request.",
      retrieval: "Running the local semantic index over your request to pull the relevant symbols' code up front, so the model jumps to the right function instead of paging through whole files.",
      web:       "Reaching the open web — Google (or keyless DuckDuckGo) for search, then fetching a page's readable text. The Tier-4 fallback, used only when the repo and the runtime can't answer.",
      diagnose:  "Running a targeted debugging move — git bisect to find the commit that introduced a regression, or a temporary runtime probe that logs a function's values and then reverts the file.",
      research:  "Reading the codebase with read-only tools to understand it before touching anything.",
      planning:  "Drafting a concrete file-by-file implementation plan before writing any code, so the build proceeds methodically instead of improvising.",
      tradeoff:  "Weighing implementation approaches and picking one before any edit is made.",
      execution: "Applying the change: editing files and running commands.",
      "build-check": "Proving the build actually runs — writing a small non-interactive test/smoke check, running it, and fixing what breaks.",
      verify:    "Checking the change actually works — syntax on every touched file, then the project's own test/build command. Failures feed a bounded fix loop.",
      completion: "Checking the change did everything the request asked, not just that it compiles.",
      git:       "Committing the files Aeve touched to the project's git repo (aider-style, revertable; behaviour.git_auto_commit turns this off).",
      saving:    "Recording this turn — writing conversation history, summarising it for long-term memory, updating the search index.",
    };
    const running = live && !item.done;
    const body = [item.detail && `<div>${esc(item.detail)}</div>`,
                  ABOUT[item.name] && `<div style="opacity:.65">${esc(ABOUT[item.name])}</div>`]
                 .filter(Boolean).join("");
    setHead(el, {
      ic: running ? `<span class="spinner"></span>`
                  : `<span class="t-ic">${icon.spark}</span>`,
      html: `<span class="t-verb">${esc(LABEL[item.name] || item.name)}</span>
             ${item.done && item.secs ? `<span class="t-range">${item.secs.toFixed(1)}s</span>` : ""}`,
      chev: !!body,
    });
    if (body) setBody(el, `<div class="phase-body">${body}</div>`);
    return;
  }

  if (item.kind === "error") {
    el.classList.add("errrow");
    setHead(el, { ic: `<span class="t-ic err">${icon.alert}</span>`,
      html: `<span class="t-label">${esc(firstLine(item.message, 96))}</span>`, chev: true });
    setBody(el, `<pre>${esc(item.message)}</pre>`);
    return;
  }

  if (item.kind === "matrix") {
    setHead(el, { ic: `<span class="t-ic">${icon.branch}</span>`,
      html: `<span class="t-verb">Weighed</span><span class="t-label">${(item.matrix?.options || []).length || "the"} approaches</span>`,
      chev: true });
    setBody(el, matrixBody(item.matrix));
    return;
  }

  if (item.kind === "question") {
    // rendered by the chat view as an interactive card while unanswered;
    // in saved timelines it collapses to a row
    const q = item.q || {};
    setHead(el, { ic: `<span class="t-ic">${icon.question}</span>`,
      html: `<span class="t-verb">Asked</span><span class="t-label">${esc(firstLine(q.question || q.problem_statement || "question", 72))}</span>
             ${item.answered != null ? `<span class="t-range">→ ${esc(firstLine(String(item.answered), 24))}</span>` : ""}`,
      chev: true });
    setBody(el, `<pre>${esc(q.question || JSON.stringify(q, null, 2))}${item.answered != null ? `\n\nAnswer: ${esc(String(item.answered))}` : ""}</pre>`);
  }
}

function setHead(el, { ic, html, chev }) {
  let head = el.querySelector(":scope > .titem-head");
  if (!head) {
    head = document.createElement("div");
    head.className = "titem-head";
    head.onclick = () => { el.classList.toggle("open"); };
    el.appendChild(head);
  }
  head.innerHTML = `<span class="t-ic">${ic}</span>${html}${chev ? `<span class="t-chev">${icon.chevron}</span>` : ""}`;
}

function setBody(el, html) {
  let body = el.querySelector(":scope > .titem-body");
  if (!body) { body = document.createElement("div"); body.className = "titem-body"; el.appendChild(body); }
  if (body._html !== html) {
    body._html = html; body.innerHTML = html;
    // Diff cards hide their tail behind a "N more lines" button; the handler
    // has to be re-attached whenever the body is rewritten, which for a live
    // task is on every streamed update.
    bindExpanders(body);
  }
}

function toolBody(item, meta, running) {
  if (meta.terminal) {
    const cmd = item.args?.command || item.args?.job_id || "";
    const out = item.done ? (item.result || "") : (item.stream || "");
    return `<div class="term-card">
      ${cmd ? `<div class="term-cmd"><span class="ps">$</span><span>${esc(cmd)}</span></div>` : ""}
      <div class="term-out">${esc(out) || `<span style="opacity:.5">${running ? "running…" : "(no output)"}</span>`}</div>
      ${item.done ? `<div class="term-foot">${item.error ? icon.x + " failed" : icon.check + " " + esc(firstLine(item.result || "", 48))}</div>` : ""}
    </div>`;
  }
  // A search/replace edit knows BOTH sides, so show the lines that actually
  // differ rather than two opaque blocks the reader has to compare by eye.
  if (meta.edit && (item.args?.search_block !== undefined || item.args?.replace_block !== undefined)) {
    const s = item.args.search_block ?? "", r = item.args.replace_block ?? "";
    return renderDiff(s, r, { file: base(item.args.file_path || item.args.file || "") })
      + (item.result ? `<pre style="margin-top:6px">${esc(item.result)}</pre>` : "");
  }
  // write_file creates a NEW file, so every line is an addition. Rendering all
  // of them was the old behaviour and it buried the timeline: one 468-line
  // file scrolled the actual sequence of steps off the screen. Show the count
  // and a readable head — the rest is one click away, and the file is on disk.
  if (item.name === "write_file" && item.args?.content !== undefined) {
    return renderAdditions(String(item.args.content),
                           { file: base(item.args.file || "") })
      + (item.result ? `<pre style="margin-top:6px">${esc(item.result)}</pre>` : "");
  }
  if (item.name === "write_file" && Array.isArray(item.args?.files)) {
    return item.args.files.map(f =>
      renderAdditions(String(f.content ?? ""),
                      { file: base(f.file || ""), maxLines: 6 })).join("")
      + (item.result ? `<pre style="margin-top:6px">${esc(item.result)}</pre>` : "");
  }
  const parts = [];
  const args = { ...item.args };
  delete args.content; delete args.search_block; delete args.replace_block;
  if (Object.keys(args).length) parts.push(`<pre>${esc(JSON.stringify(args, null, 2))}</pre>`);
  if (item.result) parts.push(`<pre>${esc(item.result)}</pre>`);
  if (!parts.length) parts.push(`<pre style="opacity:.6">${running ? "running…" : "(no detail)"}</pre>`);
  return parts.join("");
}

function matrixBody(mx = {}) {
  const opts = mx.options || [];
  const rec = mx.recommended_option_index;
  return `
    ${mx.problem_statement ? `<div style="font-size:12.5px;color:var(--text-secondary);margin-bottom:4px">${esc(mx.problem_statement)}</div>` : ""}
    <div class="mx-opts">${opts.map((o, i) => `
      <div class="mx-opt ${i === rec ? "rec" : ""}">
        <h4>${esc(o.title || `Option ${i + 1}`)} ${i === rec ? `<span class="pill">recommended</span>` : ""}</h4>
        <ul>
          ${(o.pros || []).map(p => `<li class="pro">${esc(p)}</li>`).join("")}
          ${(o.cons || []).map(c => `<li class="con">${esc(c)}</li>`).join("")}
        </ul>
      </div>`).join("")}
    </div>`;
}

// Render a whole (saved) timeline into a container element.
export function renderTimeline(events, opts = {}) {
  const tl = buildTimeline(events);
  const wrap = document.createElement("div");
  wrap.className = "timeline";
  for (const item of tl.items) wrap.appendChild(renderItem(item, opts));
  return wrap;
}
