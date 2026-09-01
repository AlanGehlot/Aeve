// app.js â€” bootstrap + router + the live event pump. Single entry point;
// everything else is a module it wires together.
import { state, on, sub, set, pub, emit, toast, pushLive, resetLive, replaceLive } from "./store.js";
import { api, openEvents } from "./api.js";
import { loadTheme, getScheme, toggleScheme } from "./theme.js";
import { icon } from "./icons.js";
import { renderSidebar, loadConvos, openConvo, syncTaskTruth } from "./sidebar.js";
import { renderChat } from "./views/chat.js";
import { renderCustomize } from "./views/customize.js";
import { openSettingsModal } from "./views/settings.js";
import { openMemoryModal } from "./views/memory.js";
import { renderLogin } from "./views/login.js";

const VIEWS = { chat: renderChat, customize: renderCustomize };
const CRUMB = { chat: "Chat", customize: "Customize" };

async function boot() {
  await loadTheme();
  // Window drag works from the very first screen (login included): it's
  // document-delegated, so any .pywebview-drag-region ever rendered is live.
  setupWindowDrag();
  // Login gate. Show the login screen unless a saved session says we're already
  // in. Fail OPEN on error â€” an old server without /api/auth, or any hiccup â€”
  // must never lock the user out of their own app; the gate only engages when
  // the backend explicitly reports "not authenticated".
  try {
    const st = await api.authStatus();
    if (!st.authenticated) { renderLogin(document.getElementById("app"), mountApp); return; }
  } catch { /* auth layer unavailable â€” continue into the app */ }
  mountApp();
}

function mountApp() {
  const app = document.getElementById("app");
  app.innerHTML = `
    <aside class="sidebar" id="sidebar"></aside>
    <main class="main" style="position:relative;">
      <div id="project-build-bar" style="position:absolute;top:0;left:0;height:2px;background:var(--accent);width:0%;z-index:9999;transition:width 0.2s;display:none;"></div>
      <div id="project-build-text" style="position:absolute;top:10px;right:110px;font-size:11px;font-weight:500;color:var(--text-muted);display:none;z-index:9998;"></div>
      <div class="topbar" id="topbar">
        <!-- App actions on the LEFT, window controls on the RIGHT. Each group
             keeps its own internal order; only the two sides were swapped. -->
        <span class="top-actions">
          <span class="top-btn" id="memory-btn" title="Memory">${icon.memory}</span>
          <span class="top-btn" id="scheme-btn" title="Toggle light / dark"></span>
          <span class="top-btn" id="settings-btn" title="Settings">${icon.gear}</span>
        </span>
        <span class="crumb-zone pywebview-drag-region">
          <span class="crumb" id="crumb-project">Aeve</span>
          <span class="crumb-sep">/</span><span id="crumb-view">Chat</span>
        </span>
        <span class="top-spacer pywebview-drag-region"></span>
        <span class="top-chip" id="task-chip" hidden title="A task is running - click to view">
          <span class="spinner"></span><span id="task-chip-time">0:00</span>
        </span>
        <!-- Order: minimize, full-screen, close â€” so the row reads green âˆ’ /
             amber â—‹ / red âœ• left-to-right. Each button keeps its own action,
             animation and colour; only which glyph/colour maps to which action
             changed (red âœ• closes, green âˆ’ minimizes, amber â—‹ full-screens). -->
        <div class="traffic" id="traffic" hidden>
          <span class="tl min" data-win="min" title="Minimize"></span>
          <span class="tl max" data-win="max" title="Full screen"></span>
          <span class="tl close" data-win="close" title="Close"></span>
        </div>
      </div>
      <div class="content">
        <div class="view" id="view"></div>
        <aside class="file-panel" id="file-panel" hidden></aside>
      </div>
    </main>`;

  renderSidebar(document.getElementById("sidebar"));
  setupWindowControls();
  setupResizeGrips();

  // topbar buttons
  const schemeBtn = document.getElementById("scheme-btn");
  const paintScheme = () => {
    const dark = getScheme() === "dark";
    schemeBtn.innerHTML = dark ? icon.sun : icon.moon;
    schemeBtn.title = dark ? "Switch to light mode" : "Switch to dark mode";
  };
  schemeBtn.onclick = () => {
    toggleScheme(); paintScheme();
    emit("view");   // re-render the open view so colour pickers etc. refresh
  };
  paintScheme();
  document.getElementById("settings-btn").onclick = () => openSettingsModal();
  document.getElementById("memory-btn").onclick = () => openMemoryModal();
  document.getElementById("task-chip").onclick = async () => {
    const t = state.task;
    if (t?.conversation_id && state.activeConvo?.id !== t.conversation_id) {
      try { await openConvo(t.conversation_id); } catch {}
    }
    set({ view: "chat" });
  };

  on("view", renderView);
  on("activeProject", () => {
    const c = document.getElementById("crumb-project");
    if (c) c.textContent = state.activeProject?.name || "Aeve";
  });
  on("busy", paintChip);
  
  sub("project_progress", (payload) => {
    const bar = document.getElementById("project-build-bar");
    const txt = document.getElementById("project-build-text");
    if (!bar || !txt) return;
    if (payload.percent >= 100) {
      bar.style.display = "block";
      txt.style.display = "block";
      bar.style.width = "100%";
      txt.textContent = payload.status + " (100%)";
      setTimeout(() => {
        bar.style.display = "none";
        txt.style.display = "none";
      }, 10000);
    } else {
      bar.style.display = "block";
      txt.style.display = "block";
      bar.style.width = payload.percent + "%";
      txt.textContent = payload.status + " (" + payload.percent + "%)";
    }
  });

  on("activeConvo", connectStream);
  connectStream();
  renderView(state.view);

  // ticking clock for the task chip + banner
  setInterval(() => { if (state.busy) { paintChip(); pub("tick"); } }, 1000);
  // safety net: even with the event stream dead, the UI converges on server
  // truth â€” busy tasks that finished (or were stopped) resolve within ~4s
  setInterval(() => { if (state.busy) syncTaskTruth(); }, 4000);

  restoreTask();
}

