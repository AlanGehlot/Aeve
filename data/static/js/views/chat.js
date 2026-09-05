// views/chat.js — the conversation: message history, live agent timeline,
// question cards, changes bar + review, and the composer with attach/@/slash
// menus, model picker and stop button.
import { icon } from "../icons.js";
import { state, set, on, sub, toast, esc } from "../store.js";
import { api } from "../api.js";
import { md } from "../markdown.js";
import { renderArtifact, statusChip } from "../artifacts.js";
import { newChat, setSidebarTab, syncTaskTruth } from "../sidebar.js";
import { openSettingsModal } from "./settings.js";
import { openMemoryModal } from "./memory.js";
import { createTimeline, ingest, renderItem, paintItem, renderTimeline, EDIT_TOOLS } from "../timeline.js";
import { usageHasData, usageButton } from "./chat_usage.js";
import { openReview } from "./chat_review.js";

let wired = false;          // module-level subscriptions happen once
let liveTl = null;          // timeline of the in-flight task
let changesTimer = null;

export function renderChat(el) {
  el.innerHTML = `
    <div class="chat">
      <div class="messages" id="messages"></div>
      <div class="changes-wrap" id="changes-wrap"></div>
      <div class="task-banner-wrap" id="banner-wrap"></div>
      <div class="composer-wrap">
        <div class="composer">
          <div class="attach-row" id="attach-row" hidden></div>
          <textarea id="composer" rows="1" placeholder="Describe a change, or ask about the code…"></textarea>
          <input type="file" id="file-input" multiple hidden>
          <div class="composer-bar">
            <button class="icon-btn" id="btn-attach" title="Attach files (opens your file picker)">${icon.paperclip}</button>
            <button class="icon-btn" id="btn-fast" title="Fast model — routing, recall &amp; summaries">${icon.zap}</button>
            <button class="icon-btn" id="btn-slash" title="Commands (/)">${icon.slash}</button>
            <div class="spacer"></div>
            <div class="model-pill" id="model-pill" title="Model for this task">${icon.cpu}<span id="model-label">model</span>${icon.chevD}</div>
            <div class="model-pill" id="rate-pill" title="Throttle model calls per minute — keep it under your provider's free-tier limit to avoid rate-limit errors">${icon.clock}<span id="rate-label">no cap</span>${icon.chevD}</div>
            <button class="send" id="send" title="Send (Enter)">${icon.send}</button>
          </div>
        </div>
        <div class="composer-hint">
          <kbd>Enter</kbd> send · <kbd>Shift+Enter</kbd> newline · <kbd>@</kbd> files · <kbd>/</kbd> commands
        </div>
      </div>
    </div>`;

  const ta = el.querySelector("#composer");
  ta.oninput = () => { autoGrow(ta); paintSend(); mentionMaybe(ta); };
  ta.onkeydown = (e) => {
    if (menuNav(e)) return;
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); doSend(); }
    if (e.key === "/" && !ta.value) { setTimeout(() => openSlashMenu(ta), 0); }
  };
  el.querySelector("#send").onclick = () => state.busy ? stopTask() : doSend();
  const fileInput = el.querySelector("#file-input");
  el.querySelector("#btn-attach").onclick = () => {
    if (!state.activeProject) { toast("Add a project first"); return; }
    fileInput.value = "";
    fileInput.click();                      // native OS file dialog
  };
  fileInput.onchange = () => addAttachments([...fileInput.files]);
  el.querySelector("#btn-fast").onclick = () => openModelMenu("router");
  el.querySelector("#btn-slash").onclick = () => openSlashMenu(ta);
  el.querySelector("#model-pill").onclick = () => openModelMenu();
  el.querySelector("#rate-pill").onclick = (e) => openRateMenu(e.currentTarget);

  if (!wired) {
    wired = true;
    on("messages", () => mounted() && renderMessages());
    on("busy", () => { if (!mounted()) return; paintSend(); renderBanner(); renderLiveShell(); });
    on("question", () => mounted() && renderQuestion());
    on("changes", () => mounted() && renderChangesBar());
    on("activeConvo", () => mounted() && renderMessages());
    sub("live", (ev) => mounted() && handleLive(ev));
    sub("tick", () => mounted() && tickBanner());
  }

  paintModelLabel();
  paintRateLabel();
  paintSend();
  renderMessages();
  renderBanner();
  renderChangesBar();
  refreshChanges(true);
  checkResumable();
  ta.focus();
}

// ---- resume banner ----------------------------------------------------------
// If the last run in this project was interrupted (stop, crash, closed app),
// offer to continue it from where it stopped instead of starting over.
let _resumeDismissed = false;
async function checkResumable() {
  if (state.busy || _resumeDismissed) return;
  let info = null;
  try { info = await api.resumable(); } catch { return; }
  const wrap = document.getElementById("banner-wrap");
  if (!wrap || state.busy || !info?.resumable) return;
  if (wrap.querySelector(".task-banner")) return;   // a live banner owns the slot
  wrap.innerHTML = `
    <div class="task-banner" style="cursor:default">
      <div class="tb-head">
        <span style="display:flex">${icon.alert}</span>
        <span class="tb-title">Interrupted task can be resumed</span>
        <span class="tb-time" style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;opacity:.75">
          ${esc(info.task || "")}</span>
        <button class="btn sm primary" id="tb-resume">Resume</button>
        <button class="icon-btn" id="tb-resume-x" title="Dismiss">${icon.x}</button>
      </div>
    </div>`;
  wrap.querySelector("#tb-resume").onclick = () => {
    wrap.innerHTML = ""; sendCommand("/resume");
  };
  wrap.querySelector("#tb-resume-x").onclick = () => {
    _resumeDismissed = true; wrap.innerHTML = "";
  };
}

const mounted = () => !!document.getElementById("messages");

