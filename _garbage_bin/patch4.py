import sys
content = open(r'd:\Aeve\static\js\sidebar.js', 'r', encoding='utf-8').read()

info_modal = '''export function infoModal(title, body) {
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.innerHTML = `<div class="modal">
    <div class="modal-head">${esc(title)}<span class="x">${icon.x}</span></div>
    <div class="modal-body" style="color:var(--text-secondary);font-size:13px;line-height:1.4;">
      <div style="display:flex;align-items:center;gap:12px;margin-bottom:12px;">
        <div class="spinner" style="width:16px;height:16px;border:2px solid var(--accent);border-right-color:transparent;border-radius:50%;animation:spin 0.75s linear infinite;"></div>
        <strong>${esc(title)}</strong>
      </div>
      ${body}
    </div>
    <div class="modal-foot">
      <button class="btn primary" data-m="ok">Got it</button>
    </div></div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.onclick = (e) => { if (e.target === ov) close(); };
  ov.querySelector(".x").onclick = close;
  ov.querySelector('[data-m="ok"]').onclick = close;
}
'''
if 'function infoModal' not in content:
    content = content.replace('export function confirmModal', info_modal + '\nexport function confirmModal')

content = content.replace('toast(`Project added`);', 'infoModal("Project Added", "Processing project might take time, please grab a coffee in the mean time. The graph is being built in the background so latency of responses will be slower initially.");')

with open(r'd:\Aeve\static\js\sidebar.js', 'w', encoding='utf-8') as f:
    f.write(content)

print("Done patching UI")
