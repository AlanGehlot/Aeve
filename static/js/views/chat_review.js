// views/chat_review.js — the "Review changes" modal and its diff renderer.
// A full-screen overlay lists every changed file with a lazily-loaded diff
// table. Split out of chat.js (A18) as a self-contained unit — no shared
// module state — so chat.js just imports openReview and calls it as before.
import { state, set, toast, esc } from "../store.js";
import { api } from "../api.js";
import { icon } from "../icons.js";

export async function openReview(focusPath) {
  if (!state.activeProject) return;
  let ch = state.changes;
  try { ch = await api.changes(state.activeProject.id); set({ changes: ch }); } catch {}
  if (!ch?.files?.length) { toast("No changes to review"); return; }

  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.innerHTML = `<div class="modal wide">
    <div class="modal-head">${icon.diff}
      <span>${ch.files.length} file${ch.files.length > 1 ? "s" : ""} changed</span>
      <span class="chip"><span class="stat-add">+${ch.added}</span> <span class="stat-del">−${ch.removed}</span></span>
      <span class="x">${icon.x}</span></div>
    <div class="modal-body" id="rev-body">
      ${ch.files.map(f => `
        <div class="rev-file" data-path="${esc(f.path)}">
          <div class="rev-file-head">
            <span class="chev">${icon.chevron}</span>
            <span style="flex:1;overflow:hidden;text-overflow:ellipsis;">${esc(f.path)}</span>
            <span class="tag ${f.status}" style="font-size:9.5px;font-weight:640;text-transform:uppercase;
              padding:1px 6px;border-radius:5px;background:var(--${f.status === "new" ? "success" : "warn"}-soft);
              color:var(--${f.status === "new" ? "success" : "warn"});">${f.status}</span>
            <span class="stat-add">+${f.added}</span><span class="stat-del">−${f.removed}</span>
          </div>
          <div class="rev-file-body"></div>
        </div>`).join("")}
    </div>
    <div class="modal-foot"><button class="btn" data-m="close">Close</button></div>
  </div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.onclick = (e) => { if (e.target === ov) close(); };
  ov.querySelector(".x").onclick = close;
  ov.querySelector('[data-m="close"]').onclick = close;

  const loadDiff = async (fileEl) => {
    const body = fileEl.querySelector(".rev-file-body");
    if (body.dataset.loaded) return;
    body.dataset.loaded = "1";
    body.innerHTML = `<div style="padding:14px;color:var(--text-muted);font-size:12px;">Loading diff…</div>`;
    try {
      const { diff } = await api.diff(state.activeProject.id, fileEl.dataset.path);
      body.innerHTML = diff ? renderDiff(diff)
        : `<div style="padding:14px;color:var(--text-muted);font-size:12px;">No textual diff (binary or unchanged).</div>`;
    } catch (e) {
      body.innerHTML = `<div style="padding:14px;color:var(--danger);font-size:12px;">${esc(e.message)}</div>`;
    }
  };
  ov.querySelectorAll(".rev-file").forEach(f => {
    f.querySelector(".rev-file-head").onclick = () => {
      f.classList.toggle("open");
      if (f.classList.contains("open")) loadDiff(f);
    };
  });
  const first = focusPath
    ? ov.querySelector(`.rev-file[data-path="${CSS.escape(focusPath)}"]`)
    : ov.querySelector(".rev-file");
  if (first) { first.classList.add("open"); loadDiff(first); first.scrollIntoView({ block: "start" }); }
}

function renderDiff(text) {
  const rows = [];
  let oldN = 0, newN = 0;
  for (const line of text.split("\n")) {
    if (line.startsWith("diff ") || line.startsWith("index ") || line.startsWith("--- ")
      || line.startsWith("+++ ") || line.startsWith("new file") || line.startsWith("deleted file")) continue;
    if (line.startsWith("@@")) {
      const m = line.match(/@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (m) { oldN = +m[1]; newN = +m[2]; }
      rows.push(`<tr class="hunk"><td class="lno"></td><td class="lno"></td><td>${esc(line)}</td></tr>`);
      continue;
    }
    if (line.startsWith("+")) {
      rows.push(`<tr class="add"><td class="lno"></td><td class="lno">${newN++}</td><td>${esc(line.slice(1)) || " "}</td></tr>`);
    } else if (line.startsWith("-")) {
      rows.push(`<tr class="del"><td class="lno">${oldN++}</td><td class="lno"></td><td>${esc(line.slice(1)) || " "}</td></tr>`);
    } else {
      rows.push(`<tr class="ctx"><td class="lno">${oldN++}</td><td class="lno">${newN++}</td><td>${esc(line.replace(/^ /, "")) || " "}</td></tr>`);
    }
  }
  return `<table class="difftable">${rows.join("")}</table>`;
}
