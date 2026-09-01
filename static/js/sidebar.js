// sidebar.js â€” tabs (Home | Explorer), nav, projects, conversation list, and
// the explorer file tree. The Explorer tab swaps ONLY the sidebar body â€” the
// chat stays in the main area; files open in the right-side panel.
import { icon } from "./icons.js";
import { state, set, on, sub, pub, toast, esc } from "./store.js";
import { api } from "./api.js";
import { openFilePanel } from "./views/filepanel.js";
import { openSettingsModal } from "./views/settings.js";
import { openMemoryModal } from "./views/memory.js";

// Pull the server's idea of the current task and make the UI match. This is
// the SSE-independent path: stop buttons, dead event streams, stale caches â€”
// whatever happens, the UI converges on server truth through plain requests.
export async function syncTaskTruth() {
  try {
    const t = await api.task();
    if (t.running) {
      if (!state.busy) set({ busy: true, task: t, question: t.question || null });
      return true;
    }
    if (state.busy) {
      set({ busy: false, task: null, question: null });
      state.liveEvents = [];
      if (state.activeProject && state.activeConvo) {
        try {
          const conv = await api.convo(state.activeProject.id, state.activeConvo.id);
          set({ activeConvo: conv, messages: conv.messages || [] });
        } catch {}
        try { set({ changes: await api.changes(state.activeProject.id) }); } catch {}
      }
      pub("live", { type: "__replace" });
      loadConvos();
    }
    return false;
  } catch { return state.busy; }
}

let tab = "home";           // home | explorer
let roots = null;           // cached explorer roots for the active project

export function renderSidebar(el) {
  el.innerHTML = `
    <div class="sidebar-tabs">
      <div class="tab" data-tab="home">${icon.home} Home</div>
      <div class="tab" data-tab="explorer">${icon.explorer} Explorer</div>
    </div>
    <div class="sidebar-body" id="sidebar-body"></div>
    <div class="sidebar-foot">
      <div class="avatar">A</div>
      <div class="foot-meta">
        <div class="name">Aeve</div>
        <div class="sub"><span class="conn-dot" id="conn-dot"></span><span id="conn-label">connectingâ€¦</span></div>
      </div>
    </div>`;

  el.querySelectorAll(".tab").forEach(t => t.onclick = () => setSidebarTab(t.dataset.tab));

  on("view", paintTabs);
  on("projects", () => { if (tab === "home") renderProjects(); });
  on("activeProject", () => { roots = null; renderBody(); loadConvos(); });
  on("conversations", () => { if (tab === "home") renderConvos(); });
  on("activeConvo", () => { if (tab === "home") renderConvos(); });
  on("busy", () => { if (tab === "home") renderConvos(); });
  on("connected", (up) => {
    const d = document.getElementById("conn-dot"), l = document.getElementById("conn-label");
    if (d) d.classList.toggle("on", !!up);
    if (l) l.textContent = up ? "connected" : "reconnectingâ€¦";
  });
  renderBody();
  refresh();
}

export function setSidebarTab(t) {
  tab = t === "explorer" ? "explorer" : "home";
  renderBody();
}

function paintTabs() {
  document.querySelectorAll(".sidebar .tab").forEach(t =>
    t.classList.toggle("active", t.dataset.tab === tab));
}

function renderBody() {
  const body = document.getElementById("sidebar-body"); if (!body) return;
  paintTabs();
  if (tab === "home") renderHome(body);
  else renderExplorerTab(body);
}

