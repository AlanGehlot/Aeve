// views/memory.js — the Memory POPUP: what Aeve has remembered (the SQLite
// store the engine writes after every task), search over it, view/delete
// entries, learned standing instructions (AEVE_RULES.md), and whether the
// optional semantic search stack is installed.
import { icon } from "../icons.js";
import { toast, esc } from "../store.js";
import { api } from "../api.js";

export async function openMemoryModal() {
  if (document.getElementById("memory-modal")) return;
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.id = "memory-modal";
  ov.innerHTML = `<div class="modal" style="width:min(680px,94vw);">
    <div class="modal-head">${icon.memory}<span>Memory</span>
      <span id="mem-chips" style="display:flex;gap:6px;margin-left:6px;"></span>
      <span class="x">${icon.x}</span></div>
    <div class="modal-body" id="mem-body" style="min-height:280px;">
      <div class="empty" style="padding:40px 0"><span class="spinner"></span></div>
    </div>
    <div class="modal-foot"><button class="btn" data-m="close">Close</button></div>
  </div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.onclick = (e) => { if (e.target === ov) close(); };
  ov.querySelector(".x").onclick = close;
  ov.querySelector('[data-m="close"]').onclick = close;

  let status;
  try { status = await api.memoryStatus(); }
  catch (e) {
    ov.querySelector("#mem-body").innerHTML =
      `<div class="empty">${icon.alert}<h2>Memory unavailable</h2><div>${esc(e.message)}</div></div>`;
    return;
  }

  ov.querySelector("#mem-chips").innerHTML = `
    <span class="chip ${status.store_ok ? "ok" : "err"}">${status.store_ok ? "store on" : "store error"}</span>
    <span class="chip">${status.entries} memories</span>
    <span class="chip ${status.semantic ? "ok" : "warn"}">${status.semantic ? "semantic on" : "keyword only"}</span>`;

  ov.querySelector("#mem-body").innerHTML = `
    ${status.enable_hint ? `<div class="mem-hint">${icon.alert}<span>${esc(status.enable_hint)}</span></div>` : ""}
    <div class="mem-folder">
      ${icon.folder}
      <span class="path" title="${esc(status.folder || "")}">${esc(status.folder || "")}</span>
      <span class="chip">${(status.files || []).length} file${(status.files || []).length === 1 ? "" : "s"}</span>
      <button class="btn sm" id="mem-open-folder">${icon.explorer} Open folder</button>
    </div>
    <div class="mem-search">
      <input class="input" id="mem-q" placeholder="Search memories…">
    </div>
    <div id="mem-list" class="mem-list"></div>
    ${status.rules?.length ? `
      <div class="set-group" style="margin:18px 0 0;">
        <h3>Standing instructions</h3>
        <p>Learned from your messages, applied to every task (AEVE_RULES.md).</p>
        <div class="mem-rules">${status.rules.map(r => `<div class="mem-rule">${esc(r)}</div>`).join("")}</div>
      </div>` : ""}`;

  ov.querySelector("#mem-open-folder").onclick = async () => {
    try { await api.memoryOpenFolder(); }
    catch (e) { toast("Could not open folder: " + e.message); }
  };

  const list = ov.querySelector("#mem-list");
  const q = ov.querySelector("#mem-q");
  let timer = null;
  q.oninput = () => { clearTimeout(timer); timer = setTimeout(() => load(q.value.trim()), 250); };

  async function load(query = "") {
    list.innerHTML = `<div style="padding:20px;display:flex;justify-content:center;"><span class="spinner"></span></div>`;
    let entries = [];
    try { entries = (await api.memoryEntries(query)).entries; } catch {}
    if (!entries.length) {
      list.innerHTML = `<div style="color:var(--text-muted);font-size:13px;padding:18px 4px;">
        ${query ? "No memories match." : "Nothing remembered yet — finish a task and it will appear here."}</div>`;
      return;
    }
    list.innerHTML = entries.map(e => `
      <div class="mem-entry" data-id="${e.id}">
        <div class="mem-entry-head">
          <span class="chip">#${e.id}</span>
          <span class="mem-summary">${esc(e.summary || "(no summary)")}</span>
          <span class="row-btn danger" data-del="${e.id}" title="Forget">${icon.trash}</span>
          <span class="t-chev" style="display:flex;">${icon.chevron}</span>
        </div>
        ${e.tags || e.file ? `<div class="mem-tags">${e.file ? `📄 memory/${esc(e.file)}` : ""}${e.file && e.tags ? " · " : ""}${esc(e.tags || "")}</div>` : ""}
        <div class="mem-raw" hidden></div>
      </div>`).join("");

    list.querySelectorAll(".mem-entry-head").forEach(h => h.onclick = async (ev) => {
      if (ev.target.closest("[data-del]")) return;
      const entry = h.closest(".mem-entry");
      const raw = entry.querySelector(".mem-raw");
      entry.classList.toggle("open");
      raw.hidden = !raw.hidden;
      if (!raw.hidden && !raw.dataset.loaded) {
        raw.dataset.loaded = "1";
        raw.innerHTML = `<div style="padding:8px;"><span class="spinner"></span></div>`;
        try {
          const full = await api.memoryEntry(entry.dataset.id);
          raw.innerHTML = `<pre>${esc(full.raw_content || "(empty)")}</pre>`;
        } catch (e) { raw.innerHTML = `<pre>${esc(e.message)}</pre>`; }
      }
    });
    list.querySelectorAll("[data-del]").forEach(b => b.onclick = async (ev) => {
      ev.stopPropagation();
      try {
        await api.memoryDelete(b.dataset.del);
        b.closest(".mem-entry").remove();
        toast("Memory forgotten");
      } catch (e) { toast(e.message); }
    });
  }
  load();
}