// mac-style traffic lights â€” shown only inside the frameless desktop shell.
// The native pywebview calls (destroy / minimize / toggle_fullscreen) happen
// instantly; we animate the app shell around them so the window has motion.
function setupWindowControls() {
  const box = document.getElementById("traffic");
  const app = document.getElementById("app");
  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
  let pendingRestore = false;   // true only after WE minimized, so alt-tab focus
                                // does not replay the entrance animation

  // Play a one-shot class animation on the shell (fixed timing, so we never
  // depend on animationend â€” which also fires for every child animation).
  const play = (cls, ms, after) => {
    if (!app || reduce) { after?.(); return; }
    app.classList.remove("win-closing", "win-minimizing", "win-restoring", "win-resizing");
    void app.offsetWidth;                    // restart if mid-animation
    app.classList.add(cls);
    if (after) setTimeout(after, ms);
    else setTimeout(() => app.classList.remove(cls), ms + 40);
  };

  const wire = () => {
    if (!window.pywebview?.api) return;
    box.hidden = false;
    box.querySelector('[data-win="close"]').onclick = () =>
      play("win-closing", 190, () => { try { window.pywebview.api.close(); } catch {} });
    box.querySelector('[data-win="min"]').onclick = () =>
      play("win-minimizing", 180, () => {
        try { window.pywebview.api.minimize(); } catch {}
        pendingRestore = true;
        // reset the collapsed transform while the window is hidden, so the
        // restore animation has a clean frame to grow from
        app?.classList.remove("win-minimizing");
      });
    box.querySelector('[data-win="max"]').onclick = () => {
      // The native window tweens its own size now (aeve_desktop.py maximize),
      // so there's no CSS pulse here â€” it would fight the real resize.
      try { window.pywebview.api.maximize(); } catch {}
    };
  };

  // Restore from the taskbar â†’ fade the shell back in, once.
  const onReturn = () => {
    if (!pendingRestore) return;
    pendingRestore = false;
    play("win-restoring", 260);
  };
  window.addEventListener("focus", onReturn);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) onReturn();
  });

  if (window.pywebview) wire();
  window.addEventListener("pywebviewready", wire);
}