function autoGrow(ta) {
  // measure at auto, then animate from the previous height to the new one —
  // height transitions can't animate from "auto", so restore before switching
  const prev = ta.style.height;
  ta.style.height = "auto";
  const target = Math.min(ta.scrollHeight, 220) + "px";
  if (prev && prev !== target) {
    ta.style.height = prev;
    void ta.offsetHeight;               // commit the old height first
  }
  ta.style.height = target;
  // subtle mac-like key pulse on the whole composer
  const comp = ta.closest(".composer");
  if (comp) {
    comp.classList.remove("typing");
    void comp.offsetWidth;
    comp.classList.add("typing");
    clearTimeout(comp._pt);
    comp._pt = setTimeout(() => comp.classList.remove("typing"), 160);
  }
}

let _sendWasDisabled = true;
function paintSend() {
  const send = document.getElementById("send"); if (!send) return;
  const ta = document.getElementById("composer");
  if (state.busy) {
    send.classList.add("stop"); send.disabled = false;
    send.innerHTML = icon.stop; send.title = "Stop the running task";
  } else {
    send.classList.remove("stop");
    send.innerHTML = icon.send; send.title = "Send (Enter)";
    send.disabled = !ta?.value.trim() && !attachments.length;
  }
  // springy pop when the send button becomes available
  if (_sendWasDisabled && !send.disabled) {
    send.classList.remove("pop");
    void send.offsetWidth;
    send.classList.add("pop");
  }
  _sendWasDisabled = send.disabled;
}

// ---- per-minute model-call throttle ----------------------------------------
// Free provider tiers cap requests/minute (Google's direct free tier is ≈10
// RPM for Flash); a ReAct run fires calls flat out, trips the cap and dies on
// a 429. This lets the user pace every model call from the composer. rpm=0 is
// "no cap" (full speed). Presets bracket the common free tiers plus headroom.
let _rateRpm = 0;
const RATE_PRESETS = [
  { rpm: 0,  label: "No cap",   hint: "full speed" },
  { rpm: 5,  label: "5 / min",  hint: "very safe" },
  { rpm: 8,  label: "8 / min",  hint: "free-tier safe" },
  { rpm: 10, label: "10 / min", hint: "Google free tier" },
  { rpm: 15, label: "15 / min", hint: "" },
  { rpm: 30, label: "30 / min", hint: "" },
  { rpm: 60, label: "60 / min", hint: "paid tier 1" },
];

async function paintRateLabel() {
  const lab = document.getElementById("rate-label");
  try { _rateRpm = (await api.rateLimit()).rpm || 0; } catch { _rateRpm = 0; }
  if (lab) lab.textContent = _rateRpm ? `${_rateRpm}/min` : "no cap";
  document.getElementById("rate-pill")?.classList.toggle("on", _rateRpm > 0);
}

function openRateMenu(anchor) {
  const rows = RATE_PRESETS.map((p, i) => `
    <div class="menu-item" data-i="${i}">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
        style="width:14px;height:14px;flex-shrink:0;opacity:${p.rpm === _rateRpm ? 1 : 0};color:var(--accent)"><path d="M20 6 9 17l-5-5"/></svg>
      <span class="mi-label">${p.label}</span>
      ${p.hint ? `<span class="hint">${p.hint}</span>` : ""}
    </div>`).join("");
  const el = showMenu(anchor, rows, { head: "Model calls per minute" });
  menuState = {
    kind: "rate", el, sel: 0, items: RATE_PRESETS,
    onPick: (p) => applyRate(p.rpm),
  };
  el.querySelectorAll(".menu-item").forEach((n, i) => {
    n.onmousedown = (e) => { e.preventDefault(); applyRate(RATE_PRESETS[i].rpm); };
  });
  paintMenuSel();
}

async function applyRate(rpm) {
  closeMenu();
  try {
    const r = await api.setRateLimit(rpm);
    _rateRpm = r.rpm || 0;
    await paintRateLabel();
    toast(_rateRpm ? `Throttling model calls to ${_rateRpm}/min` : "Throttle off — full speed");
  } catch (err) { toast("Could not set throttle: " + err.message); }
}

// ---- attachments (native OS picker → project .aeve/uploads) ----------------
let attachments = [];   // [{name, path}]

async function addAttachments(files) {
  if (!files.length) return;
  for (const f of files.slice(0, 8)) {
    if (f.size > 2 * 1024 * 1024) { toast(`${f.name}: over 2 MB, skipped`); continue; }
    try {
      const buf = new Uint8Array(await f.arrayBuffer());
      let bin = "";
      const CHUNK = 0x8000;
      for (let i = 0; i < buf.length; i += CHUNK)
        bin += String.fromCharCode.apply(null, buf.subarray(i, i + CHUNK));
      const r = await api.upload(state.activeProject.id, f.name, btoa(bin));
      attachments.push({ name: r.name, path: r.path });
    } catch (e) { toast(`${f.name}: ${e.message}`); }
  }
  paintAttachments();
}

function paintAttachments() {
  const row = document.getElementById("attach-row"); if (!row) return;
  row.hidden = !attachments.length;
  row.innerHTML = attachments.map((a, i) => `
    <span class="attach-chip">${icon.file}<span>${esc(a.name)}</span>
      <span class="x" data-rm-att="${i}" title="Remove">${icon.x}</span></span>`).join("");
  row.querySelectorAll("[data-rm-att]").forEach(b => b.onclick = () => {
    attachments.splice(+b.dataset.rmAtt, 1); paintAttachments();
  });
  paintSend();
}

// ---- sending ---------------------------------------------------------------
async function doSend() {
  const ta = document.getElementById("composer");
  let text = ta.value.trim();
  if ((!text && !attachments.length) || state.busy) return;
  if (!state.activeProject) { toast("Add a project first"); return; }
  if (!state.activeConvo) { await newChat(); }
  if (attachments.length) {
    const refs = attachments.map(a => `@${a.path}`).join("\n");
    text = `Attached files (read them with the read tool):\n${refs}\n\n${text || "Please review the attached files."}`;
    attachments = [];
    paintAttachments();
  }
  ta.value = ""; autoGrow(ta); paintSend();
  set({ messages: [...state.messages, { role: "user", content: text, timestamp: Date.now() / 1000 }] });
  try {
    const r = await api.sendMessage(state.activeProject.id, state.activeConvo.id, text);
    // busy/task flip arrives via the TASK_START event; set eagerly for snappy UI
    set({ busy: true, task: r.task, changes: null });
    if (r.title && state.activeConvo.title !== r.title) state.activeConvo.title = r.title;
  } catch (e) {
    if (e.status === 409) toast("A task is already running — stop it first");
    else set({ messages: [...state.messages, { role: "assistant", content: "⚠️ " + e.message }] });
    paintSend();
  }
}