// ---- home tab ---------------------------------------------------------------
function renderHome(body) {
  body.innerHTML = `
    <div class="sidebar-nav">
      <div class="nav-item" data-act="new">${icon.plus} New chat</div>
      <div class="nav-item" data-act="memory">${icon.memory} Memory</div>
      <div class="nav-item" data-act="settings">${icon.key} Settings</div>
      <div class="nav-item" data-act="customize">${icon.sliders} Customize</div>
    </div>
    <div class="sidebar-section">
      <div class="section-head">Projects <span class="add" data-act="add-project" title="Add a project">${icon.plus}</span></div>
      <div id="project-list" class="tree"></div>
    </div>
    <div class="sidebar-section" style="flex:1; min-height:0;">
      <div class="section-head">Chats &amp; tasks</div>
      <div id="convo-list" class="list-scroll"></div>
    </div>`;
  body.querySelector('[data-act="new"]').onclick = newChat;
  body.querySelector('[data-act="customize"]').onclick = () => set({ view: "customize" });
  body.querySelector('[data-act="settings"]').onclick = () => openSettingsModal();
  body.querySelector('[data-act="memory"]').onclick = () => openMemoryModal();
  body.querySelector('[data-act="add-project"]').onclick = addProjectModal;
  renderProjects();
  renderConvos();
  markActiveNav();
}

function markActiveNav() {
  document.querySelectorAll('.sidebar .nav-item[data-act]').forEach(n =>
    n.classList.toggle("active", n.dataset.act === state.view));
}

async function refresh() {
  try {
    const { projects, active_project_id } = await api.projects();
    set({ projects, activeProject: projects.find(p => p.id === active_project_id) || projects[0] || null });
  } catch (e) { toast("Could not load projects: " + e.message); }
}

function renderProjects() {
  const box = document.getElementById("project-list"); if (!box) return;
  box.innerHTML = state.projects.map(p => {
    const n = (p.paths?.length || 1);
    return `
    <div class="nav-item ${state.activeProject?.id === p.id ? "active" : ""}" data-id="${p.id}"
         title="${esc((p.paths || [p.path]).join('\n'))}">
      ${icon.folder}<span class="label">${esc(p.name)}</span>
      ${n > 1 ? `<span class="badge">${n} folders</span>` : ""}
      <span class="row-btn danger" data-del-project="${p.id}" title="Remove project">${icon.trash}</span>
    </div>`;
  }).join("") ||
    `<div style="color:var(--text-muted);font-size:12px;padding:6px 10px;">No projects yet â€” add one to start</div>`;
  box.querySelectorAll("[data-id]").forEach(n => n.onclick = async (e) => {
    if (e.target.closest("[data-del-project]")) return;
    await api.selectProject(n.dataset.id);
    set({ activeProject: state.projects.find(p => p.id === n.dataset.id), activeConvo: null, messages: [] });
  });
  box.querySelectorAll("[data-del-project]").forEach(n => n.onclick = async (e) => {
    e.stopPropagation();
    const p = state.projects.find(x => x.id === n.dataset.delProject);
    confirmModal(`Remove â€œ${esc(p?.name || "project")}â€ from Aeve?`,
      "The folders on disk are untouched â€” this only removes the project from the list.", async () => {
      await api.deleteProject(n.dataset.delProject);
      await refresh();
    });
  });
}

export async function loadConvos() {
  if (!state.activeProject) { set({ conversations: [] }); return; }
  try {
    const { conversations } = await api.conversations(state.activeProject.id);
    set({ conversations: [...conversations] });
  } catch { set({ conversations: [] }); }
}

function renderConvos() {
  const box = document.getElementById("convo-list"); if (!box) return;
  box.innerHTML = state.conversations.map(c => {
    const live = state.busy && state.task?.conversation_id === c.id;
    return `
    <div class="nav-item ${state.activeConvo?.id === c.id ? "active" : ""}" data-cid="${c.id}">
      ${icon.chat}<span class="label">${esc(c.title || "New chat")}</span>
      ${live ? `<span class="live-dot" title="Task running"></span>` : `
        <span class="row-btn" data-ren="${c.id}" title="Rename">${icon.pencil}</span>
        <span class="row-btn danger" data-del="${c.id}" title="Delete">${icon.trash}</span>`}
    </div>`;
  }).join("") ||
    `<div style="color:var(--text-muted);font-size:12px;padding:6px 10px;">No chats yet</div>`;

  box.querySelectorAll("[data-cid]").forEach(n => n.onclick = (e) => {
    if (e.target.closest("[data-del],[data-ren]")) return;
    openConvo(n.dataset.cid);
  });
  box.querySelectorAll("[data-del]").forEach(n => n.onclick = async (e) => {
    e.stopPropagation();
    await api.deleteConvo(state.activeProject.id, n.dataset.del);
    if (state.activeConvo?.id === n.dataset.del) set({ activeConvo: null, messages: [] });
    loadConvos();
  });
  box.querySelectorAll("[data-ren]").forEach(n => n.onclick = async (e) => {
    e.stopPropagation();
    const conv = state.conversations.find(c => c.id === n.dataset.ren);
    promptModal("Rename chat", conv?.title || "", async (title) => {
      if (!title.trim()) return;
      await api.renameConvo(state.activeProject.id, n.dataset.ren, title.trim());
      loadConvos();
    });
  });
}

