// store.js — app state + a tiny event bus. No framework; views subscribe
// to the keys they care about and re-render on change. pub/sub channels carry
// high-frequency live events (SSE) so views can append incrementally instead
// of re-rendering the world.
const listeners = {};
const channels = {};

export const state = {
  view: "chat",              // chat | explorer | customize | settings
  projects: [], activeProject: null,
  conversations: [], activeConvo: null,
  messages: [], busy: false,
  task: null,                // {prompt, started_at, conversation_id, ...} while running
  liveEvents: [],            // timeline of the task in flight
  question: null,            // pending human-in-the-loop question payload
  changes: null,             // {files, added, removed} for the active project
  connected: false,          // SSE link up
  settings: null,            // cached /api/settings
  tree: [], openFile: null,
};

export function on(key, fn) { (listeners[key] ||= []).push(fn); }
export function set(patch) {
  const changed = [];
  for (const k in patch) { if (state[k] !== patch[k]) { state[k] = patch[k]; changed.push(k); } }
  for (const k of changed) (listeners[k] || []).forEach(fn => fn(state[k], state));
}
export function emit(key) { (listeners[key] || []).forEach(fn => fn(state[key], state)); }

export function sub(channel, fn) {
  (channels[channel] ||= []).push(fn);
  return () => { channels[channel] = (channels[channel] || []).filter(f => f !== fn); };
}
export function pub(channel, data) { (channels[channel] || []).forEach(fn => fn(data)); }

// live-event API — the ONLY place state.liveEvents is mutated. Each helper
// mutates the in-flight timeline AND publishes the "live" channel in one step,
// so no caller has to remember to do both. Payload shapes are unchanged so
// existing subscribers keep working: pushLive publishes the discrete event,
// resetLive/replaceLive publish the {type:"__replace"} sentinel.
export function pushLive(ev) { state.liveEvents.push(ev); pub("live", ev); }
export function resetLive() { state.liveEvents = []; pub("live", { type: "__replace" }); }
export function replaceLive(list) { state.liveEvents = list || []; pub("live", { type: "__replace" }); }

export function toast(msg) {
  let el = document.querySelector(".toast");
  if (!el) { el = document.createElement("div"); el.className = "toast"; document.body.appendChild(el); }
  el.textContent = msg; el.classList.add("show");
  clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove("show"), 2400);
}

export const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[c]));