// Send a slash command as a chat message; the server answers it directly
// (no model). Used by the slash menu and the resume banner.
async function sendCommand(text) {
  const ta = document.getElementById("composer");
  if (ta) { ta.value = text; autoGrow(ta); }
  await doSend();
}

async function stopTask() {
  try { await api.stopTask(); } catch (e) { toast("Stop failed: " + e.message); return; }
  toast("Stopping…");
  // Don't rely on the event stream to learn the outcome — poll server truth
  // until the task is gone, so stop works even with SSE dead or cached JS.
  for (let i = 0; i < 40 && state.busy; i++) {
    await new Promise(r => setTimeout(r, 300));
    if (!state.busy) break;               // TASK_DONE arrived via the stream
    const stillRunning = await syncTaskTruth();
    if (!stillRunning) break;             // synced from the server directly
  }
  refreshChanges();    // the fast-cancel path skips the git scan server-side
}

// ---- history ---------------------------------------------------------------
function renderMessages() {
  const box = document.getElementById("messages"); if (!box) return;
  box.innerHTML = "";
  if (!state.messages.length && !state.busy) {
    box.innerHTML = `<div class="empty">${icon.chat}
      <h2>Ask Aeve to build or change something</h2>
      <div style="font-size:13px;max-width:420px;">It plans with a trade-off matrix, edits with AST anchors,
      and streams every step here — reads, edits, terminal output, diffs.</div></div>`;
    renderLiveShell();
    return;
  }
  for (const m of state.messages) box.appendChild(renderMessage(m));
  renderLiveShell();
  scrollBottom(true);
}

function renderMessage(m) {
  const row = document.createElement("div");
  row.className = `msg-row ${m.role === "user" ? "user" : "assistant"}`;
  if (m.role === "user") {
    row.innerHTML = `<div class="bubble">${esc(m.content)}</div>`;
    row.appendChild(msgActions(m));
    return row;
  }
  if (m.events?.length) row.appendChild(renderTimeline(m.events));
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.innerHTML = md(stripUsageFooter(m.content) || "");
  row.appendChild(bubble);
  const meta = metaRow(m);
  if (meta) row.appendChild(meta);
  row.appendChild(msgActions(m));
  return row;
}

/**
 * Strip the token-usage text block the engine appends to a reply.
 *
 * core.py appends budget.report() — a horizontal rule, "Token usage", the
 * numbers, a closing rule — to every result string. The token button now shows
 * that same data on hover, so the raw block is just noise in the bubble. The
 * pattern matches the rule + header through end-of-string; nothing else in a
 * real reply looks like it.
 */
function stripUsageFooter(text) {
  if (!text) return text;
  return text.replace(/\n*─{10,}\s*\n\s*Token usage[\s\S]*$/, "").replace(/\s+$/, "");
}

/**
 * Hover actions under a message: copy, token usage, plus thumbs up/down.
 *
 * Copy takes the RAW markdown off the message object rather than the rendered
 * DOM — copying innerText loses code-fence markers, so anything you paste into
 * an editor arrives as unusable prose instead of code.
 */
function msgActions(m) {
  const bar = document.createElement("div");
  bar.className = "msg-actions";

  const btn = (name, ic, title, on) => {
    const b = document.createElement("button");
    b.className = "ma-btn"; b.type = "button";
    b.dataset.act = name; b.title = title; b.setAttribute("aria-label", title);
    b.innerHTML = ic;
    b.onclick = on;
    return b;
  };

  bar.appendChild(btn("copy", icon.copy, "Copy", async (e) => {
    const b = e.currentTarget;
    const ok = await copyText(stripUsageFooter(m.content) || "");
    if (!ok) { toast("Could not copy to clipboard"); return; }
    b.classList.add("done"); b.innerHTML = icon.check;
    setTimeout(() => { b.innerHTML = icon.copy; b.classList.remove("done"); }, 1400);
  }));

  if (m.role !== "user") {
    if (usageHasData(m.usage)) bar.appendChild(usageButton(m.usage));
    const paint = () => {
      for (const b of bar.querySelectorAll("[data-act='up'],[data-act='down']")) {
        const want = b.dataset.act === "up" ? 1 : -1;
        b.classList.toggle("on", m.rating === want);
      }
    };
    const setRating = async (value) => {
      // Clicking the active rating clears it, so a mis-click is undoable.
      const next = m.rating === value ? null : value;
      const prev = m.rating;
      m.rating = next; paint();
      try {
        await api.feedback(state.activeProject, state.activeConvo, m.id, next);
        if (next) toast(next === 1 ? "Logged as helpful" : "Logged as unhelpful");
      } catch (err) {
        m.rating = prev; paint();          // server rejected it — don't lie to the user
        toast(`Could not save feedback: ${err.message}`);
      }
    };
    bar.append(
      btn("up", icon.thumbUp, "Good response", () => setRating(1)),
      btn("down", icon.thumbDn, "Bad response", () => setRating(-1)),
    );
    paint();
  }
  return bar;
}

/**
 * Clipboard write, with a fallback.
 *
 * navigator.clipboard requires a secure context. http://127.0.0.1 qualifies in
 * Chrome, but the pywebview shell is not guaranteed to expose the API — and a
 * copy button that silently does nothing is worse than no button, so fall back
 * to the execCommand trick before reporting failure.
 */
async function copyText(text) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* fall through to the legacy path */ }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:-1000px;opacity:0;";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch { return false; }
}