export async function openConvo(cid) {
  const conv = await api.convo(state.activeProject.id, cid);
  set({ view: "chat", activeConvo: conv, messages: conv.messages || [] });
}

export async function newChat() {
  if (!state.activeProject) { addProjectModal(); return; }
  const conv = await api.createConvo(state.activeProject.id, "New chat");
  await loadConvos();
  set({ view: "chat", activeConvo: conv, messages: [] });
  setSidebarTab("home");
}

// ---- explorer tab -----------------------------------------------------------
async function renderExplorerTab(body) {
  body.innerHTML = `
    <div class="sidebar-section" style="flex:1; min-height:0;">
      <div class="section-head">
        <span style="overflow:hidden;text-overflow:ellipsis;">Files â€” ${esc(state.activeProject?.name || "no project")}</span>
        <span class="add" id="tree-refresh" title="Refresh">${icon.refresh}</span>
      </div>
      <div class="list-scroll" id="explorer-roots" style="padding:0 6px;"></div>
    </div>`;
  body.querySelector("#tree-refresh").onclick = () => { roots = null; renderExplorerTab(body); };
  const host = body.querySelector("#explorer-roots");
  if (!state.activeProject) {
    host.innerHTML = `<div style="color:var(--text-muted);font-size:12px;padding:10px;">Add a project first</div>`;
    return;
  }
  if (!roots) {
    host.innerHTML = `<div style="padding:14px;display:flex;justify-content:center;"><span class="spinner"></span></div>`;
    try { roots = (await api.explorer()).roots || []; }
    catch { roots = []; }
  }
  if (!document.getElementById("explorer-roots")) return;   // tab switched away
  host.innerHTML = "";
  if (!roots.length) {
    host.innerHTML = `<div style="color:var(--text-muted);font-size:12px;padding:10px;">No folders found</div>`;
    return;
  }
  for (const root of roots) {
    const head = document.createElement("div");
    head.className = "root-head";
    head.innerHTML = `<span class="tchev" style="display:flex">${icon.chevron}</span>${icon.folder}
      <span class="label" title="${esc(root.path)}">${esc(root.name)}</span>
      ${root.editable ? `<span class="chip ok" style="margin-left:auto" title="Aeve edits files here">edit</span>`
                      : `<span class="chip" style="margin-left:auto" title="Read-only for Aeve â€” edits need your permission">read</span>`}`;
    const kids = document.createElement("div");
    kids.className = "tchildren";
    kids.appendChild(nodeList(root.files || [], "", root));
    head.onclick = () => { kids.hidden = !kids.hidden; head.classList.toggle("expanded", !kids.hidden); };
    head.classList.add("expanded");
    host.appendChild(head);
    host.appendChild(kids);
  }
}

function nodeList(nodes, prefix, root) {
  const frag = document.createDocumentFragment();
  for (const n of nodes) {
    const path = prefix ? prefix + "/" + n.name : n.name;
    const row = document.createElement("div"); row.className = "trow";
    if (n.type === "dir") {
      row.innerHTML = `<span class="tchev" style="display:flex">${icon.chevron}</span>${icon.folder}<span>${esc(n.name)}</span>`;
      const kids = document.createElement("div"); kids.className = "tchildren"; kids.hidden = true;
      kids.appendChild(nodeList(n.children || [], path, root));
      row.onclick = () => { kids.hidden = !kids.hidden; row.classList.toggle("expanded", !kids.hidden); };
      frag.appendChild(row); frag.appendChild(kids);
    } else {
      row.innerHTML = `${icon.file}<span>${esc(n.name)}</span>`;
      row.onclick = () => {
        document.querySelectorAll(".sidebar .trow.active").forEach(x => x.classList.remove("active"));
        row.classList.add("active");
        openFilePanel({ root: root.root, rootName: root.name, path });
      };
      frag.appendChild(row);
    }
  }
  return frag;
}