// Drag-to-resize for the frameless desktop shell. Thin invisible handles on the
// window edges/corners resize the native window through the pywebview API â€”
// frameless windows have no OS resize border. Pointer deltas are CSS px, which
// equal the logical px set_bounds() expects, so they map 1:1.
function setupResizeGrips() {
  const MIN_W = 960, MIN_H = 620;
  const wire = () => {
    const wapi = window.pywebview?.api;
    if (!wapi?.set_bounds || !wapi?.get_bounds) return;    // desktop shell only
    if (document.getElementById("rz-grips")) return;
    const host = document.createElement("div");
    host.id = "rz-grips";
    host.innerHTML = ["n", "s", "e", "w", "ne", "nw", "se", "sw"]
      .map(d => `<div class="rz rz-${d}" data-rz="${d}"></div>`).join("");
    document.body.appendChild(host);

    host.querySelectorAll(".rz").forEach(g => {
      g.addEventListener("pointerdown", async (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        const dir = g.dataset.rz;
        let b;
        try { b = await wapi.get_bounds(); } catch {}
        if (!b) return;
        const s = { mx: e.screenX, my: e.screenY, x: b.x, y: b.y, w: b.width, h: b.height };
        try { g.setPointerCapture(e.pointerId); } catch {}
        document.body.classList.add("rz-active");

        let next = null, raf = 0;
        const flush = () => {
          raf = 0;
          if (next) { const n = next; next = null; try { wapi.set_bounds(n.x, n.y, n.w, n.h); } catch {} }
        };
        const onMove = (ev) => {
          const dx = ev.screenX - s.mx, dy = ev.screenY - s.my;
          let x = s.x, y = s.y, w = s.w, h = s.h;
          if (dir.includes("e")) w = s.w + dx;
          if (dir.includes("s")) h = s.h + dy;
          if (dir.includes("w")) { w = s.w - dx; x = s.x + dx; }
          if (dir.includes("n")) { h = s.h - dy; y = s.y + dy; }
          // clamp to min size, keeping the anchored (opposite) edge fixed
          if (w < MIN_W) { if (dir.includes("w")) x -= (MIN_W - w); w = MIN_W; }
          if (h < MIN_H) { if (dir.includes("n")) y -= (MIN_H - h); h = MIN_H; }
          next = { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) };
          if (!raf) raf = requestAnimationFrame(flush);
        };
        const onUp = () => {
          try { g.releasePointerCapture(e.pointerId); } catch {}
          g.removeEventListener("pointermove", onMove);
          g.removeEventListener("pointerup", onUp);
          g.removeEventListener("pointercancel", onUp);
          document.body.classList.remove("rz-active");
          if (raf) cancelAnimationFrame(raf);
          flush();                              // push the final size
        };
        g.addEventListener("pointermove", onMove);
        g.addEventListener("pointerup", onUp);
        g.addEventListener("pointercancel", onUp);
      });
    });
  };
  if (window.pywebview) wire();
  window.addEventListener("pywebviewready", wire);
}

// Drag-to-move for the frameless desktop shell. pywebview's easy_drag /
// drag-region CSS hook does not move the window reliably on Windows, so the
// move is done the same way the resize grips do it: pointer deltas pushed
// through the DesktopApi bounds bridge, rAF-throttled. Document-delegated so
// it covers every .pywebview-drag-region ever rendered â€” topbar and login
// screen alike â€” with one listener.
function setupWindowDrag() {
  const INTERACTIVE = "button, a, input, textarea, select, label, [contenteditable], .top-btn, .top-chip, .tl";
  document.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    const region = e.target.closest?.(".pywebview-drag-region");
    if (!region || e.target.closest(INTERACTIVE)) return;
    const wapi = window.pywebview?.api;
    if (!wapi?.set_bounds || !wapi?.get_bounds) return;    // browser tab: no-op
    e.preventDefault();

    let s = null, next = null, raf = 0, moved = false;
    const flush = () => {
      raf = 0;
      if (next) { const n = next; next = null; try { wapi.set_bounds(n.x, n.y, n.w, n.h); } catch {} }
    };
    const onMove = (ev) => {
      if (!s) return;
      const dx = ev.screenX - s.mx, dy = ev.screenY - s.my;
      if (!moved && Math.abs(dx) < 3 && Math.abs(dy) < 3) return;  // click â‰  drag
      moved = true;
      next = { x: Math.round(s.x + dx), y: Math.round(s.y + dy), w: s.w, h: s.h };
      if (!raf) raf = requestAnimationFrame(flush);
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      document.body.classList.remove("drag-active");
      if (raf) cancelAnimationFrame(raf);
      flush();                                   // land on the final position
    };
    // listeners go on window (not the region): the pointer outruns the window
    // between frames, and window-level capture never loses the stream.
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);

    wapi.get_bounds().then((b) => {
      if (!b) return onUp();
      s = { mx: e.screenX, my: e.screenY, x: b.x, y: b.y, w: b.width, h: b.height };
      document.body.classList.add("drag-active");
    }).catch(onUp);
  });

  // Double-click a drag region â†’ toggle maximize, like a real titlebar.
  document.addEventListener("dblclick", (e) => {
    const region = e.target.closest?.(".pywebview-drag-region");
    if (!region || e.target.closest(INTERACTIVE)) return;
    try { window.pywebview?.api?.maximize?.(); } catch {}
  });
}

