// theme.js — the customization engine.
//
// v3: dark and light keep SEPARATE override sets. A dark preset (Midnight,
// Forest…) lives in the dark slot, a light preset in the light slot, and the
// sun/moon toggle swaps between the two without dark surface colours bleeding
// into light mode (the v2 bug). Custom token edits apply to whichever scheme
// is active. Everything persists to localStorage; the seven colours the
// backend understands are mirrored to /api/theme on "Save".
import { api } from "./api.js";

const STORE_KEY = "aeve.theme.v3";

// token -> {label, type, group, min?, max?, step?, unit?, options?}
export const TOKENS = {
  // colours
  "--bg-dark":       {label:"Window",        type:"color", group:"Surfaces"},
  "--bg-sidebar":    {label:"Sidebar",       type:"color", group:"Surfaces"},
  "--bg-main":       {label:"Main",          type:"color", group:"Surfaces"},
  "--bg-elevated":   {label:"Cards",         type:"color", group:"Surfaces"},
  "--bg-hover":      {label:"Hover",         type:"color", group:"Surfaces"},
  "--bg-active":     {label:"Selected",      type:"color", group:"Surfaces"},
  "--text-primary":  {label:"Text",          type:"color", group:"Text"},
  "--text-secondary":{label:"Text muted",    type:"color", group:"Text"},
  "--text-muted":    {label:"Text faint",    type:"color", group:"Text"},
  "--border":        {label:"Borders",       type:"color", group:"Text"},
  "--accent":        {label:"Accent",        type:"color", group:"Text"},
  // typography
  "--font-ui":   {label:"UI font",   type:"select", group:"Typography",
                  options:['"Inter", sans-serif','"SF Pro", sans-serif','"Segoe UI", sans-serif','"Roboto", sans-serif','system-ui, sans-serif','"Georgia", serif']},
  "--font-mono": {label:"Code font", type:"select", group:"Typography",
                  options:['"JetBrains Mono", monospace','"SF Mono", monospace','"Consolas", monospace','"Fira Code", monospace','"Cascadia Code", monospace']},
  "--font-size":  {label:"Text size",   type:"range", group:"Typography", min:11, max:18, step:.5, unit:"px"},
  "--line-height":{label:"Line height", type:"range", group:"Typography", min:1.2, max:2, step:.05, unit:""},
  "--font-weight":{label:"Text weight", type:"range", group:"Typography", min:300, max:600, step:20, unit:""},
  // shape
  "--radius":       {label:"Corner radius", type:"range", group:"Shape & density", min:0, max:22, step:1, unit:"px"},
  "--space":        {label:"Spacing",       type:"range", group:"Shape & density", min:4, max:14, step:1, unit:"px"},
  "--sidebar-width":{label:"Sidebar width", type:"range", group:"Shape & density", min:200, max:360, step:4, unit:"px"},
  "--composer-max": {label:"Chat width",    type:"range", group:"Shape & density", min:560, max:1000, step:20, unit:"px"},
  "--speed":        {label:"Animation",     type:"range", group:"Shape & density", min:0, max:400, step:20, unit:"ms"},
};

// Preset themes. Each belongs to ONE scheme and fills that scheme's slot.
export const PRESETS = [
  { name:"Aeve dusk",  sub:"default dark", scheme:"dark", vars:{} },
  { name:"Midnight",   sub:"blue-black",   scheme:"dark", vars:{
      "--bg-dark":"#070a12","--bg-sidebar":"#0a0e18","--bg-main":"#0d1220","--bg-elevated":"#111828",
      "--bg-hover":"#161e31","--bg-active":"#1d2740","--border":"#1b2336","--accent":"#7aa2f7" } },
  { name:"Graphite",   sub:"neutral gray", scheme:"dark", vars:{
      "--bg-dark":"#0d0d0f","--bg-sidebar":"#121214","--bg-main":"#161618","--bg-elevated":"#1b1b1e",
      "--bg-hover":"#212124","--bg-active":"#2a2a2e","--border":"#242428","--accent":"#c9a26f" } },
  { name:"Forest",     sub:"deep green",   scheme:"dark", vars:{
      "--bg-dark":"#0a0f0c","--bg-sidebar":"#0d1310","--bg-main":"#101714","--bg-elevated":"#141c18",
      "--bg-hover":"#1a231e","--bg-active":"#223028","--border":"#1e2a24","--accent":"#5cba7d" } },
  { name:"Paper",      sub:"default light", scheme:"light", vars:{} },
  { name:"Linen",      sub:"warm light",    scheme:"light", vars:{
      "--bg-dark":"#efeae2","--bg-sidebar":"#f6f2ea","--bg-main":"#fffdf8","--bg-elevated":"#faf6ee",
      "--bg-hover":"#f1ece2","--bg-active":"#e8e1d3","--border":"#e5ded1","--accent":"#c96442" } },
];

// ---- internal state ---------------------------------------------------------
let sets = { dark: {}, light: {} };     // scheme -> {token: value}

function root() { return document.documentElement; }
export function getVar(name) { return getComputedStyle(root()).getPropertyValue(name).trim(); }
export function getScheme() { return root().getAttribute("data-scheme") || "dark"; }

function applyCurrent() {
  const scheme = getScheme();
  root().removeAttribute("style");
  for (const [k, v] of Object.entries(sets[scheme] || {})) root().style.setProperty(k, v);
}

export function setVar(name, value) {
  (sets[getScheme()] ||= {})[name] = value;
  root().style.setProperty(name, value);
  save();
}

export function setScheme(s) {
  root().setAttribute("data-scheme", s);
  applyCurrent();
  save();
}
export function toggleScheme() { setScheme(getScheme() === "dark" ? "light" : "dark"); }

export function applyPreset(preset) {
  sets[preset.scheme] = { ...(preset.vars || {}) };
  root().setAttribute("data-scheme", preset.scheme);
  applyCurrent();
  save();
}

export function resetTheme() {
  sets = { dark: {}, light: {} };
  root().setAttribute("data-scheme", "dark");
  applyCurrent();
  try { localStorage.removeItem(STORE_KEY); } catch {}
}

function save() {
  try { localStorage.setItem(STORE_KEY, JSON.stringify({ scheme: getScheme(), sets })); } catch {}
}

// map the 7 backend colours <-> our tokens
const BACKEND_MAP = {
  bg_dark:"--bg-dark", bg_main:"--bg-main", bg_hover:"--bg-hover",
  text_primary:"--text-primary", text_secondary:"--text-secondary",
  border_color:"--border", accent_blue:"--accent",
};

export async function saveToBackend() {
  const payload = {};
  for (const [k, v] of Object.entries(BACKEND_MAP)) payload[k] = getVar(v);
  try { await api.saveTheme(payload); } catch {}
}

export async function loadTheme() {
  try {
    const raw = localStorage.getItem(STORE_KEY);
    if (raw) {
      const o = JSON.parse(raw);
      if (o.sets) sets = { dark: o.sets.dark || {}, light: o.sets.light || {} };
      root().setAttribute("data-scheme", o.scheme === "light" ? "light" : "dark");
    }
  } catch {}
  applyCurrent();
  // The backend theme mirror is written on "Save" in Customize but not
  // auto-applied — themes saved by older builds would shadow the new palette.
}