// ---- add project (multi-folder) --------------------------------------------
function addProjectModal() {
  const folders = [];
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.innerHTML = `<div class="modal">
    <div class="modal-head">${icon.folderPlus}<span>Add project</span><span class="x">${icon.x}</span></div>
    <div class="modal-body">
      <div class="set-row" style="border-bottom:none;padding-top:0;">
        <label style="width:70px;">Name</label>
        <div class="grow"><input class="input" id="ap-name" placeholder="My project"></div>
      </div>
      <div style="font-size:11px;font-weight:640;letter-spacing:.04em;text-transform:uppercase;
                  color:var(--text-muted);margin:10px 0 6px;">Folders</div>
      <div id="ap-folders"></div>
      <div class="folder-add">
        <input class="input mono" id="ap-path" placeholder="D:\\path\\to\\folder">
        <button class="btn" id="ap-browse" title="Pick a folder">${icon.folder} Browse</button>
        <button class="btn" id="ap-add">${icon.plus} Add</button>
      </div>
      <div class="ap-hint">Aeve can read every folder here, but it only <b>edits inside the first one</b>.
        Anything outside â€” or anything risky â€” pauses the task and asks you first, with options for that case.</div>
    </div>
    <div class="modal-foot">
      <button class="btn" data-m="cancel">Cancel</button>
      <button class="btn primary" data-m="create" disabled>Create project</button>
    </div></div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.onclick = (e) => { if (e.target === ov) close(); };
  ov.querySelector(".x").onclick = close;
  ov.querySelector('[data-m="cancel"]').onclick = close;

  const nameInput = ov.querySelector("#ap-name");
  const pathInput = ov.querySelector("#ap-path");
  const createBtn = ov.querySelector('[data-m="create"]');
  const listEl = ov.querySelector("#ap-folders");

  function paintFolders() {
    listEl.innerHTML = folders.map((f, i) => `
      <div class="folder-row">
        ${icon.folder}<span class="fpath" title="${esc(f)}">${esc(f)}</span>
        ${i === 0 ? `<span class="chip ok">edit</span>` : `<span class="chip">read</span>`}
        <span class="row-btn danger" data-rm="${i}">${icon.x}</span>
      </div>`).join("") ||
      `<div style="color:var(--text-muted);font-size:12px;padding:4px 2px 8px;">No folders yet â€” add at least one.</div>`;
    listEl.querySelectorAll("[data-rm]").forEach(b => b.onclick = () => {
      folders.splice(+b.dataset.rm, 1); paintFolders();
    });
    createBtn.disabled = !folders.length;
  }
  paintFolders();

  async function addPath(raw) {
    const p = (raw || "").trim();
    if (!p) return;
    try {
      const { path } = await api.browseFolder(p);   // validates it exists
      if (folders.some(f => f.toLowerCase() === path.toLowerCase())) { toast("Folder already added"); return; }
      folders.push(path);
      if (!nameInput.value.trim()) {
        nameInput.value = path.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
      }
      pathInput.value = "";
      paintFolders();
    } catch (e) { toast("Not a folder: " + e.message); }
  }

  ov.querySelector("#ap-add").onclick = () => addPath(pathInput.value);
  pathInput.onkeydown = (e) => { if (e.key === "Enter") addPath(pathInput.value); };
  ov.querySelector("#ap-browse").onclick = async () => {
    try {
      if (window.pywebview?.api?.browse_directory) {
        const p = await window.pywebview.api.browse_directory();
        if (p) addPath(p);
        return;
      }
    } catch {}
    toast("Native picker needs the desktop app â€” type the path instead");
    pathInput.focus();
  };
  createBtn.onclick = async () => {
      try {
        await api.addProject(nameInput.value.trim(), folders);
        close();
        await refresh();
        progressModal("Project Added", "Processing project might take time. The graph is being built in the background so latency of responses will be slower initially.");
      } catch (e) { toast("Could not add project: " + e.message); }
  };
  setTimeout(() => nameInput.focus(), 30);
}

// ---- tiny modal helpers (shared) -------------------------------------------
export function progressModal(title, body) {
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.innerHTML = `<div class="modal">
    <div class="modal-head">${esc(title)}<span class="x">${icon.x}</span></div>
    <div class="modal-body" style="color:var(--text-secondary);font-size:13px;line-height:1.4;">
      <div style="margin-bottom:12px;">
        <strong>${esc(title)}</strong>
      </div>
      <div style="margin-bottom:12px;">${body}</div>
      <div style="width:100%;height:6px;background:var(--border);border-radius:3px;overflow:hidden;margin-bottom:6px;">
        <div id="modal-prog-bar" style="height:100%;background:var(--accent);width:0%;transition:width 0.2s;"></div>
      </div>
      <div id="modal-prog-text" style="font-size:11px;color:var(--text-muted);text-align:right;">0%</div>
    </div>
    <div class="modal-foot">
      <button class="btn primary" data-m="ok">Got it</button>
    </div></div>`;
  document.body.appendChild(ov);
  
  const close = () => {
    unsub();
    ov.remove();
  };
  ov.onclick = (e) => { if (e.target === ov) close(); };
  ov.querySelector(".x").onclick = close;
  ov.querySelector('[data-m="ok"]').onclick = close;

  const bar = ov.querySelector("#modal-prog-bar");
  const txt = ov.querySelector("#modal-prog-text");

  const unsub = sub("project_progress", (payload) => {
    bar.style.width = payload.percent + "%";
    txt.textContent = payload.status + " (" + payload.percent + "%)";
    if (payload.percent >= 100) {
      setTimeout(close, 1500); // Auto-close when done
    }
  });
}

export function confirmModal(title, body, onYes) {
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.innerHTML = `<div class="modal">
    <div class="modal-head">${esc(title)}<span class="x">${icon.x}</span></div>
    <div class="modal-body" style="color:var(--text-secondary);font-size:13px;">${body}</div>
    <div class="modal-foot">
      <button class="btn" data-m="cancel">Cancel</button>
      <button class="btn danger" data-m="ok">Remove</button>
    </div></div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.onclick = (e) => { if (e.target === ov) close(); };
  ov.querySelector(".x").onclick = close;
  ov.querySelector('[data-m="cancel"]').onclick = close;
  ov.querySelector('[data-m="ok"]').onclick = async () => { close(); await onYes(); };
}