function metaRow(m) {
  const bits = [];
  if (m.status === "error") bits.push(`<span class="chip err">${icon.x} error</span>`);
  if (m.status === "cancelled") bits.push(`<span class="chip warn">stopped</span>`);
  if (m.duration_s != null) bits.push(`<span>${fmtDur(m.duration_s)}</span>`);
  const ch = m.changes;
  if (ch?.files?.length) bits.push(
    `<span class="chip">${icon.diff} ${ch.files.length} file${ch.files.length > 1 ? "s" : ""}
     <span class="stat-add">+${ch.added}</span> <span class="stat-del">−${ch.removed}</span></span>`);
  if (!bits.length) return null;
  const d = document.createElement("div");
  d.className = "msg-meta"; d.innerHTML = bits.join("");
  return d;
}
const fmtDur = (s) => s >= 60 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${Math.round(s)}s`;

// ---- live timeline ---------------------------------------------------------
function renderLiveShell() {
  const box = document.getElementById("messages"); if (!box) return;
  let live = document.getElementById("live-row");
  if (!state.busy && !state.liveEvents.length) { live?.remove(); return; }
  if (!live) {
    live = document.createElement("div");
    live.className = "msg-row assistant"; live.id = "live-row";
    live.innerHTML = `<div class="timeline" id="live-tl"></div><div id="live-q"></div>`;
    box.appendChild(live);
  }
  rebuildLive();
  renderQuestion();
}

function rebuildLive() {
  const mount = document.getElementById("live-tl"); if (!mount) return;
  mount.innerHTML = "";
  liveTl = createTimeline();
  for (const ev of state.liveEvents) ingest(liveTl, ev);
  for (const item of liveTl.items) mount.appendChild(renderItem(item, { live: true }));
  scrollBottom();
}

function handleLive(ev) {
  if (ev.type === "__replace") { renderLiveShell(); renderChangesBar(); paintSend(); renderBanner(); return; }
  const mount = document.getElementById("live-tl");
  if (!mount || !liveTl) { renderLiveShell(); return; }
  const item = ingest(liveTl, ev);
  if (item) {
    if (!item.el) mount.appendChild(renderItem(item, { live: true }));
    else paintItem(item, { live: true });
    // a new event may close the previous thinking group — repaint tail
    const n = liveTl.items.length;
    for (let i = Math.max(0, n - 3); i < n - 1; i++) {
      const it = liveTl.items[i];
      if (it.dirty) { paintItem(it, { live: true }); it.dirty = false; }
    }
  }
  if (ev.type === "TOOL_RESULT" && EDIT_TOOLS.has(ev.payload?.tool_name)) refreshChanges();
  scrollBottom();
}

// ---- question cards --------------------------------------------------------
function renderQuestion() {
  const host = document.getElementById("live-q"); if (!host) return;
  let q = state.question;
  if (!q) { host.innerHTML = ""; return; }
  // The engine forwards only the question STRING through the bridge for the
  // ask_user tool (the bridge wraps it as a yes/no approval); the tool's real
  // args (kind/options/recommended/context) are still in the TOOL_CALL event —
  // merge them back so the card shows the actual choices.
  for (let i = state.liveEvents.length - 1; i >= 0; i--) {
    const ev = state.liveEvents[i];
    if (ev.type === "QUESTION_ANSWERED") break;
    const a = ev.type === "TOOL_CALL" && ev.payload?.tool_name === "ask_user"
      ? ev.payload.args : null;
    if (a?.question && q.question && q.question.includes(a.question.slice(0, 80))) {
      q = { ...q, kind: a.kind || q.kind, context: a.context || q.context,
            recommended: a.recommended,
            options: Array.isArray(a.options) && a.options.length ? a.options : q.options };
      break;
    }
  }
  // A plan question is not a question card — it is a DOCUMENT with a decision
  // attached. Render it as one: the full plan, formatted, with Approve /
  // Request changes / Reject instead of a free-text box the user has to guess
  // the magic words for.
  if (q.kind === "plan" && q.artifact_id) {
    renderPlanCard(host, q);
    return;
  }
  const isApproval = q.kind === "approval";
  const isMatrix = Array.isArray(q.options) && typeof q.options[0] === "object" && q.options[0] !== null;
  const title = isApproval ? "Approval needed" : isMatrix ? "Decision needed" : "Aeve is asking";

  let optsHtml = "";
  if (isMatrix) {
    optsHtml = (q.options || []).map((o, i) => `
      <button class="q-opt" data-qa="${esc(o.title || `Option ${i + 1}`)}">
        <span class="n">${i + 1}</span><span>${esc(o.title || "Option " + (i + 1))}${o.description ? " — " + esc(o.description) : ""}</span>
        ${q.recommended_option_index === i ? `<span class="rec">recommended</span>` : ""}
      </button>`).join("");
  } else if (Array.isArray(q.options) && q.options.length) {
    optsHtml = q.options.map((o, i) => `
      <button class="q-opt" data-qa="${esc(String(o))}">
        <span class="n">${i + 1}</span><span>${esc(String(o))}</span>
        ${q.recommended === o ? `<span class="rec">recommended</span>` : ""}
      </button>`).join("");
  }
  host.innerHTML = `
    <div class="q-card ${isApproval ? "approval" : ""}">
      <div class="q-kind">${isApproval ? icon.alert : icon.question} ${title}</div>
      <div class="q-text">${esc(q.question || q.problem_statement || "")}</div>
      ${q.context ? `<div class="q-context">${esc(q.context)}</div>` : ""}
      ${optsHtml ? `<div class="q-opts">${optsHtml}</div>` : ""}
      <div class="q-free">
        <input class="input" id="q-input" placeholder="${isApproval ? "yes / no, or explain…" : "Type your own answer…"}">
        <button class="btn primary" id="q-send">Answer</button>
      </div>
    </div>`;
  host.querySelectorAll("[data-qa]").forEach(b => b.onclick = () => answer(b.dataset.qa));
  const input = host.querySelector("#q-input");
  host.querySelector("#q-send").onclick = () => { if (input.value.trim()) answer(input.value.trim()); };
  input.onkeydown = (e) => { if (e.key === "Enter" && input.value.trim()) answer(input.value.trim()); };
  scrollBottom(true);

  async function answer(text) {
    try { await api.answer(text); set({ question: null }); }
    catch (e) { toast("Could not send answer: " + e.message); }
  }
}

// ---- plan artifact card ----------------------------------------------------
// The gate that decides whether execution spends anything. Three explicit
// outcomes, because "type your answer" made Approve and Reject depend on the
// user guessing which words the backend matches on.
async function renderPlanCard(host, q) {
  const cid = q.conversation_id || state.activeConvo?.id || "";
  host.innerHTML = `
    <div class="q-card plan">
      <div class="q-kind">${icon.question} Implementation plan ${statusChip("pending")}</div>
      <div class="plan-body" id="plan-body"><div class="spinner"></div></div>
      <div class="plan-actions">
        <button class="btn primary" id="plan-approve">Approve &amp; run</button>
        <button class="btn" id="plan-changes">Request changes</button>
        <button class="btn danger" id="plan-reject">Reject</button>
      </div>
      <div class="plan-note" id="plan-note" hidden>
        <input class="input" id="plan-note-input"
               placeholder="What should change? This overrides the plan above…">
        <button class="btn primary" id="plan-note-send">Send</button>
      </div>
    </div>`;

  const body = host.querySelector("#plan-body");
  try {
    const art = await api.artifact(q.artifact_id, cid);
    body.innerHTML = renderArtifact(art.body);
    body.insertAdjacentHTML("beforeend",
      `<div class="plan-file">Saved as <a class="file-link" href="file:///${
        String(art.path).replace(/\\/g, "/")}">${art.filename}</a></div>`);
  } catch (e) {
    // The plan text rode along in the question payload precisely so a failed
    // fetch degrades to "shown inline" rather than "approve something blank".
    body.innerHTML = renderArtifact(q.context || "_Plan unavailable._");
  }

  const send = async (text) => {
    try { await api.answer(text); set({ question: null }); }
    catch (e) { toast("Could not send decision: " + e.message); }
  };
  host.querySelector("#plan-approve").onclick = () => send("proceed");
  host.querySelector("#plan-reject").onclick  = () => send("cancel");

  const note = host.querySelector("#plan-note");
  const input = host.querySelector("#plan-note-input");
  host.querySelector("#plan-changes").onclick = () => {
    note.hidden = false; input.focus();
  };
  const sendNote = () => { if (input.value.trim()) send(input.value.trim()); };
  host.querySelector("#plan-note-send").onclick = sendNote;
  input.onkeydown = (e) => { if (e.key === "Enter") sendNote(); };
  scrollBottom(true);
}

