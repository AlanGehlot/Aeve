// api.js — every server call in one place. The token header is already added
// by the fetch wrapper the server injects into index.html, so callers here
// never deal with auth.
async function req(method, url, body) {
  const opt = { method, headers: {} };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(url, opt);
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch {}
    const err = new Error(`${detail}`); err.status = r.status; throw err;
  }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("application/json") ? r.json() : r.text();
}

export const api = {
  projects:        ()               => req("GET",  "/api/projects"),
  addProject:      (name, paths)    => req("POST", "/api/projects", { name, paths }),
  deleteProject:   (id)             => req("DELETE", `/api/projects/${id}`),
  selectProject:   (id)             => req("POST", "/api/projects/select", { id }),
  browseFolder:    (path)           => req("POST", "/api/browse-folder", { path }),
  explorer:        ()               => req("GET",  "/api/explorer"),
  fileContent:     (path, root = 0) => req("GET",  `/api/file-content?path=${encodeURIComponent(path)}&root=${root}`),
  conversations:   (pid)            => req("GET",  `/api/projects/${pid}/conversations`),
  createConvo:     (pid, title)     => req("POST", `/api/projects/${pid}/conversations`, { title }),
  deleteConvo:     (pid, cid)       => req("DELETE", `/api/projects/${pid}/conversations/${cid}`),
  convo:           (pid, cid)       => req("GET",  `/api/projects/${pid}/conversations/${cid}`),
  renameConvo:     (pid, cid, t)    => req("PATCH", `/api/projects/${pid}/conversations/${cid}`, { title: t }),
  sendMessage:     (pid, cid, content) => req("POST", `/api/projects/${pid}/conversations/${cid}/messages`, { role:"user", content }),
  feedback:        (pid, cid, mid, rating) =>
                     req("POST", `/api/projects/${pid}/conversations/${cid}/messages/${mid}/feedback`,
                         { rating }),
  task:            ()               => req("GET",  "/api/task"),
  stopTask:        ()               => req("POST", "/api/task/stop"),
  resumable:       ()               => req("GET",  "/api/task/resumable"),
  checkpoints:     ()               => req("GET",  "/api/checkpoints"),
  restoreCheckpoint:(id)            => req("POST", "/api/checkpoints/restore", { id }),
  question:        ()               => req("GET",  "/api/question"),
  answer:          (answer)         => req("POST", "/api/answer", { answer }),
  changes:         (pid)            => req("GET",  `/api/projects/${pid}/changes`),
  diff:            (pid, path)      => req("GET",  `/api/projects/${pid}/diff?path=${encodeURIComponent(path)}`),
  upload:          (pid, name, b64) => req("POST", `/api/projects/${pid}/uploads`, { name, content_b64: b64 }),
  mcpConfig:       ()               => req("GET",  "/api/mcp-config"),
  saveMcpConfig:   (content)        => req("POST", "/api/mcp-config", { content }),
  memoryOpenFolder:()               => req("POST", "/api/memory/open-folder"),
  memoryStatus:    ()               => req("GET",  "/api/memory/status"),
  memoryEntries:   (q = "")         => req("GET",  `/api/memory/entries?q=${encodeURIComponent(q)}`),
  memoryEntry:     (id)             => req("GET",  `/api/memory/entries/${id}`),
  memoryDelete:    (id)             => req("DELETE", `/api/memory/entries/${id}`),
  theme:           ()               => req("GET",  "/api/theme"),
  saveTheme:       (t)              => req("POST", "/api/theme", t),
  settings:        ()               => req("GET",  "/api/settings"),
  saveSettings:    (s)              => req("POST", "/api/settings", s),
  authStatus:      ()               => req("GET",  "/api/auth/status"),
  authEmailLogin:  (email, password, remember=true)=> req("POST", "/api/auth/email/login", { email, password, remember }),
  authEmailSignup: (email, password, remember=true)=> req("POST", "/api/auth/email/signup", { email, password, remember }),
  authGoogle:      (credential)     => req("POST", "/api/auth/google", { credential }),
  authEnterprise:  (domain)         => req("POST", "/api/auth/enterprise", { domain }),
  authLogout:      ()               => req("POST", "/api/auth/logout"),
  rateLimit:       ()               => req("GET",  "/api/rate-limit"),
  setRateLimit:    (rpm)            => req("POST", "/api/rate-limit", { rpm }),
  semanticTier:    ()               => req("GET",  "/api/memory/semantic-tier"),
  setSemanticTier: (tier)           => req("POST", "/api/memory/semantic-tier", { tier }),
};

// ---- live event stream ------------------------------------------------------
// EventSource cannot send the auth header, so we consume SSE over fetch and
// parse frames ourselves. Reconnects with backoff; onState reports link state.
export function openEvents({ replay = false, onEvent, onState, conversationId = "" }) {
  let stopped = false, attempt = 0;
  // Stopping a stream must also interrupt an in-flight fetch/read.  Merely
  // setting a flag left the old reader subscribed until the next server ping,
  // so changing chats could briefly render events from the previous chat.
  let controller = null;
  const cid = conversationId ? `&conversation_id=${encodeURIComponent(conversationId)}` : "";
  async function connect() {
    while (!stopped) {
      try {
        // conversation_id scopes the replay snapshot so another conversation's
        // in-flight tool output is not streamed into this view.
        controller = new AbortController();
        const r = await fetch(`/api/events?replay=${replay ? 1 : 0}${cid}`, {
          signal: controller.signal,
        });
        if (!r.ok || !r.body) throw new Error(`stream ${r.status}`);
        onState?.(true); attempt = 0;
        const reader = r.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let i;
          while ((i = buf.indexOf("\n\n")) >= 0) {
            const frame = buf.slice(0, i); buf = buf.slice(i + 2);
            const data = frame.split("\n").filter(l => l.startsWith("data:"))
                              .map(l => l.slice(5).trim()).join("");
            if (data) { try { onEvent(JSON.parse(data)); } catch {} }
          }
        }
        throw new Error("stream ended");
      } catch {
        onState?.(false);
        if (stopped) return;
        replay = true;   // after a gap, always ask for the snapshot
        const wait = Math.min(500 * 2 ** attempt++, 8000);
        await new Promise(res => setTimeout(res, wait));
      }
    }
  }
  connect();
  return () => {
    stopped = true;
    controller?.abort();
  };
}
