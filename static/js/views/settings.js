// views/settings.js — the Settings POPUP, tabbed: General | API keys | MCP.
// Opens over the chat. Saving hot-reloads the agent server-side.
import { icon } from "../icons.js";
import { state, set, toast, esc } from "../store.js";
import { api } from "../api.js";
import { getScheme, setScheme } from "../theme.js";
import { openMemoryModal } from "./memory.js";

//: Approval tiers, least to most permissive. Labels state what is covered —
//: "medium" would tell a user nothing about whether `git push` still prompts.
const AUTO_APPROVE_TIERS = [
  ["off",       "Off — ask me every time"],
  ["workspace", "Inside this project only"],
  ["machine",   "…and changes to this computer"],
  ["network",   "…and anything that reaches the network"],
  ["all",       "Everything else (never ask)"],
];

const AUTO_APPROVE_HELP = {
  off:       "every risky command waits for you",
  workspace: "e.g. rm -rf build, chmod +x — not sudo or git push",
  machine:   "adds sudo, systemctl, kill, mounts",
  network:   "adds git push, npm publish, ssh, pip install",
  all:       "only irreversible deletes outside this project still ask",
};

const KEY_FIELDS = [
  ["GEMINI_API_KEY",    "Gemini"],
  ["ANTHROPIC_API_KEY", "Anthropic"],
  ["OPENAI_API_KEY",    "OpenAI"],
  ["DEEPINFRA_API_KEY", "DeepInfra"],
  ["OPENROUTER_API_KEY","OpenRouter"],
  ["BRAVE_API_KEY",     "Brave Search"],
];

//: Memory-search quality tiers — shown by friendly label only, never model names. The backend
//: (GET /api/memory/semantic-tier) is the source of truth; this is only the fallback list so the
//: control still renders if that call fails.
const SEM_TIER_FALLBACK = [
  { value: "fast",     label: "Fast (less accurate)" },
  { value: "accurate", label: "Highly accurate (a little slower)" },
];