// ---- task banner -----------------------------------------------------------
function renderBanner() {
  const wrap = document.getElementById("banner-wrap"); if (!wrap) return;
  if (!state.busy) {
    wrap.innerHTML = "";
    checkResumable();     // a just-stopped task may now be resumable
    return;
  }
  if (wrap.querySelector(".task-banner")) { tickBanner(); return; }
  wrap.innerHTML = `
    <div class="task-banner">
      <div class="tb-head">
        <span class="spinner"></span>
        <span class="tb-title">1 task running</span>
        <span class="tb-time" id="tb-time"></span>
        <span class="tb-stop"><button class="btn sm danger" id="tb-stop">${icon.stop} Stop</button></span>
        <span class="t-chev" style="opacity:.7">${icon.chevD}</span>
      </div>
      <div class="tb-detail">
        <div class="tb-prompt" id="tb-prompt"></div>
      </div>
    </div>`;
  const banner = wrap.querySelector(".task-banner");
  banner.querySelector(".tb-head").onclick = (e) => {
    if (e.target.closest("#tb-stop")) return;
    banner.classList.toggle("open");
  };
  banner.querySelector("#tb-stop").onclick = stopTask;
  tickBanner();
}
function tickBanner() {
  const t = document.getElementById("tb-time");
  if (t && state.task?.started_at) {
    const s = Math.max(0, Math.floor(Date.now() / 1000 - state.task.started_at));
    t.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }
  const p = document.getElementById("tb-prompt");
  if (p) p.textContent = "Prompt: " + (state.task?.prompt || "");
}

// ---- changes bar + review --------------------------------------------------
function refreshChanges(immediate = false) {
  if (!state.activeProject) return;
  clearTimeout(changesTimer);
  changesTimer = setTimeout(async () => {
    try { set({ changes: await api.changes(state.activeProject.id) }); } catch {}
  }, immediate ? 0 : 900);
}

function renderChangesBar() {
  const wrap = document.getElementById("changes-wrap"); if (!wrap) return;
  const ch = state.changes;
  if (!ch?.files?.length) { wrap.innerHTML = ""; return; }
  const open = wrap.querySelector(".changes-bar")?.classList.contains("open");
  wrap.innerHTML = `
    <div class="changes-bar ${open ? "open" : ""}">
      <div class="summary" id="ch-toggle">
        <span class="chev">${icon.chevron}</span>
        <span class="cnt">${ch.files.length} file${ch.files.length > 1 ? "s" : ""} changed</span>
        <span class="stat-add">+${ch.added}</span><span class="stat-del">−${ch.removed}</span>
      </div>
      <button class="btn sm" id="ch-review">${icon.diff} Review</button>
    </div>
    <div class="changes-files">
      ${ch.files.map(f => `
        <div class="cf-row" data-path="${esc(f.path)}">
          ${icon.file}<span class="path">${esc(f.path)}</span>
          <span class="tag ${f.status}">${f.status}</span>
          <span class="stat-add">+${f.added}</span><span class="stat-del">−${f.removed}</span>
        </div>`).join("")}
    </div>`;
  wrap.querySelector("#ch-toggle").onclick = () =>
    wrap.querySelector(".changes-bar").classList.toggle("open");
  wrap.querySelector("#ch-review").onclick = () => openReview();
  wrap.querySelectorAll(".cf-row").forEach(r => r.onclick = () => openReview(r.dataset.path));
}

// ---- menus (mention / slash / model) ---------------------------------------
let menuState = null;   // {el, items, sel, onPick, onClose?, anchor}

