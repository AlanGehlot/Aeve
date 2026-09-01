// views/filepanel.js — the right-side read-only code viewer. Opens next to the
// chat when a file is clicked in the sidebar explorer. Multiple files stay open
// as tabs; the header shows the active file's directory, and clicking that
// directory drops down the other files in the same folder so you can hop
// between siblings without going back to the tree. Syntax highlighting by
// PrismJS (MIT, bundled at /static/vendor/prism.js — no CDN dependency); token
// colours come from theme.css so it follows dark/light and custom themes.
import { icon } from "../icons.js";
import { toast, esc } from "../store.js";
import { api } from "../api.js";

// server language id -> prism grammar
const PRISM_LANG = {
  python: "python", javascript: "javascript", typescript: "typescript",
  html: "markup", xml: "markup", css: "css", json: "json", markdown: "markdown",
  c: "c", cpp: "cpp", java: "java", rust: "rust", go: "go", ruby: "ruby",
  toml: "toml", yaml: "yaml", sql: "sql", shell: "bash", php: "php",
};

// Open files, in tab order. Each: {root, rootName, path, name, content,
// language, loading, error}. `active` indexes the one on screen.
let tabs = [];
let active = -1;
let dirMenu = null;               // the open sibling dropdown, if any

const panel = () => document.getElementById("file-panel");
const keyOf = (root, path) => root + "::" + path;
const dirOf = (p) => (p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "");
const baseOf = (p) => p.split("/").pop();

export async function openFilePanel({ root = 0, rootName = "", path }) {
  const p = panel();
  if (!p || !path) return;
  p.hidden = false;

  // already open → just bring its tab forward
  const at = tabs.findIndex(t => keyOf(t.root, t.path) === keyOf(root, path));
  if (at >= 0) { active = at; render(); return; }

  // add a loading tab immediately, so the tab bar reacts even on a slow read
  const tab = { root, rootName, path, name: baseOf(path), loading: true };
  tabs.push(tab);
  active = tabs.length - 1;
  render();

  try {
    const f = await api.fileContent(path, root);
    tab.content = f.content;
    tab.language = f.language;
  } catch (e) {
    tab.error = e.message;
  } finally {
    tab.loading = false;
    // only repaint if this tab is still the one showing
    if (tabs[active] === tab) render();
  }
}

export function closeFilePanel() {
  closeDirMenu();
  tabs = [];
  active = -1;
  const p = panel();
  if (p) { p.hidden = true; p.innerHTML = ""; }
  document.querySelectorAll(".sidebar .trow.active").forEach(x => x.classList.remove("active"));
}

function closeTab(i) {
  tabs.splice(i, 1);
  if (!tabs.length) { closeFilePanel(); return; }
  // keep a sensible neighbour selected
  if (i < active) active -= 1;
  if (active > tabs.length - 1) active = tabs.length - 1;
  render();
}

function highlight(content, language) {
  const P = window.Prism;
  const g = PRISM_LANG[language] || null;
  if (g && P?.languages?.[g]) {
    try { return { html: P.highlight(content, P.languages[g], g), g }; }
    catch { return { html: esc(content), g }; }
  }
  return { html: esc(content), g };
}

function render() {
  const p = panel();
  if (!p) return;
  closeDirMenu();
  if (!tabs.length) { closeFilePanel(); return; }
  if (active < 0 || active >= tabs.length) active = tabs.length - 1;
  const t = tabs[active];

  const tabBar = tabs.map((tb, i) => `
    <div class="fp-tab ${i === active ? "active" : ""}" data-tab="${i}" title="${esc(tb.path)}">
      ${icon.fileCode}
      <span class="fp-tab-name">${esc(tb.name)}</span>
      <span class="fp-tab-x" data-close="${i}" title="Close tab">${icon.x}</span>
    </div>`).join("");

  const dir = dirOf(t.path);
  const dirLabel = dir || (t.rootName ? t.rootName : "/");

  let bodyHtml, lineCount = 0;
  if (t.loading) {
    bodyHtml = `<div class="empty" style="padding:30px;"><span class="spinner"></span></div>`;
  } else if (t.error) {
    bodyHtml = `<div class="empty">${icon.alert}<h2>Could not open file</h2><div>${esc(t.error)}</div></div>`;
  } else {
    const lines = t.content.split("\n");
    lineCount = lines.length;
    const { html, g } = highlight(t.content, t.language);
    const gutter = lines.map((_, i) => i + 1).join("\n");
    bodyHtml = `
      <div class="fp-scroll">
        <pre class="fp-gutter">${gutter}</pre>
        <pre class="fp-code"><code class="language-${g || "none"}">${html}</code></pre>
      </div>`;
  }

  p.innerHTML = `
    <div class="fp-tabs" id="fp-tabs">${tabBar}</div>
    <div class="fp-head">
      ${icon.fileCode}
      <span class="fp-title" title="${esc(t.path)}">${esc(t.name)}</span>
      <button class="fp-dir" id="fp-dir" title="Files in this folder">
        ${icon.folder}<span class="fp-dir-label">${esc(dirLabel)}</span>${icon.chevD}
      </button>
      ${t.language ? `<span class="chip">${esc(t.language)}</span>` : ""}
      ${t.rootName && t.root > 0 ? `<span class="chip info" title="Folder">${esc(t.rootName)}</span>` : ""}
      <span class="fp-btn" data-fp="copy" title="Copy contents">${icon.copy}</span>
      <span class="fp-btn" data-fp="close" title="Close panel">${icon.x}</span>
    </div>
    <div class="fp-body">${bodyHtml}</div>
    <div class="fp-foot">${t.error ? "error" : `${lineCount} lines · read-only`}</div>`;

  p.querySelectorAll(".fp-tab").forEach(el => {
    el.onclick = (e) => {
      if (e.target.closest("[data-close]")) return;
      active = +el.dataset.tab; render();
    };
  });
  p.querySelectorAll("[data-close]").forEach(el => {
    el.onclick = (e) => { e.stopPropagation(); closeTab(+el.dataset.close); };
  });
  p.querySelector('[data-fp="close"]').onclick = closeFilePanel;
  p.querySelector('[data-fp="copy"]').onclick = async () => {
    if (!t.content) return;
    try { await navigator.clipboard.writeText(t.content); toast("Copied"); }
    catch { toast("Copy failed"); }
  };
  p.querySelector("#fp-dir").onclick = () => toggleDirMenu(p.querySelector("#fp-dir"), t);

  p.querySelector(".fp-tab.active")?.scrollIntoView({ block: "nearest", inline: "nearest" });
}

