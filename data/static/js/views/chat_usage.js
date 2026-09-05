// views/chat_usage.js — the token-usage popover. A single shared popover node,
// reused by every assistant message, reveals the per-phase token / cost numbers
// (recorded by budget.py, attached to the message as `usage`) on hover. Split
// out of chat.js (A18) as a self-contained unit — no shared module state — so
// chat.js just imports usageHasData / usageButton and calls them as before.
import { esc } from "../store.js";
import { icon } from "../icons.js";

// ---- token-usage popover ---------------------------------------------------
// The engine records per-phase token/cost numbers for every run (budget.py) and
// the server attaches them to the assistant message as `usage`. One shared
// popover — a single node reused by every message — reveals them on hover, so
// the reply itself stays clean instead of carrying a wall of numbers.
const PHASE_LABEL = {
  triage: "Routing", chat: "Replying", memory: "Recalling", retrieval: "Finding relevant code",
  web: "Searching the web",
  diagnose: "Diagnosing",
  research: "Researching", planning: "Planning",
  tradeoff: "Weighing options", execution: "Executing", "build-check": "Checking it runs",
  verify: "Verifying", completion: "Checking it's complete",
  git: "Committing", saving: "Saving memory", run: "Run",
};
const nfmt = (n) => Number(n || 0).toLocaleString();
const fmtUsd = (u) => !u ? "" : (u < 1 ? `$${u.toFixed(4)}` : `$${u.toFixed(2)}`);
const fmtSecs = (s) => s == null ? "" :
  (s >= 60 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${s < 10 ? s.toFixed(1) : Math.round(s)}s`);

export function usageHasData(u) {
  return !!u && !!(u.tokens || u.input_tokens || u.output_tokens ||
                   (u.phases && Object.keys(u.phases).length));
}

function usagePopoverHTML(u) {
  const cached = u.cached_tokens || 0;
  const freshIn = Math.max(0, (u.input_tokens || 0) - cached);
  const rows = Object.entries(u.phases || {})
    .filter(([, p]) => p && (p.calls || p.prompt || p.completion || p.seconds))
    .map(([name, p]) => `<div class="tk-phase">
        <span class="tk-ph-name">${esc(PHASE_LABEL[name] || name)}</span>
        <span class="tk-ph-secs">${p.seconds ? esc(fmtSecs(p.seconds)) : ""}</span>
        <span class="tk-ph-tok">${nfmt(p.prompt)}<span class="tk-arrow">→</span>${nfmt(p.completion)}</span>
      </div>`).join("");
  const cost = u.usd ? fmtUsd(u.usd) : (u.unpriced_models?.length ? "unpriced" : "");
  const foot = [u.calls ? `${u.calls} call${u.calls !== 1 ? "s" : ""}` : "",
                u.seconds ? fmtSecs(u.seconds) : ""].filter(Boolean).join(" · ");
  return `<div class="tk-head">
      <span class="tk-total">${nfmt(u.tokens)} tokens</span>
      ${cost ? `<span class="tk-cost">${esc(cost)}</span>` : ""}
    </div>
    <div class="tk-io">
      <div class="tk-io-cell"><span class="tk-k">input</span><span class="tk-v">${nfmt(u.input_tokens)}</span></div>
      <div class="tk-io-cell"><span class="tk-k">output</span><span class="tk-v">${nfmt(u.output_tokens)}</span></div>
    </div>
    ${cached ? `<div class="tk-cached">${nfmt(freshIn)} fresh · ${nfmt(cached)} cached</div>` : ""}
    ${rows ? `<div class="tk-phases">${rows}</div>` : ""}
    ${(foot || u.stop_reason) ? `<div class="tk-foot">${esc(foot)}${u.stop_reason
        ? `<div class="tk-stop">${esc(u.stop_reason)}</div>` : ""}</div>` : ""}`;
}

let _tkPop = null, _tkHideT = null, _tkAnchor = null;
function tkEl() {
  if (_tkPop) return _tkPop;
  _tkPop = document.createElement("div");
  _tkPop.className = "tk-pop";
  _tkPop.addEventListener("mouseenter", () => clearTimeout(_tkHideT));
  _tkPop.addEventListener("mouseleave", tkHide);
  document.body.appendChild(_tkPop);
  return _tkPop;
}
function tkPlace() {
  if (!_tkPop || !_tkAnchor) return;
  const r = _tkAnchor.getBoundingClientRect();
  const pw = _tkPop.offsetWidth, ph = _tkPop.offsetHeight;
  const left = Math.min(Math.max(8, r.left - 4), window.innerWidth - pw - 8);
  let top = r.top - ph - 8;
  if (top < 8) top = r.bottom + 8;          // flip below when there's no room above
  _tkPop.style.left = `${Math.round(left)}px`;
  _tkPop.style.top = `${Math.round(top)}px`;
}
function tkShow(anchor, usage) {
  clearTimeout(_tkHideT);
  const el = tkEl();
  _tkAnchor = anchor;
  el.innerHTML = usagePopoverHTML(usage);
  el.classList.add("show");
  tkPlace();
}
function tkHide() {
  clearTimeout(_tkHideT);
  _tkHideT = setTimeout(() => _tkPop && _tkPop.classList.remove("show"), 140);
}
window.addEventListener("scroll", () => { if (_tkPop?.classList.contains("show")) tkPlace(); }, true);
window.addEventListener("resize", () => { if (_tkPop?.classList.contains("show")) tkPlace(); });

export function usageButton(usage) {
  const b = document.createElement("button");
  b.className = "ma-btn"; b.type = "button";
  b.dataset.act = "usage";
  b.title = "Token usage"; b.setAttribute("aria-label", "Token usage");
  b.innerHTML = icon.coins;
  b.addEventListener("mouseenter", () => tkShow(b, usage));
  b.addEventListener("mouseleave", tkHide);
  b.addEventListener("focus", () => tkShow(b, usage));
  b.addEventListener("blur", tkHide);
  return b;
}
