// views/customize.js — live theme editor built from theme.js TOKENS, plus
// one-click presets. Everything here writes a CSS variable immediately, so the
// whole app restyles as you drag. Persistence is automatic (localStorage);
// colours also sync to the backend on "Save".
import { TOKENS, PRESETS, getVar, setVar, getScheme, setScheme, resetTheme, saveToBackend, applyPreset } from "../theme.js";
import { toast } from "../store.js";

export function renderCustomize(el) {
  const groups = {};
  for (const [name, def] of Object.entries(TOKENS)) (groups[def.group] ||= []).push([name, def]);

  el.innerHTML = `<div class="customize"><div class="cols">
    <div class="cust-group">
      <h3>Presets</h3><p>A starting point — pick one, then fine-tune anything below.</p>
      <div class="preset-grid">
        ${PRESETS.map((p, i) => `
          <div class="preset-card" data-preset="${i}">
            <div class="swatches">${presetSwatches(p)}</div>
            <div class="p-name">${p.name}</div><div class="p-sub">${p.sub}</div>
          </div>`).join("")}
      </div>
    </div>
    <div class="cust-group">
      <h3>Appearance</h3><p>Change anything. It updates instantly and is remembered.</p>
      <div class="scheme-toggle">
        <button class="btn ${getScheme()==="dark"?"active":""}" data-scheme="dark">Dark</button>
        <button class="btn ${getScheme()==="light"?"active":""}" data-scheme="light">Light</button>
      </div>
    </div>
    ${Object.entries(groups).map(([g, rows]) => `
      <div class="cust-group"><h3>${g}</h3>
        ${rows.map(([name, def]) => row(name, def)).join("")}
      </div>`).join("")}
    <div class="cust-actions">
      <button class="btn primary" id="save-theme">Save</button>
      <button class="btn" id="reset-theme">Reset to default</button>
    </div>
  </div></div>`;

  el.querySelectorAll("[data-preset]").forEach(c => c.onclick = () => {
    applyPreset(PRESETS[+c.dataset.preset]);
    renderCustomize(el);
    toast(`${PRESETS[+c.dataset.preset].name} applied`);
  });
  el.querySelectorAll("[data-scheme]").forEach(b => b.onclick = () => {
    setScheme(b.dataset.scheme); renderCustomize(el);
  });
  el.querySelectorAll("[data-token]").forEach(inp => {
    const name = inp.dataset.token, def = TOKENS[name];
    inp.oninput = () => {
      const v = def.type==="range" ? inp.value + (def.unit||"") : inp.value;
      setVar(name, v);
      const valEl = el.querySelector(`[data-val="${name}"]`); if (valEl) valEl.textContent = v;
    };
  });
  el.querySelector("#save-theme").onclick = async () => { await saveToBackend(); toast("Theme saved"); };
  el.querySelector("#reset-theme").onclick = () => { resetTheme(); renderCustomize(el); toast("Reset to default"); };
}

function presetSwatches(p) {
  const dark = p.scheme === "dark";
  const v = (k, fallback) => p.vars[k] || fallback;
  const cols = dark
    ? [v("--bg-dark","#0a0c10"), v("--bg-main","#12151b"), v("--bg-elevated","#171b23"), v("--accent","#d97757")]
    : ["#e9ebef", "#ffffff", "#f7f8fa", v("--accent","#d97757")];
  return cols.map(c => `<span style="background:${c}"></span>`).join("");
}

function row(name, def) {
  const cur = getVar(name);
  let control;
  if (def.type === "color") {
    control = `<input type="color" data-token="${name}" value="${toHex(cur)}">`;
  } else if (def.type === "select") {
    control = `<select class="input" data-token="${name}">${def.options.map(o =>
      `<option value='${o}' ${o===cur?"selected":""}>${o.split(",")[0].replace(/["']/g,"")}</option>`).join("")}</select>`;
  } else {
    const num = parseFloat(cur) || def.min;
    control = `<span class="val" data-val="${name}">${cur}</span>
      <input type="range" data-token="${name}" min="${def.min}" max="${def.max}" step="${def.step}" value="${num}">`;
  }
  return `<div class="cust-row"><label>${def.label}</label>${control}</div>`;
}
function toHex(c) {
  c = (c||"").trim(); if (c.startsWith("#")) return c.length===4 ? "#"+[...c.slice(1)].map(x=>x+x).join("") : c;
  const m = c.match(/\d+/g); if (!m) return "#000000";
  return "#" + m.slice(0,3).map(n => (+n).toString(16).padStart(2,"0")).join("");
}