function closeMenu() {
  menuState?.onClose?.();
  menuState?.el.remove();
  menuState = null;
}
function menuNav(e) {
  if (!menuState) return false;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    if (!menuState.items.length) return false;
    e.preventDefault();
    const d = e.key === "ArrowDown" ? 1 : -1;
    menuState.sel = (menuState.sel + d + menuState.items.length) % menuState.items.length;
    paintMenuSel(); return true;
  }
  if (e.key === "Enter" || e.key === "Tab") {
    if (menuState.items.length) { e.preventDefault(); menuState.onPick(menuState.items[menuState.sel]); return true; }
    closeMenu(); return false;
  }
  if (e.key === "Escape") { e.preventDefault(); closeMenu(); return true; }
  return false;
}
function paintMenuSel() {
  menuState?.el.querySelectorAll(".menu-item").forEach((n, i) => {
    n.classList.toggle("sel", i === menuState.sel);
    if (i === menuState.sel) n.scrollIntoView({ block: "nearest" });
  });
}
function showMenu(anchor, itemsHtml, { head = "", cascade = false } = {}) {
  closeMenu();
  const el = document.createElement("div");
  el.className = "menu" + (cascade ? " cascade" : "");
  el.innerHTML = (head ? `<div class="menu-head">${head}</div>` : "") + itemsHtml;
  document.body.appendChild(el);
  const r = anchor.getBoundingClientRect();
  el.style.left = Math.min(r.left, window.innerWidth - el.offsetWidth - 12) + "px";
  el.style.top = Math.max(10, r.top - el.offsetHeight - 8) + "px";
  const closeOnClick = (ev) => { if (!el.contains(ev.target) && ev.target !== anchor) { closeMenu(); document.removeEventListener("mousedown", closeOnClick); } };
  setTimeout(() => document.addEventListener("mousedown", closeOnClick), 0);
  return el;
}

// -- file mention ------------------------------------------------------------
// Covers every folder of the project. Files in the first folder (the edit
// sandbox) insert their relative path; files in other folders insert the
// absolute path, since the engine resolves relative paths against folder one.
let fileCache = { pid: null, list: [] };
async function projectFiles() {
  const pid = state.activeProject?.id;
  if (!pid) return [];
  if (fileCache.pid === pid && fileCache.list.length) return fileCache.list;
  try {
    const { roots } = await api.explorer();
    const out = [];
    for (const root of roots || []) {
      (function walk(nodes, prefix) {
        for (const n of nodes || []) {
          const p = prefix ? `${prefix}/${n.name}` : n.name;
          if (n.type === "dir") walk(n.children, p);
          else out.push({
            label: root.root > 0 ? `${root.name}/${p}` : p,
            insert: root.root > 0 ? `${root.path.replace(/[\\/]+$/, "")}/${p}` : p,
          });
          if (out.length > 6000) return;
        }
      })(root.files, "");
    }
    fileCache = { pid, list: out };
    return out;
  } catch { return []; }
}

function mentionMaybe(ta) {
  const upto = ta.value.slice(0, ta.selectionStart);
  const m = upto.match(/@([\w./\\-]*)$/);
  if (m) openMentionMenu(ta, { query: m[1], tokenStart: upto.length - m[0].length });
  else if (menuState?.kind === "mention") closeMenu();
}

async function openMentionMenu(ta, { query = "", tokenStart = null, fromButton = false } = {}) {
  const files = await projectFiles();
  if (!files.length) { toast("No project files to mention"); return; }
  const q = query.toLowerCase();
  const scored = files
    .map(f => ({ f, s: score(f.label.toLowerCase(), q) }))
    .filter(x => x.s >= 0).sort((a, b) => b.s - a.s).slice(0, 12);
  if (!scored.length) { if (menuState?.kind === "mention") closeMenu(); return; }
  const el = showMenu(ta, scored.map(({ f }) => `
    <div class="menu-item"><span style="display:flex">${icon.file}</span>
      <span class="mi-label">${esc(f.label)}</span></div>`).join(""), { head: "Project files" });
  menuState = {
    kind: "mention", el, sel: 0, items: scored.map(x => x.f),
    onPick: (f) => {
      const path = f.insert;
      if (tokenStart != null) {
        const after = ta.value.slice(ta.selectionStart);
        ta.value = ta.value.slice(0, tokenStart) + "@" + path + " " + after;
        const pos = tokenStart + path.length + 2;
        ta.setSelectionRange(pos, pos);
      } else {
        insertAtCursor(ta, "@" + path + " ");
      }
      closeMenu(); ta.focus(); autoGrow(ta); paintSend();
    },
  };
  el.querySelectorAll(".menu-item").forEach((n, i) => {
    n.onmousedown = (e) => { e.preventDefault(); menuState.onPick(menuState.items[i]); };
  });
  paintMenuSel();
  if (fromButton) ta.focus();
}
function score(f, q) {
  if (!q) return f.split("/").pop().length * -0.01;
  const name = f.split("/").pop();
  if (name.startsWith(q)) return 100 - name.length * 0.01;
  if (name.includes(q)) return 60 - name.length * 0.01;
  if (f.includes(q)) return 30 - f.length * 0.005;
  // loose subsequence
  let i = 0; for (const c of f) if (c === q[i]) i++;
  return i === q.length ? 10 - f.length * 0.005 : -1;
}