// ---- sibling-files dropdown -------------------------------------------------
function closeDirMenu() {
  if (!dirMenu) return;
  dirMenu.remove();
  dirMenu = null;
  document.removeEventListener("click", onDocClick, true);
}

function onDocClick(e) {
  if (dirMenu && !dirMenu.contains(e.target) && !e.target.closest("#fp-dir")) closeDirMenu();
}

async function toggleDirMenu(anchor, t) {
  if (dirMenu) { closeDirMenu(); return; }
  const menu = document.createElement("div");
  menu.className = "menu fp-dir-menu";
  menu.innerHTML = `<div class="menu-item" style="pointer-events:none;color:var(--text-muted)">
    <span class="spinner" style="width:13px;height:13px;border-width:1.5px;"></span> Loading…</div>`;
  document.body.appendChild(menu);
  dirMenu = menu;
  placeMenu(menu, anchor);
  document.addEventListener("click", onDocClick, true);

  let names = [];
  try { names = await siblingFiles(t.root, t.path); } catch {}
  if (dirMenu !== menu) return;                 // closed while loading

  const dir = dirOf(t.path);
  if (!names.length) {
    menu.innerHTML = `<div class="menu-item" style="pointer-events:none;color:var(--text-muted)">No files in this folder</div>`;
    placeMenu(menu, anchor);
    return;
  }
  menu.innerHTML =
    `<div class="menu-head">${esc(dir || t.rootName || "/")}</div>` +
    names.map(nm => {
      const sp = dir ? dir + "/" + nm : nm;
      const cur = sp === t.path;
      return `<div class="menu-item" data-open="${esc(sp)}" title="${esc(sp)}">
        ${icon.fileCode}<span class="mi-label">${esc(nm)}</span>
        ${cur ? `<span class="hint">open</span>` : ""}</div>`;
    }).join("");
  menu.querySelectorAll("[data-open]").forEach(el => {
    el.onclick = () => {
      const sp = el.dataset.open;
      closeDirMenu();
      openFilePanel({ root: t.root, rootName: t.rootName, path: sp });
    };
  });
  placeMenu(menu, anchor);
}

function placeMenu(menu, anchor) {
  const r = anchor.getBoundingClientRect();
  const mw = menu.offsetWidth, mh = menu.offsetHeight;
  let left = Math.min(r.left, window.innerWidth - mw - 8);
  let top = r.bottom + 4;
  if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 4);
  menu.style.left = `${Math.max(8, Math.round(left))}px`;
  menu.style.top = `${Math.round(top)}px`;
}

// Walk the explorer tree down to the file's directory and return its file
// names. The tree is {name, type:'dir', children:[…]} / {name, type:'file'}.
async function siblingFiles(root, path) {
  const data = await api.explorer();
  const roots = data.roots || [];
  const rootNode = roots.find(r => r.root === root) || roots[root];
  if (!rootNode) return [];
  const segs = path.split("/");
  segs.pop();                                   // drop the filename
  let nodes = rootNode.files || [];
  for (const seg of segs) {
    const d = nodes.find(n => n.type === "dir" && n.name === seg);
    if (!d) return [];                          // e.g. deeper than the tree depth cap
    nodes = d.children || [];
  }
  return nodes.filter(n => n.type === "file").map(n => n.name);
}