export async function openSettingsModal(startTab = "general") {
  if (document.getElementById("settings-modal")) return;
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.id = "settings-modal";
  ov.innerHTML = `<div class="modal" style="width:min(640px,94vw);height:min(560px,88vh);">
    <div class="modal-head">${icon.gear}<span>Settings</span><span class="x">${icon.x}</span></div>
    <div class="stabs">
      <div class="stab" data-tab="general">General</div>
      <div class="stab" data-tab="keys">API keys</div>
      <div class="stab" data-tab="mcp">MCP</div>
    </div>
    <div class="modal-body" id="set-body" style="flex:1;">
      <div class="empty" style="padding:40px 0"><span class="spinner"></span></div>
    </div>
    <div class="modal-foot">
      <span class="saved-note" id="saved-note">${icon.check} Saved</span>
      <button class="btn ghost" id="set-signout" title="Sign out on this device">Sign out</button>
      <span style="flex:1"></span>
      <button class="btn" data-m="close">Close</button>
      <button class="btn primary" id="set-save" hidden>Save</button>
    </div></div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.onclick = (e) => { if (e.target === ov) close(); };
  ov.querySelector(".x").onclick = close;
  ov.querySelector('[data-m="close"]').onclick = close;

  // Sign out: end the saved session server-side, then reboot into the login
  // gate. Shown only when the auth layer is actually active — an old server
  // without /api/auth should not offer a button that 404s.
  const so = ov.querySelector("#set-signout");
  so.hidden = true;
  api.authStatus().then(s => { if (s?.authenticated) so.hidden = false; }).catch(() => {});
  so.onclick = async () => {
    so.disabled = true;
    try { await api.authLogout(); } catch {}
    location.reload();
  };

  const body = ov.querySelector("#set-body");
  const saveBtn = ov.querySelector("#set-save");
  const note = ov.querySelector("#saved-note");
  const flash = (t = "Saved") => {
    note.lastChild.textContent = " " + t;
    note.classList.add("show");
    setTimeout(() => note.classList.remove("show"), 2200);
  };

  let settings = null, mcp = null, tab = startTab;

  const paintTabs = () => ov.querySelectorAll(".stab").forEach(t =>
    t.classList.toggle("active", t.dataset.tab === tab));
  ov.querySelectorAll(".stab").forEach(t => t.onclick = () => { tab = t.dataset.tab; render(); });

  async function render() {
    paintTabs();
    saveBtn.hidden = true;
    if (tab === "general") {
      if (!settings) { try { settings = await api.settings(); } catch {} }
      const model = settings?.models?.thinking_model || "not set";
      const scheme = getScheme();
      const behaviour = settings?.behaviour || {};
      const storage = settings?.settings_storage || {};
      const approve = behaviour.auto_approve || "off";
      const verify = behaviour.verify_edits !== false;
      const apiConc = Number(behaviour.api_concurrency) || 24;
      let semTier = null; try { semTier = await api.semanticTier(); } catch {}
      const semOpts = semTier?.options || SEM_TIER_FALLBACK;
      const semCur = semTier?.tier || "accurate";
      body.innerHTML = `
        <div class="set-group">
          <h3>Model</h3>
          <p>Picked from the model button in the chat composer — company first, then model.</p>
          <div class="set-row" style="border-bottom:none;">
            <label>Active model</label>
            <div class="grow"><span class="chip accent" style="font-family:var(--font-mono);">${esc(model)}</span></div>
          </div>
        </div>
        <div class="set-group">
          <h3>Appearance</h3>
          <p>Full theme control lives in Customize.</p>
          <div class="set-row">
            <label>Mode</label>
            <div class="grow scheme-toggle">
              <button class="btn sm ${scheme === "dark" ? "active" : ""}" data-scheme="dark">Dark</button>
              <button class="btn sm ${scheme === "light" ? "active" : ""}" data-scheme="light">Light</button>
              <button class="btn sm ghost" id="open-customize">${icon.sliders} Open Customize</button>
            </div>
          </div>
        </div>
        ${storage.warning ? `<div class="set-group"><h3>Storage warning</h3><p style="color:var(--warning, #eab308)">${esc(storage.warning)}</p><p><code style="font-family:var(--font-mono)">${esc(storage.path || "")}</code></p></div>` : ""}
        <div class="set-group">
          <h3>Approvals</h3>
          <p>Aeve pauses before commands that could do damage. This sets how
             much it may approve on your behalf. Commands that are outright
             refused are never auto-approved, whatever this is set to.</p>
          <div class="set-row">
            <label>Auto-approve<small>${esc(AUTO_APPROVE_HELP[approve] || "")}</small></label>
            <div class="grow">
              <select class="input" id="set-auto-approve">
                ${AUTO_APPROVE_TIERS.map(([v, label]) => `
                  <option value="${v}"${v === approve ? " selected" : ""}>${label}</option>`).join("")}
              </select>
            </div>
          </div>
          <div class="set-row" style="border-bottom:none;">
            <label>Check edits<small>syntax/compile each edited file before finishing</small></label>
            <div class="grow">
              <input type="checkbox" id="set-verify" ${verify ? "checked" : ""}>
            </div>
          </div>
        </div>
        <div class="set-group">
          <h3>Performance</h3>
          <p>How many model requests Aeve keeps in flight at once. Providers cap
             <em>concurrent</em> requests, not per-minute volume — as each request
             finishes, a waiting one takes its slot. Raise this to run more agents
             in parallel; lower it if your provider rejects requests under load.</p>
          <div class="set-row" style="border-bottom:none;">
            <label>Max concurrent requests<small>in-flight cap across all agents (default 24)</small></label>
            <div class="grow">
              <input type="number" class="input" id="set-api-conc" min="1" max="1000" step="1" value="${apiConc}" style="max-width:120px;">
            </div>
          </div>
        </div>
        <div class="set-group" style="margin-bottom:0;">
          <h3>Data</h3>
          <p>What Aeve remembers, and where it lives.</p>
          <div class="set-row">
            <label>Memory</label>
            <div class="grow"><button class="btn sm" id="open-memory">${icon.memory} Open memory</button></div>
          </div>
          <div class="set-row" style="border-bottom:none;">
            <label>Memory search<small>how past work is matched to your request</small></label>
            <div class="grow">
              <select class="input" id="set-sem-tier">
                ${semOpts.map(o => `
                  <option value="${o.value}"${o.value === semCur ? " selected" : ""}>${esc(o.label)}</option>`).join("")}
              </select>
            </div>
          </div>
        </div>`;
      body.querySelectorAll("[data-scheme]").forEach(b => b.onclick = () => {
        setScheme(b.dataset.scheme); render();
      });
      body.querySelector("#open-customize").onclick = () => { close(); set({ view: "customize" }); };
      body.querySelector("#open-memory").onclick = () => { close(); openMemoryModal(); };
      const semSel = body.querySelector("#set-sem-tier");
      if (semSel) semSel.onchange = async () => {
        try { await api.setSemanticTier(semSel.value); flash("Saved"); }
        catch (e) { toast(`Could not save: ${e.message}`); }
      };

      // These save on change rather than via the Save button, which belongs to
      // the keys/mcp tabs. A security setting that looks applied but silently
      // needed a save elsewhere is how someone ends up believing approvals are
      // on when they are off.
      const persist = async (patch) => {
        try {
          settings = settings || {};
          settings.behaviour = { ...(settings.behaviour || {}), ...patch };
          await api.saveSettings({ behaviour: settings.behaviour });
          flash("Saved");
        } catch (e) { toast(`Could not save: ${e.message}`); }
      };
      const sel = body.querySelector("#set-auto-approve");
      sel.onchange = () => { persist({ auto_approve: sel.value }); render(); };
      const ver = body.querySelector("#set-verify");
      ver.onchange = () => persist({ verify_edits: ver.checked });
      // Clamp to a sane in-flight range before saving — a 0 would stall every
      // agent, and an absurd value just gets rejected by the provider.
      const conc = body.querySelector("#set-api-conc");
      if (conc) conc.onchange = () => {
        let n = parseInt(conc.value, 10);
        if (!Number.isFinite(n)) n = 24;
        n = Math.min(1000, Math.max(1, n));
        conc.value = n;
        persist({ api_concurrency: n });
      };
      return;
    }

    if (tab === "keys") {
      if (!settings) { try { settings = await api.settings(); } catch {} }
      const keys = settings?.api_keys || {};
      body.innerHTML = `
        <div class="set-group" style="margin-bottom:0;">
          <h3>API keys</h3>
          <p>Stored locally in <code style="font-family:var(--font-mono)">settings.json</code> and exported to the engine on save.</p>
          ${KEY_FIELDS.map(([k, label]) => `
            <div class="set-row">
              <label>${label}<small>${k}</small></label>
              <div class="grow">
                <input class="input mono" type="password" data-key="${k}" value="${esc(keys[k] || "")}" placeholder="not set" autocomplete="off">
                <button class="btn sm reveal-btn" data-reveal="${k}" title="Show / hide">${icon.eye}</button>
              </div>
            </div>`).join("")}
        </div>`;
      body.querySelectorAll("[data-reveal]").forEach(b => b.onclick = () => {
        const input = body.querySelector(`[data-key="${b.dataset.reveal}"]`);
        const show = input.type === "password";
        input.type = show ? "text" : "password";
        b.innerHTML = show ? icon.eyeOff : icon.eye;
      });
      saveBtn.hidden = false;
      saveBtn.onclick = async () => {
        const payload = { api_keys: {} };
        body.querySelectorAll("[data-key]").forEach(i => { payload.api_keys[i.dataset.key] = i.value.trim(); });
        try {
          await api.saveSettings(payload);
          settings = null; set({ settings: null });
          flash("Saved — engine reloaded");
        } catch (e) { toast("Save failed: " + e.message); }
      };
      return;
    }

    // ---- MCP tab ----
    if (!mcp) { try { mcp = await api.mcpConfig(); } catch (e) { mcp = { content: "", servers: [], path: "" }; } }
    body.innerHTML = `
      <div class="set-group" style="margin-bottom:0;display:flex;flex-direction:column;height:100%;">
        <h3>MCP servers</h3>
        <p>External tool servers the agent can call. Edited as
           <code style="font-family:var(--font-mono)">mcp_config.json</code>; applied to the next task.</p>
        <div style="margin-bottom:10px;display:flex;gap:6px;flex-wrap:wrap;">
          ${mcp.servers.length
            ? mcp.servers.map(s => `<span class="chip info">${esc(s)}</span>`).join("")
            : `<span class="chip">no servers configured</span>`}
        </div>
        <textarea id="mcp-editor" class="input mono" spellcheck="false"
          style="flex:1;min-height:220px;resize:none;line-height:1.5;font-size:12.5px;"
          placeholder='{\n  "mcpServers": {\n    "name": { "command": "npx", "args": ["-y", "some-mcp"] }\n  }\n}'>${esc(mcp.content || "")}</textarea>
      </div>`;
    saveBtn.hidden = false;
    saveBtn.onclick = async () => {
      try {
        await api.saveMcpConfig(body.querySelector("#mcp-editor").value);
        mcp = null;
        flash("Saved — applies to the next task");
      } catch (e) { toast("Invalid config: " + e.message); }
    };
  }
  render();
}