// -- slash commands ----------------------------------------------------------
function openSlashMenu(ta) {
  const cmds = [
    { k: "new",     ic: icon.plus,    t: "New chat",          hint: "/new",     run: () => newChat() },
    { k: "review",  ic: icon.diff,    t: "Review changes",    hint: "/review",  run: () => openReview() },
    { k: "undo",    ic: icon.x,       t: "Undo last task's changes", hint: "/undo",        run: () => sendCommand("/undo") },
    { k: "checkpoints", ic: icon.branch, t: "List checkpoints",      hint: "/checkpoints", run: () => sendCommand("/checkpoints") },
    { k: "resume",  ic: icon.send,    t: "Resume interrupted task",  hint: "/resume",      run: () => sendCommand("/resume") },
    { k: "commit",  ic: icon.check,   t: "Commit changes to git",    hint: "/commit",      run: () => sendCommand("/commit") },
    { k: "stop",    ic: icon.stop,    t: "Stop running task", hint: "/stop",    run: stopTask },
    { k: "model",   ic: icon.cpu,     t: "Switch model",      hint: "/model",   run: () => openModelMenu() },
    { k: "fast",    ic: icon.zap,     t: "Switch fast model (routing / recall)", hint: "/fast", run: () => openModelMenu("router") },
    { k: "explorer",ic: icon.explorer,t: "Open explorer",     hint: "/explorer",run: () => setSidebarTab("explorer") },
    { k: "memory",  ic: icon.memory,  t: "Open memory",       hint: "/memory",  run: () => openMemoryModal() },
    { k: "settings",ic: icon.gear,    t: "Open settings",     hint: "/settings",run: () => openSettingsModal() },
    { k: "theme",   ic: icon.sliders, t: "Customize theme",   hint: "/theme",   run: () => set({ view: "customize" }) },
  ];
  const el = showMenu(ta, cmds.map(c => `
    <div class="menu-item"><span style="display:flex">${c.ic}</span>
      <span class="mi-label">${c.t}</span><span class="hint">${c.hint}</span></div>`).join(""),
    { head: "Commands" });
  menuState = {
    kind: "slash", el, sel: 0, items: cmds,
    onPick: (c) => { closeMenu(); if (ta.value.trim() === "/") { ta.value = ""; autoGrow(ta); } c.run(); },
  };
  el.querySelectorAll(".menu-item").forEach((n, i) => {
    n.onmousedown = (e) => { e.preventDefault(); menuState.onPick(cmds[i]); };
  });
  paintMenuSel();
}

// -- model picker ------------------------------------------------------------
// Companies only, each with an arrow; hovering (or clicking) a company slides
// out that company's models. Models are picked here and nowhere else — the
// Settings view deliberately has no model editing.
//
// TWO pickers share this UI:
//   main (thinking_model) — the model that plans and writes code
//   fast (router_model)   — the small model behind routing, memory recall and
//                           tool-output summaries; the ⚡ button in the composer
const MODEL_CATALOG = [
  { company: "Google",    prefix: "gemini/",    models: [
      "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.1-pro-preview", "gemini-2.5-pro", "gemini-2.5-flash"] },
  { company: "Anthropic", prefix: "anthropic/", models: [
      "claude-opus-5", "claude-sonnet-5", "claude-haiku-4-5", "claude-opus-4-5", "claude-sonnet-4-5"] },
  { company: "OpenAI",    prefix: "openai/",    models: [
      "gpt-5.3-codex", "gpt-5.2", "gpt-5.2-mini", "gpt-5.1", "gpt-4.1"] },
  { company: "DeepSeek",  prefix: "deepseek/",  models: [
      "deepseek-chat", "deepseek-reasoner"] },
  { company: "Qwen",      prefix: "qwen/",      models: [
      "Qwen3.8-2.4T-A95B"] },
  { company: "DeepInfra", prefix: "deepinfra/", custom: true, models: [
      "deepseek-ai/DeepSeek-V4-Pro-0813", "deepseek-ai/DeepSeek-V4-Flash-0731", "moonshotai/Kimi-K3", "zai-org/GLM-5.2"] },
  { company: "OpenRouter", prefix: "openrouter/", custom: true, models: [
      "openrouter/free", "zai-org/GLM-5.2", "moonshotai/kimi-k2.6", 
      "deepseek/deepseek-v4-flash-0731", "meta-llama/llama-4-scout",
      "google/gemini-3.7-flash", "anthropic/claude-opus-5"] },
];

// The fast list is speed-first: flash / mini / open-weight throughput models.
const FAST_CATALOG = [
  { company: "Google",    prefix: "gemini/",    models: [
      "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-2.5-flash-lite"] },
  { company: "Anthropic", prefix: "anthropic/", models: [
      "claude-haiku-4-5"] },
  { company: "OpenAI",    prefix: "openai/",    models: [
      "gpt-5.2-mini", "gpt-4o-mini"] },
  { company: "DeepSeek",  prefix: "deepseek/",  models: [
      "deepseek-chat"] },
  { company: "DeepInfra", prefix: "deepinfra/", custom: true, models: [
      "deepseek-ai/DeepSeek-V4-Flash-0731", "moonshotai/Kimi-K3", "zai-org/GLM-5.2"] },
  { company: "OpenRouter", prefix: "openrouter/", custom: true, models: [
      "openrouter/free", "zai-org/GLM-5.2", "moonshotai/kimi-k2.6", "moonshotai/kimi-k2.6:free",
      "meta-llama/llama-4-scout", "deepseek/deepseek-v4-flash-0731"] },
];

async function ensureSettings() {
  if (state.settings) return state.settings;
  try { const s = await api.settings(); set({ settings: s }); return s; }
  catch { return null; }
}
function shortModel(id) {
  if (!id) return "model";
  const tail = String(id).split("/").pop();
  return tail.length > 26 ? tail.slice(0, 25) + "…" : tail;
}
async function paintModelLabel() {
  const s = await ensureSettings();
  const label = document.getElementById("model-label");
  if (label) label.textContent = shortModel(s?.models?.thinking_model);
  const fast = document.getElementById("btn-fast");
  if (fast) fast.title =
    `Fast model: ${s?.models?.router_model || "default"} — routing, recall & summaries`;
}