function paintChip() {
  const chip = document.getElementById("task-chip"); if (!chip) return;
  chip.hidden = !state.busy;
  if (state.busy && state.task?.started_at) {
    const s = Math.max(0, Math.floor(Date.now() / 1000 - state.task.started_at));
    document.getElementById("task-chip-time").textContent =
      `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }
}

function renderView(view) {
  const host = document.getElementById("view"); if (!host) return;
  document.getElementById("crumb-view").textContent = CRUMB[view] || "Chat";
  host.classList.remove("view-anim");
  void host.offsetWidth;                 // restart the transition
  host.classList.add("view-anim");
  (VIEWS[view] || renderChat)(host);
}

// ---- live event pump --------------------------------------------------------
let stopStream = null;
let streamEpoch = 0;
function connectStream() {
  const epoch = ++streamEpoch;
  stopStream?.();
  const conversationId = state.activeConvo?.id || "";
  stopStream = openEvents({
    replay: true,
    conversationId,
    // An aborted reader reports its final disconnected state asynchronously.
    // Ignore it once a newer conversation stream has replaced it.
    onState: (up) => { if (epoch === streamEpoch) set({ connected: up }); },
    onEvent: (ev) => { if (epoch === streamEpoch) routeEvent(ev); },
  });
}

async function restoreTask() {
  try {
    const t = await api.task();
    if (t.running) {
      set({ busy: true, task: t, question: t.question || null });
      // land the user in the running conversation if nothing else is open
      if (!state.activeConvo && t.conversation_id) {
        try { await openConvo(t.conversation_id); } catch {}
      }
    }
  } catch {}
}

function routeEvent(ev) {
  const { type, payload = {} } = ev;

  if (type === "PROJECT_PROGRESS") {
    pub("project_progress", payload);
    return;
  }

  // The server scopes streams, but keep a client-side guard too: it prevents
  // a delayed frame from an old connection affecting the newly selected chat.
  const eventConversation = ev.conversation_id || payload.conversation_id;
  if (eventConversation && eventConversation !== state.activeConvo?.id) return;

  if (type === "TASK_SNAPSHOT") {
    if (payload.running) {
      replaceLive(payload.events || []);
      set({ busy: true, task: payload, question: payload.question || null });
    } else if (state.busy) {
      // server says idle but we think we're busy â€” resync
      set({ busy: false, task: null });
      pub("live", { type: "__replace" });
    }
    return;
  }

  if (type === "TASK_START") {
    resetLive();
    set({ busy: true, question: null,
          task: { ...payload, running: true, prompt: payload.prompt } });
    return;
  }

  // A run that was force-stopped can keep emitting from a wedged engine
  // thread for a while. Every event carries the run generation â€” drop
  // anything that is not from the task we are showing.
  const gen = ev.gen ?? payload.gen;
  const stale = gen != null && state.task?.gen != null && gen !== state.task.gen;

  if (type === "TASK_DONE") {
    if (!state.busy || stale) return;    // watchdog already closed it, or zombie
    const msg = payload.message || {};
    msg.events = state.liveEvents.slice();
    resetLive();
    if (state.activeConvo && state.activeConvo.id === payload.conversation_id) {
      set({ messages: [...state.messages, msg] });
    }
    // changes:null means the server skipped the (slow) git scan â€” keep the
    // current bar; the chat refreshes it asynchronously
    set({ busy: false, task: null, question: null,
          ...(payload.changes != null ? { changes: payload.changes } : {}) });
    loadConvos();          // titles / ordering may have changed
    if (payload.status === "error") toast("Task finished with an error");
    if (payload.status === "cancelled") toast("Task stopped");
    return;
  }

  if (!state.busy || stale) return;      // timeline chatter outside a live run

  if (type === "QUESTION") {
    pushLive(ev);
    set({ question: payload });
    return;
  }
  if (type === "QUESTION_ANSWERED") {
    pushLive(ev);
    set({ question: null });
    return;
  }

  // everything else feeds the live timeline. Stream chunks (live bash output,
  // token-by-token assistant deltas) render live but are NOT kept in
  // liveEvents â€” the durable copy of the text arrives later as a normal
  // AGENT_THINKING event / the final assistant message.
  const isStreamChunk =
    (type === "TOOL_CALL" && payload.tool_name === "bash:stream") ||
    type === "ASSISTANT_DELTA" || type === "ASSISTANT_STREAM_END";
  if (!isStreamChunk) pushLive(ev);
  else pub("live", ev);
}

document.addEventListener("DOMContentLoaded", boot);