export function promptModal(title, initial, onOk, { placeholder = "", mono = false, hint = "" } = {}) {
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.innerHTML = `<div class="modal">
    <div class="modal-head">${esc(title)}<span class="x">${icon.x}</span></div>
    <div class="modal-body">
      <input class="input ${mono ? "mono" : ""}" id="pm-input" value="${esc(initial)}" placeholder="${esc(placeholder)}">
      ${hint ? `<div style="color:var(--text-muted);font-size:12px;margin-top:8px;">${esc(hint)}</div>` : ""}
    </div>
    <div class="modal-foot">
      <button class="btn" data-m="cancel">Cancel</button>
      <button class="btn primary" data-m="ok">OK</button>
    </div></div>`;
  document.body.appendChild(ov);
  const input = ov.querySelector("#pm-input");
  const close = () => ov.remove();
  const ok = async () => { const v = input.value; close(); await onOk(v); };
  ov.onclick = (e) => { if (e.target === ov) close(); };
  ov.querySelector(".x").onclick = close;
  ov.querySelector('[data-m="cancel"]').onclick = close;
  ov.querySelector('[data-m="ok"]').onclick = ok;
  input.onkeydown = (e) => { if (e.key === "Enter") ok(); if (e.key === "Escape") close(); };
  setTimeout(() => { input.focus(); input.select(); }, 30);
}