async function openModelMenu(kind = "thinking") {
  const isFast = kind === "router";
  const pill = document.getElementById(isFast ? "btn-fast" : "model-pill");
  if (!pill) return;
  const s = await ensureSettings();
  if (!s) { toast("Could not load settings"); return; }
  const settingsKey = isFast ? "router_model" : "thinking_model";
  const current = s.models?.[settingsKey] || "";

  // clone the catalog; make sure the current model appears under its company
  const catalog = (isFast ? FAST_CATALOG : MODEL_CATALOG)
    .map(c => ({ ...c, models: [...c.models] }));
  if (current) {
    const owner = catalog.find(c => c.prefix && current.startsWith(c.prefix));
    // slice, not split("/").pop(): OpenRouter ids nest ("openrouter/z-ai/glm-5.2")
    const bare = owner ? current.slice(owner.prefix.length) : current;
    if (owner && !owner.models.includes(bare)) owner.models.unshift(bare);
    else if (!owner) catalog.push({ company: "Other", prefix: "", models: [current] });
  }

  const rows = catalog.map((c, ci) => {
    const isCur = (c.prefix !== "" && current.startsWith(c.prefix)) ||
                  (c.company === "Other" && c.models.includes(current));
    return `
    <div class="menu-item parent" data-ci="${ci}">
      <span class="cur-dot ${isCur ? "on" : ""}"></span>
      <span class="mi-label">${c.company}</span>
      <span class="t-chev" style="opacity:.7;display:flex;margin-left:auto;transform:rotate(180deg)">${icon.chevron}</span>
    </div>`;
  }).join("");

  const el = showMenu(pill, rows,
    { head: isFast ? "Fast model · routing / recall / summaries" : "Model", cascade: true });

  // The models fly-out is its OWN fixed popover next to the company row —
  // an absolutely-positioned child hanging outside a fixed menu is exactly
  // the kind of thing browsers clip and hit-test unreliably.
  let sub = null, subFor = -1, closeTimer = null;
  const closeSub = () => { sub?.remove(); sub = null; subFor = -1; };
  const cancelClose = () => clearTimeout(closeTimer);
  const scheduleClose = () => { cancelClose(); closeTimer = setTimeout(closeSub, 320); };

  async function pickModel(id) {
    closeMenu();
    try {
      await api.saveSettings({ models: { [settingsKey]: id } });
      set({ settings: null });
      await paintModelLabel();
      toast(isFast
        ? `Fast model set to ${shortModel(id)} — routing, recall & summaries`
        : `Model set to ${shortModel(id)}`);
    } catch (err) { toast("Could not switch model: " + err.message); }
  }

  const modelItem = (id, label) => `
    <div class="menu-item" data-model="${esc(id)}">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
        style="width:14px;height:14px;flex-shrink:0;opacity:${id === current ? 1 : 0};color:var(--accent)"><path d="M20 6 9 17l-5-5"/></svg>
      <span class="mi-label">${esc(label)}</span>
    </div>`;

  function openSub(ci, row) {
    if (subFor === ci) return;
    closeSub();
    const c = catalog[ci];
    sub = document.createElement("div");
    sub.className = "menu subpop";
    if (c.custom) {
      // OpenRouter: curated presets on top, free-typed id below — any id
      // OpenRouter serves works, the list is just the current best picks.
      // No auto-focus: this pane opens on hover, and stealing the caret from
      // the composer because the pointer passed over a row felt broken.
      const curBare = current.startsWith(c.prefix) ? current.slice(c.prefix.length) : "";
      const presets = c.models.map(m => modelItem(c.prefix + m, m)).join("");
      sub.innerHTML = `<div class="menu-head">${esc(c.company)} models</div>` + presets + `
        <div style="padding:8px 12px;${presets ? "border-top:1px solid var(--border);margin-top:4px;" : ""}">
          <input class="input mono" id="or-model-input" type="text"
                 value="${esc(curBare)}"
                 placeholder="any id, e.g. z-ai/glm-5.2:nitro"
                 style="width:100%;margin-bottom:8px;font-size:13px;box-sizing:border-box;">
          <button class="btn sm primary" id="or-model-go"
                  style="width:100%">Use this model</button>
        </div>`;
      document.body.appendChild(sub);
      const inp = sub.querySelector("#or-model-input");
      const go = sub.querySelector("#or-model-go");
      const submit = () => {
        const v = inp.value.trim();
        if (v) pickModel(c.prefix + v);
      };
      go.onmousedown = (e) => { e.preventDefault(); submit(); };
      inp.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); submit(); } };
    } else {
      sub.innerHTML = `<div class="menu-head">${esc(c.company)} models</div>` +
        c.models.map(m => modelItem(c.prefix ? c.prefix + m : m, m)).join("");
      document.body.appendChild(sub);
    }
    const rr = row.getBoundingClientRect();
    const mr = el.getBoundingClientRect();
    let left = mr.left - sub.offsetWidth - 4;          // prefer opening left
    if (left < 8) left = Math.min(mr.right + 4, window.innerWidth - sub.offsetWidth - 8);
    sub.style.left = left + "px";
    sub.style.top = Math.max(8, Math.min(rr.top - 6, window.innerHeight - sub.offsetHeight - 8)) + "px";
    subFor = ci;
    sub.addEventListener("mouseenter", cancelClose);
    sub.addEventListener("mouseleave", scheduleClose);
    sub.querySelectorAll("[data-model]").forEach(n => {
      n.onmousedown = (e) => { e.preventDefault(); pickModel(n.dataset.model); };
    });
  }

  menuState = { kind: "model", el, sel: 0, items: [], onPick: () => {}, onClose: closeSub };

  el.querySelectorAll(".menu-item.parent").forEach(p => {
    const ci = +p.dataset.ci;
    p.addEventListener("mouseenter", () => { cancelClose(); openSub(ci, p); });
    p.addEventListener("mouseleave", scheduleClose);
    p.onmousedown = (e) => { e.preventDefault(); cancelClose(); openSub(ci, p); };
  });
  el.addEventListener("mouseleave", scheduleClose);
  el.addEventListener("mouseenter", cancelClose);
}

// ---- misc ------------------------------------------------------------------
function insertAtCursor(ta, text) {
  const s = ta.selectionStart ?? ta.value.length, e = ta.selectionEnd ?? s;
  ta.value = ta.value.slice(0, s) + text + ta.value.slice(e);
  const pos = s + text.length;
  ta.setSelectionRange(pos, pos);
  autoGrow(ta);
}
function scrollBottom(force = false) {
  const box = document.getElementById("messages"); if (!box) return;
  const pinned = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
  if (pinned || force) box.scrollTop = box.scrollHeight;
}

