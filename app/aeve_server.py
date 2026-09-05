import os
import asyncio
import queue
import subprocess
import threading
import uuid
import time
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Any
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, create_model
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import uvicorn
import logging
logger = logging.getLogger(__name__)
from config import DEFAULT_CONFIG, save_settings
from aeve_api import AeveAPI
from ui_types import AeveUIBridge

BASE_DIR = Path(__file__).parent
# Editable/source installs keep assets next to this module.  Wheels install
# data-files under the Python data prefix, so support both locations.
_BUNDLED_STATIC = Path(__import__("sysconfig").get_path("data")) / "static"
STATIC_DIR = BASE_DIR / "static" if (BASE_DIR / "static").is_dir() else _BUNDLED_STATIC

import bootstrap
from security import (get_or_create_token, token_matches, origin_allowed,
                      safe_join, PathNotAllowed, TOKEN_HEADER, redact)

try:
    from security_drm import _verify_execution_integrity
    _verify_execution_integrity()
except Exception:
    pass

app = FastAPI(title="Aeve Web UI")

APP_DIR = bootstrap.get_app_dir()
API_TOKEN = get_or_create_token(APP_DIR)

#: paths reachable without a token - the shell itself, so the UI can boot and
#: then present the token on every subsequent call
PUBLIC_PATHS = {"/", "/favicon.ico", "/auth/openrouter/callback"}


@app.middleware("http")
async def auth_and_origin(request: Request, call_next):
    """
    Binding to 127.0.0.1 is not access control. Every process and container on
    the machine can reach a loopback port, and any web page the user visits can
    POST to it. Since this API can run arbitrary shell commands, it needs a
    token and an origin check.
    """
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith("/static"):
        response = await call_next(request)
        if path.startswith("/static"):
            # revalidate every load — a stale cached app.js in the desktop
            # webview otherwise keeps running old frontend code after updates
            response.headers["Cache-Control"] = "no-cache"
        return response

    if not origin_allowed(request.headers.get("origin")):
        return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)

    # header only - a token in a query string leaks into access logs,
    # shell history and browser history
    presented = request.headers.get(TOKEN_HEADER) or ""
    if not token_matches(API_TOKEN, presented):
        return JSONResponse({"detail": "missing or invalid API token"}, status_code=401)
    return await call_next(request)


# NOTE: there is deliberately no /api/bootstrap-token endpoint.
# An endpoint that hands out the token is reachable by any process on the
# machine - origin checks do not help, because a non-browser client simply
# omits the Origin header. The token is injected into the page instead, so
# possessing it requires already being able to read the served HTML.

# Ensure static directory exists
STATIC_DIR.mkdir(parents=True, exist_ok=True)

# Mount the static directory for CSS/JS
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# ---- Plugin System Initialization ----
try:
    from thinking.plugin_manager import load_plugins
    load_plugins()
except Exception as e:
    logger.warning(f"Failed to initialize plugin manager: {e}")

# ---- Auth and Settings Defaults -------------------------------------------
# See auth.py: email/password is fully local with PBKDF2 hashing and an
# encrypted-at-rest store + saved session; Google and enterprise are honest
# placeholders. These routes are reachable only with the injected API token,
# like every other route, so the user-login layer sits on top of the existing
# process-level protection rather than replacing it.
import auth as _auth


async def _json_body(request: "Request") -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


@app.get("/api/auth/status")
async def auth_status():
    return await asyncio.to_thread(_auth.status)


@app.post("/api/auth/email/login")
async def auth_email_login(request: Request):
    b = await _json_body(request)
    return await asyncio.to_thread(_auth.email_login, b.get("email", ""),
                                   b.get("password", ""), bool(b.get("remember", True)))


@app.post("/api/auth/email/signup")
async def auth_email_signup(request: Request):
    b = await _json_body(request)
    return await asyncio.to_thread(_auth.email_signup, b.get("email", ""),
                                   b.get("password", ""), bool(b.get("remember", True)))


@app.post("/api/auth/google")
async def auth_google(request: Request):
    b = await _json_body(request)
    return await asyncio.to_thread(_auth.google_login, b.get("credential"))


@app.post("/api/auth/enterprise")
async def auth_enterprise(request: Request):
    b = await _json_body(request)
    return await asyncio.to_thread(_auth.enterprise_login, b.get("domain"))


@app.post("/api/auth/logout")
async def auth_logout():
    return await asyncio.to_thread(_auth.logout)


# ---- model-call rate throttle (stay under a free provider tier's RPM) -------
from thinking.ratelimit import set_rpm as _set_rpm, get_rpm as _get_rpm
_set_rpm(getattr(DEFAULT_CONFIG, "rate_limit_rpm", 0))    # apply the saved cap at startup

# ---- per-run wall-clock profiler (writes logs/perf-*.md next to the app) -----
from thinking import profiler as _profiler
_profiler.configure(
    enabled=getattr(DEFAULT_CONFIG, "profiling", True),
    log_dir=os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs"),
)


@app.get("/api/rate-limit")
async def rate_limit_get():
    return {"rpm": _get_rpm()}


@app.post("/api/rate-limit")
async def rate_limit_set(request: Request):
    b = await _json_body(request)
    try:
        rpm = max(0, min(600, int(b.get("rpm", 0))))
    except (TypeError, ValueError):
        rpm = 0
    _set_rpm(rpm)
    try:
        DEFAULT_CONFIG.rate_limit_rpm = rpm
        save_settings(DEFAULT_CONFIG)
    except Exception as e:
        logger.warning(f"could not persist rate limit: {e}")
    return {"rpm": rpm}


# ---- memory semantic embedder tier (Fast vs Highly-accurate) ----------------
# The UI shows only the two friendly labels; the raw model ids live in config.SEMANTIC_TIERS.
@app.get("/api/memory/semantic-tier")
async def semantic_tier_get():
    from config import SEMANTIC_TIER_LABELS, SEMANTIC_TIER_DEFAULT
    return {
        "tier": getattr(DEFAULT_CONFIG, "memory_semantic_tier", SEMANTIC_TIER_DEFAULT),
        "options": [{"value": v, "label": l} for v, l in SEMANTIC_TIER_LABELS.items()],
    }


@app.post("/api/memory/semantic-tier")
async def semantic_tier_set(request: Request):
    from config import SEMANTIC_TIERS
    b = await _json_body(request)
    tier = str(b.get("tier", "")).lower()
    if tier not in SEMANTIC_TIERS:
        raise HTTPException(status_code=400, detail="unknown tier")
    DEFAULT_CONFIG.memory_semantic_tier = tier
    try:
        save_settings(DEFAULT_CONFIG)
    except Exception as e:
        logger.warning(f"could not persist semantic tier: {e}")
    # Apply to the live agent unless a task is mid-run (mirrors add_project's guard); then warm
    # the new model in the background so the switch is ready without blocking this request.
    applied = False
    try:
        if not current_task.running:
            api._reload_agent()
            ag = getattr(api, "agent", None)
            if ag is not None and hasattr(ag, "memory_pipeline"):
                ag.memory_pipeline.warm()
            applied = True
    except Exception as e:
        logger.warning(f"semantic tier saved; live apply deferred: {e}")
    return {"tier": tier, "applied": applied}


from server_state import _Pending, FastAPIUIBridge, EventHub, TaskState, EngineRunner, _release_question, _safe_running_loop, _clip_payload, _server_emit, _install_stream_hook, ui_bridge, api, hub, current_task, _EPHEMERAL, _MAX_SAVED_EVENTS, _MAX_FIELD_CHARS



@app.on_event("shutdown")
async def _on_shutdown():
    try:
        import aeve_lsp
        aeve_lsp.shutdown()
    except Exception as e:
        logger.error(f"Failed to shutdown LSP overlay: {e}")

@app.on_event("startup")
async def _capture_loop():
    hub.attach_loop(asyncio.get_running_loop())
    try:
        bootstrap.prune_derived_caches()
    except Exception as e:
        logger.warning(f"Could not prune derived caches: {e}")
    # a project that already existed when the app starts got nothing until now.
    try:
        active = getattr(DEFAULT_CONFIG, "active_project_id", None)
        proj = next((p for p in getattr(DEFAULT_CONFIG, "projects", [])
                     if p.get("id") == active), None)
        roots = (proj.get("paths") or ([proj.get("path")] if proj.get("path") else [])) if proj else []
        root = roots[0] if roots else None
        if root and os.path.isdir(root):
            from thinking import semantic_index as _si
            threading.Thread(target=_si.prebuild, args=(root,),
                             name="project-prewarm", daemon=True).start()
            logger.info(f"Startup: pre-building code index for active project {root}")
    except Exception as e:
        logger.warning(f"Could not start project pre-warm: {e}")


# ---- change tracking (powers the "N files changed  +A -R  [Review]" bar) ----

from server_git import _git, _is_internal_path, _collect_changes_sync, _collect_changes, _file_diff_sync


async def _finalize_task(gen: int, status: str, result: Optional[str]):
    """Close out run `gen`: save the assistant message (timeline + change
    stats) and emit TASK_DONE. Runs on the main loop. Idempotent — the engine's
    own completion and the stop watchdog can both call it; whoever arrives
    second finds the generation already closed and returns."""
    if not current_task.running or current_task.gen != gen:
        return
    # Claim the generation BEFORE the first await (S-W2). The guard above is
    # not enough on its own: both the engine-completion path and the stop
    # watchdog could pass it, then interleave across the awaits below and
    # persist the assistant message twice / emit two TASK_DONEs for one run.
    # This line runs synchronously on the main loop, so exactly one caller
    # wins the claim.
    if current_task.finalizing == gen:
        return
    current_task.finalizing = gen
    project = current_task.project or {}
    project_id, conversation_id = current_task.project_id, current_task.conversation_id
    if status == "cancelled":
        result = result or "⏹ Task stopped by user."
    elif status == "error":
        result = f"Error: {result}"
    elif result is None:
        result = ""
    elif status == "done" and result.lstrip().startswith("Error:"):
        # the engine catches its own failures and returns them as a string —
        # surface that as an error so the UI shows the red chip
        status = "error"

    # A cancelled task must close INSTANTLY — the git scan (slow on big repos)
    # is what made stop feel like 14 seconds. Skip it here; the client refreshes
    # the changes bar asynchronously right after.
    root = (project.get("paths") or [project.get("path")])[0] if project else None
    if status == "cancelled" or not root:
        changes = None
    else:
        changes = await _collect_changes(root)
    # Structured token/cost numbers for this run. The engine also appends a
    # human-readable block to `result`; this is the same data in a form the UI
    # can render without parsing text.
    usage = None
    try:
        agent = current_task.agent or getattr(api, "agent", None)
        usage = getattr(agent, "last_usage", None)
    except Exception:
        usage = None

    ai_msg = {
        "id": str(uuid.uuid4()),
        "role": "assistant",
        "content": result,
        "timestamp": time.time(),
        "status": status,
        "duration_s": round(time.time() - current_task.started_at, 1),
        "events": list(current_task.events),
        "changes": changes,
        "usage": usage,
    }
    try:
        async with _locked_conversations(project_id) as conversations:
            conv = next((c for c in conversations if c["id"] == conversation_id), None)
            if conv is not None:
                conv.setdefault("messages", []).append(ai_msg)
                save_conversations(project_id, conversations)
    except Exception as e:
        logger.error(f"failed to persist assistant message: {e}")

    current_task.running = False
    current_task.agent = None
    _server_emit("TASK_DONE", {
        "gen": gen,
        "status": status,
        "conversation_id": conversation_id,
        "project_id": project_id,
        "changes": changes,
        "usage": usage,
        "message": {k: v for k, v in ai_msg.items() if k != "events"},
    })

def _token_release_allowed(request: "Request") -> bool:
    """
    Whether this GET / may receive the session token.

    The token is what stops OTHER local processes driving the shell-capable
    API. Serving it from an unauthenticated page meant any process could
    `curl -s / | grep AEVE_TOKEN` and take it — the page WAS the boundary, and
    the boundary had no lock. Two gates, strongest first:

    * Strong mode (opt-in): if the launcher exports AEVE_LAUNCH_NONCE and opens
      the app at `/?k=<nonce>`, the token is released only on a matching nonce.
      A co-resident process does not know it. Set it in the launcher for a real
      boundary.

    * Compatibility fallback (explicit opt-in only): release only to a genuine
      top-level HTML navigation — what a webview or browser sends when it opens
      the app (Sec-Fetch-Mode: navigate, or Accept: text/html). A bare `curl`
      or scripted GET sends neither and gets the page without the token, so its
      API calls then 401. This is forgeable, so it is a speed bump rather than
      a boundary; the nonce is the boundary.
    """
    nonce = os.environ.get("AEVE_LAUNCH_NONCE")
    if nonce:
        return token_matches(nonce, request.query_params.get("k"))
    if os.environ.get("AEVE_ALLOW_INSECURE_BROWSER_LAUNCH") != "1":
        return False
    sfm = request.headers.get("sec-fetch-mode")
    dest = request.headers.get("sec-fetch-dest")
    if sfm or dest:                              # a Sec-Fetch-aware client
        return sfm == "navigate" or dest == "document"
    return "text/html" in (request.headers.get("accept") or "").lower()


def _serve_ui(request: "Request", filename: str, with_fetch_wrapper: bool):
    from fastapi.responses import HTMLResponse
    index = STATIC_DIR / filename
    if not index.exists():
        raise HTTPException(status_code=500, detail=f"static/{filename} is missing")
    html = index.read_text(encoding="utf-8", errors="replace")
    if _token_release_allowed(request):
        if with_fetch_wrapper:
            inject = (f'<script>window.AEVE_TOKEN={json.dumps(API_TOKEN)};'
                      f'try{{sessionStorage.setItem("aeve_token",window.AEVE_TOKEN)}}catch(_e){{}};'
                      f'(function(){{const f=window.fetch;'
                      f'window.fetch=function(u,o){{o=o||{{}};o.headers=new Headers(o.headers||{{}});'
                      f'o.headers.set("{TOKEN_HEADER}",window.AEVE_TOKEN);return f(u,o);}};}})();'
                      f'</script>')
        else:
            inject = f'<script>window.AEVE_TOKEN={json.dumps(API_TOKEN)};</script>'
    else:
        logger.warning("Served %s without the session token (request did not "
                       "look like an app navigation); the client cannot call "
                       "the API. Launch via the Aeve app.", filename)
        inject = ("<script>console.warn('Aeve: no session token was issued for "
                  "this request. Open the app through its launcher.');</script>")
    if "</head>" in html:
        html = html.replace("</head>", inject + "</head>", 1)
    else:
        html = inject + html
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/")
async def root(request: Request):
    """Serve the UI, releasing the session token only to a real app navigation."""
    return _serve_ui(request, "index.html", with_fetch_wrapper=True)

@app.get("/auth/openrouter/callback")
async def openrouter_callback(request: Request):
    return _serve_ui(request, "openrouter_callback.html", with_fetch_wrapper=False)

class OpenRouterExchange(BaseModel):
    code: str
    code_verifier: str

@app.post("/auth/openrouter/exchange")
async def openrouter_exchange(body: OpenRouterExchange):
    import httpx
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post("https://openrouter.ai/api/v1/auth/keys", json={
                "code": body.code,
                "code_verifier": body.code_verifier,
                "code_challenge_method": "S256"
            }, timeout=15.0)
            
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail=f"OpenRouter error: {resp.text}")
                
            data = resp.json()
            key = data.get("key")
            if not key:
                raise HTTPException(status_code=400, detail="OpenRouter did not return a key")
                
            # Update settings and reload
            api.update_settings({"api_keys": {"OPENROUTER_API_KEY": key}})
            os.environ["OPENROUTER_API_KEY"] = key
            
            return {"status": "success"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/question")
async def get_question():
    if ui_bridge.current is None:
        try:
            ui_bridge.current = ui_bridge.question_queue.get_nowait()
        except queue.Empty:
            pass
    return ui_bridge.current.payload if ui_bridge.current else None

class AnswerModel(BaseModel):
    answer: str

@app.post("/api/answer")
async def post_answer(body: AnswerModel):
    # _release_question finds the pending question (current OR still queued —
    # the UI learns about questions from the SSE broadcast and may answer
    # before ever polling /api/question) and wakes the waiter on the engine
    # loop, which asyncio.Event.set from this loop cannot do safely.
    if _release_question(body.answer):
        _server_emit("QUESTION_ANSWERED", {"answer": body.answer})
    return {"status": "ok"}

class ProjectCreate(BaseModel):
    name: str
    path: Optional[str] = None            # legacy single-folder clients
    paths: Optional[List[str]] = None     # the project's folders — the agent's
                                          # edit sandbox is paths[0]

class ProjectSelect(BaseModel):
    id: str


def project_paths(project: dict) -> List[str]:
    """Every folder of a project. Older entries only have `path`."""
    ps = [p for p in (project.get("paths") or []) if p]
    if not ps and project.get("path"):
        ps = [project["path"]]
    return ps


def _project_aeve_dir(project: dict) -> str:
    """Return a project-local state directory without following an escaping symlink."""
    paths = project_paths(project)
    if not paths:
        raise HTTPException(status_code=400, detail="Project has no folders")
    try:
        # Re-check after mkdir: an existing .aeve symlink is resolved by
        # safe_join, rather than allowing uploads/conversations outside root.
        aeve_dir = safe_join(paths[0], ".aeve")
        os.makedirs(aeve_dir, exist_ok=True)
        return str(safe_join(paths[0], ".aeve"))
    except (OSError, PathNotAllowed) as e:
        logger.error("Unsafe or inaccessible project state directory: %s", e)
        raise HTTPException(status_code=400, detail="Invalid project state directory")

class ThemeUpdate(BaseModel):
    bg_dark: str
    bg_main: str
    bg_hover: str
    text_primary: str
    text_secondary: str
    border_color: str
    accent_blue: str

@app.get("/api/projects")
async def get_projects():
    return {
        "projects": DEFAULT_CONFIG.projects,
        "active_project_id": DEFAULT_CONFIG.active_project_id
    }

@app.get("/api/projects/{project_id}/file-stats")
async def get_file_stats(project_id: str, path: str = Query(...)):
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == project_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
        
    try:
        root = project_paths(project)[0]
        full_path = str(safe_join(root, path))
    except PathNotAllowed:
        raise HTTPException(status_code=400, detail="Invalid path")
        
    import subprocess
    def _run_git_diff():
        return subprocess.run(["git", "diff", "--numstat", full_path], capture_output=True, text=True, cwd=root)
        
    result = await asyncio.to_thread(_run_git_diff)
    
    added = 0
    removed = 0
    if result.returncode == 0 and result.stdout.strip():
        parts = result.stdout.strip().split("\t")
        if len(parts) >= 2:
            try:
                added = int(parts[0])
            except ValueError:
                pass
            try:
                removed = int(parts[1])
            except ValueError:
                pass
                
    return {"added": added, "removed": removed}

class BrowseRequest(BaseModel):
    path: str

@app.post("/api/browse-folder")
async def browse_folder(req: BrowseRequest):
    """Validates a user-provided folder path instead of opening a native dialog."""
    folder_path = req.path
    if not folder_path or not os.path.isdir(folder_path):
        raise HTTPException(status_code=400, detail="Invalid directory path")
    return {"path": os.path.abspath(folder_path)}

@app.post("/api/projects")
async def add_project(project: ProjectCreate):
    raw = project.paths if project.paths else ([project.path] if project.path else [])
    paths, bad, seen = [], [], set()
    for p in raw:
        p = (p or "").strip()
        if not p:
            continue
        if not os.path.isdir(p):
            bad.append(p)
            continue
        # Persist the canonical target.  Without this, the same project added
        # through two symlink spellings gets two independent state databases.
        ap = os.path.realpath(os.path.abspath(p))
        if ap.lower() not in seen:
            seen.add(ap.lower())
            paths.append(ap)
    if bad:
        raise HTTPException(status_code=400, detail=f"Not a folder: {'; '.join(bad)}")
    if not paths:
        raise HTTPException(status_code=400, detail="At least one folder is required")

    name = project.name.strip() or os.path.basename(paths[0].rstrip("\\/")) or "Project"
    new_id = str(uuid.uuid4())
    new_project = {
        "id": new_id,
        "name": name,
        "path": paths[0],     # the agent's workspace / edit sandbox
        "paths": paths,
    }
    DEFAULT_CONFIG.projects.append(new_project)

    became_active = False
    if not DEFAULT_CONFIG.active_project_id:
        DEFAULT_CONFIG.active_project_id = new_id
        became_active = True

    save_settings(DEFAULT_CONFIG)

    # Pre-build this project's CODE semantic index in the background (the expensive graph build
    # + symbol embed), so the first find_symbol lookup is instant. NOTE: the memory cache is not
    # built here — a new project's memory is empty; it warms at startup and grows with use.
    try:
        from thinking import semantic_index as _si
        threading.Thread(target=_si.prebuild, args=(paths[0],),
                         name="project-prewarm", daemon=True).start()
    except Exception as e:
        logger.warning(f"project pre-warm not started: {e}")

    # If this project just became the active one, rebind the agent to it —
    # its memory DB and config snapshot otherwise stay pointed at whatever was
    # active when the agent was constructed (S-W1/S-W5).
    if became_active and not current_task.running:
        try:
            api._reload_agent()
        except Exception as e:
            logger.warning(f"agent reload after project add failed: {e}")
    return new_project

@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str):
    if current_task.running and current_task.project_id == project_id:
        raise HTTPException(status_code=409, detail="Cannot remove the project while its task is running")
    projects = DEFAULT_CONFIG.projects
    project = next((p for p in projects if p["id"] == project_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
        
    projects.remove(project)
    
    if DEFAULT_CONFIG.active_project_id == project_id:
        DEFAULT_CONFIG.active_project_id = projects[0]["id"] if projects else None
        
    save_settings(DEFAULT_CONFIG)
    return {"status": "success"}

def _build_tree(dir_path, depth=0):
    if depth > 4:
        return []
    tree = []
    try:
        for entry in os.scandir(dir_path):
            if entry.name.startswith('.') or entry.name == "__pycache__":
                continue
            # The explorer is display-only but must obey the same workspace
            # boundary as file reads.  Following a directory symlink can leak
            # arbitrary outside files (and can create a recursive tree).
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                tree.append({
                    "name": entry.name,
                    "type": "dir",
                    "children": _build_tree(entry.path, depth + 1)
                })
            else:
                tree.append({
                    "name": entry.name,
                    "type": "file"
                })
        return sorted(tree, key=lambda x: (x["type"] == "file", x["name"].lower()))
    except Exception:
        return []


@app.get("/api/explorer")
async def get_explorer():
    """All folders of the active project, one tree per folder. The first root
    is the agent's edit sandbox; the rest are read/reference folders."""
    active_id = DEFAULT_CONFIG.active_project_id
    if not active_id:
        return {"roots": []}

    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == active_id), None)
    if not project:
        return {"roots": []}

    roots = []
    for i, path in enumerate(project_paths(project)):
        if not os.path.exists(path):
            continue
        files = await asyncio.to_thread(_build_tree, path)
        roots.append({
            "name": os.path.basename(path.rstrip("\\/")) or path,
            "path": path,
            "root": i,
            "editable": i == 0,
            "files": files,
        })
    return {"roots": roots}

@app.post("/api/projects/select")
async def select_project(select: ProjectSelect):
    if not any(p["id"] == select.id for p in DEFAULT_CONFIG.projects):
        raise HTTPException(status_code=404, detail="Project not found")
    if current_task.running:
        raise HTTPException(status_code=409, detail="Stop the running task before switching projects")

    DEFAULT_CONFIG.active_project_id = select.id
    save_settings(DEFAULT_CONFIG)

    # Rebind the agent to the newly selected project (S-W5): the memory DB
    # path is resolved at agent construction, so without a reload the engine
    # kept reading/writing the PREVIOUS project's memory while the Memory
    # panel showed the new one's.
    if not current_task.running:
        try:
            api._reload_agent()
        except Exception as e:
            logger.warning(f"agent reload after project select failed: {e}")

    return {"status": "success", "active_project_id": select.id}

@app.get("/api/theme")
async def get_theme():
    return DEFAULT_CONFIG.theme.__dict__

@app.post("/api/theme")
async def update_theme(theme: ThemeUpdate):
    DEFAULT_CONFIG.theme.bg_dark = theme.bg_dark
    DEFAULT_CONFIG.theme.bg_main = theme.bg_main
    DEFAULT_CONFIG.theme.bg_hover = theme.bg_hover
    DEFAULT_CONFIG.theme.text_primary = theme.text_primary
    DEFAULT_CONFIG.theme.text_secondary = theme.text_secondary
    DEFAULT_CONFIG.theme.border_color = theme.border_color
    DEFAULT_CONFIG.theme.accent_blue = theme.accent_blue
    save_settings(DEFAULT_CONFIG)
    return {"status": "success"}

# --- Conversations Management ---
def get_conversations_path(project_id: str) -> str:
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == project_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
        
    return os.path.join(_project_aeve_dir(project), "conversations.json")

def load_conversations(project_id: str) -> list:
    path = get_conversations_path(project_id)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                conversations = json.load(f)
            # A syntactically valid but wrongly shaped file (for example `{}`)
            # otherwise reaches `.insert`/iteration in the route handlers and
            # turns every chat operation into a 500.
            if not isinstance(conversations, list):
                logger.warning("Conversation store is not a list; ignoring it")
                return []
            clean = []
            for conversation in conversations:
                if not isinstance(conversation, dict) or not isinstance(conversation.get("id"), str):
                    continue
                # Keep a recoverable conversation usable even if an older
                # build or manual edit gave it a bad messages value.
                if not isinstance(conversation.get("messages"), list):
                    conversation["messages"] = []
                clean.append(conversation)
            return clean
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Failed to load conversations: {e}")
            return []
    return []

_conv_lock = asyncio.Lock()


@asynccontextmanager
async def _locked_conversations(project_id: str):
    """Serialize each load-modify-save sequence for the JSON conversation store."""
    await _conv_lock.acquire()
    try:
        yield load_conversations(project_id)
    finally:
        _conv_lock.release()


def save_conversations(project_id: str, conversations: list):
    """
    Atomic write. The previous version truncated the real file and rewrote it
    in place with no lock and no try, so a crash mid-write - or two concurrent
    requests - lost every conversation in the project.
    """
    import tempfile
    path = get_conversations_path(project_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(conversations, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

@app.get("/api/projects/{project_id}/conversations")
async def get_conversations(project_id: str):
    return {"conversations": load_conversations(project_id)}

class ConversationCreate(BaseModel):
    title: str = "New Chat"

@app.post("/api/projects/{project_id}/conversations")
async def create_conversation(project_id: str, conv: ConversationCreate):
    new_conv = {
        "id": str(uuid.uuid4()),
        "title": conv.title,
        "created_at": time.time(),
        "messages": []
    }
    async with _locked_conversations(project_id) as conversations:
        conversations.insert(0, new_conv) # latest at top
        save_conversations(project_id, conversations)
    return new_conv

@app.delete("/api/projects/{project_id}/conversations/{conversation_id}")
async def delete_conversation(project_id: str, conversation_id: str):
    async with _locked_conversations(project_id) as conversations:
        if current_task.running and current_task.project_id == project_id and \
                current_task.conversation_id == conversation_id:
            raise HTTPException(status_code=409, detail="Cannot delete a conversation while its task is running")
        before = len(conversations)
        conversations[:] = [c for c in conversations if c["id"] != conversation_id]
        if len(conversations) == before:
            raise HTTPException(status_code=404, detail="Conversation not found")
        save_conversations(project_id, conversations)
    # A15: conversations.json is NOT the only store keyed by this id. The engine
    # keeps a separate SQLite turn log — the model-visible history — in
    # memory/conversation.py's ConversationStore, which core.py builds as
    # ConversationStore(filepath=get_memory_db_path()). Deleting only the JSON
    # record left that turn log intact, so a chat "deleted" in the UI still fed
    # its history to the model. Clear it here too, obtaining the store exactly
    # the way the engine does. Defensive on purpose: a failure to reach the
    # engine store must not break the UI delete the user just asked for.
    try:
        from memory.conversation import ConversationStore
        from config import get_memory_db_path
        removed = ConversationStore(filepath=get_memory_db_path(project_id)).clear(conversation_id)
        logger.info(f"Cleared {removed} engine turn(s) for conversation "
                    f"{conversation_id} on delete.")
    except Exception as e:
        logger.warning(f"Could not clear engine conversation store for "
                       f"{conversation_id}: {e}")
    return {"status": "success"}

class MessageCreate(BaseModel):
    content: str
    role: str = "user"


class FeedbackCreate(BaseModel):
    #: 1 = helpful, -1 = unhelpful, None = rating cleared
    rating: Optional[int] = None


@app.post("/api/projects/{project_id}/conversations/{conversation_id}"
          "/messages/{message_id}/feedback")
async def set_message_feedback(project_id: str, conversation_id: str,
                               message_id: str, fb: FeedbackCreate):
    """
    Record a thumbs up/down on one assistant message.

    Two sinks on purpose. The rating is stored ON the message so it survives a
    reload and the UI can re-light the button; and it is appended to the run
    log, which is the append-only record you actually mine later — "which
    answers were bad, and what did the agent do on those runs" is a question
    about a *sequence of events*, and conversations.json only keeps the latest
    state of each message.
    """
    if fb.rating not in (1, -1, None):
        raise HTTPException(status_code=400, detail="rating must be 1, -1 or null")

    async with _locked_conversations(project_id) as conversations:
        conv = next((c for c in conversations if c["id"] == conversation_id), None)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        msg = next((m for m in conv.get("messages", []) if m.get("id") == message_id), None)
        if msg is None:
            raise HTTPException(status_code=404, detail="Message not found")
        if fb.rating is None:
            msg.pop("rating", None)
            msg.pop("rated_at", None)
        else:
            msg["rating"] = fb.rating
            msg["rated_at"] = time.time()
        save_conversations(project_id, conversations)
        log_msg = dict(msg)

    try:
        from memory.runlog import runlog
        runlog.log("feedback", rating=fb.rating, message=message_id,
                   conversation=conversation_id, project=project_id,
                   role=log_msg.get("role", ""), status=log_msg.get("status", ""),
                   duration_s=log_msg.get("duration_s"),
                   usage=log_msg.get("usage") or {},
                   preview=(log_msg.get("content") or "")[:300])
    except Exception as e:
        logger.warning(f"Could not write feedback to the run log: {e}")

    logger.info(f"Feedback {fb.rating!r} on message {message_id} "
                f"in conversation {conversation_id}")
    return {"status": "ok", "rating": fb.rating}


@app.get("/api/projects/{project_id}/conversations/{conversation_id}")
async def get_conversation_messages(project_id: str, conversation_id: str):
    conversations = load_conversations(project_id)
    conv = next((c for c in conversations if c["id"] == conversation_id), None)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv

#: chat commands the SERVER answers directly, no model involved.
#: /undo makes recovery a one-word action; /resume continues an interrupted
#: run; /checkpoints lists restore points; /commit is a manual git commit.
_SLASH_COMMANDS = {"/undo", "/checkpoints", "/commit", "/help", "/resume"}


async def _run_slash_command(cmd: str, workspace: str) -> str:
    """Execute an instant command and return the assistant reply (markdown)."""
    import checkpoints as cp
    if cmd == "/help":
        return ("**Commands**\n\n"
                "- `/undo` — restore the project to the last task-start "
                "checkpoint (undoes the last task's changes)\n"
                "- `/checkpoints` — list restore points; ask me to "
                "\"restore checkpoint <id>\" to pick one\n"
                "- `/resume` — continue the last interrupted task from where "
                "it stopped\n"
                "- `/commit` — commit the current working-tree changes to git\n"
                "- `/review`, `/stop`, `/new`, `/model` — handled in the UI")
    if cmd == "/checkpoints":
        cps = await asyncio.to_thread(cp.manager_for(workspace).list, 20)
        if not cps:
            return ("No checkpoints yet — one is taken at each task start and "
                    "before every batch of edits.")
        lines = ["**Checkpoints** (newest first — ⚑ marks a task start):", ""]
        for c in cps:
            when = datetime.fromtimestamp(c["ts"]).strftime("%H:%M:%S")
            lines.append(f"- {'⚑ ' if c.get('is_task_start') else ''}"
                         f"`{c['id'][:10]}` {when} — {c['label']}")
        lines.append("")
        lines.append("Say \"restore checkpoint `<id>`\" (or use `/undo` for "
                     "the most recent task start).")
        return "\n".join(lines)
    if cmd == "/undo":
        target = await asyncio.to_thread(cp.last_task_start, workspace)
        if not target:
            return "Nothing to undo — no task-start checkpoint found."
        mgr = cp.manager_for(workspace)
        would = await asyncio.to_thread(mgr.diff_names, target["id"])
        if not would:
            return (f"Nothing to undo — the project already matches the last "
                    f"task-start checkpoint `{target['id'][:10]}` "
                    f"({target['label']}).")
        outcome = await asyncio.to_thread(mgr.restore, target["id"])
        changed = outcome.get("files_changed", [])
        removed = outcome.get("files_removed", [])
        listing = "\n".join(f"- `{f}`" for f in (changed + removed)[:15])
        more = f"\n- …and {len(changed) + len(removed) - 15} more" \
            if len(changed) + len(removed) > 15 else ""
        return (f"↩ Restored checkpoint `{target['id'][:10]}` "
                f"({target['label']}).\n\n"
                f"{len(changed)} file(s) restored"
                + (f", {len(removed)} removed" if removed else "") + ":\n"
                + listing + more +
                "\n\nThe pre-undo state was checkpointed too — `/checkpoints` "
                "shows it if you change your mind.")
    if cmd == "/commit":
        # A15: known parallel commit path — deliberately NOT a second commit
        # implementation. The git primitive is the shared helper the engine
        # uses: gitops.commit_task (see core.py's task-end auto-commit, ~L791).
        # gitops.py is the single source of truth for how Aeve commits; only the
        # trigger (manual here vs. end-of-run there), the message, and the reply
        # formatting differ. This wrapper stays because the /commit reply text is
        # observable UI behavior and cannot be collapsed into core.py without
        # changing it. If commit SEMANTICS ever change, change gitops.commit_task
        # so both paths move together — do not fork the logic here.
        import gitops
        root = gitops.repo_root(workspace)
        if not root:
            return "This project folder is not a git repository."
        changes = await _collect_changes(workspace)
        files = [f["path"] for f in (changes.get("files") or [])]
        if not files:
            return "Working tree is clean — nothing to commit."
        commit = await asyncio.to_thread(
            gitops.commit_task, workspace, "manual commit via /commit",
            [os.path.join(workspace, f) for f in files])
        if not commit:
            return "Nothing was committed (files may be ignored or unchanged)."
        return (f"⎇ Committed {len(commit['files'])} file(s) as "
                f"`{commit['sha']}`:\n" +
                "\n".join(f"- `{f}`" for f in commit["files"][:20]))
    return f"Unknown command `{cmd}`. Try `/help`."


@app.get("/api/checkpoints")
async def list_checkpoints_endpoint(limit: int = Query(30)):
    active_id = DEFAULT_CONFIG.active_project_id
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == active_id), None)
    if not project:
        return {"checkpoints": []}
    import checkpoints as cp
    workspace = project_paths(project)[0]
    cps = await asyncio.to_thread(cp.manager_for(workspace).list,
                                  min(max(limit, 1), 100))
    return {"checkpoints": cps}


class RestoreModel(BaseModel):
    id: str


@app.post("/api/checkpoints/restore")
async def restore_checkpoint_endpoint(body: RestoreModel):
    if current_task.running:
        raise HTTPException(status_code=409,
                            detail="Stop the running task before restoring")
    active_id = DEFAULT_CONFIG.active_project_id
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == active_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="No active project")
    import checkpoints as cp
    workspace = project_paths(project)[0]
    try:
        outcome = await asyncio.to_thread(
            cp.manager_for(workspace).restore, body.id)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return outcome


@app.get("/api/task/resumable")
async def get_resumable():
    """Whether the last run in the active project was interrupted mid-task."""
    if current_task.running:
        return {"resumable": False}
    active_id = DEFAULT_CONFIG.active_project_id
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == active_id), None)
    if not project:
        return {"resumable": False}
    from thinking.run_state import interrupted
    state = await asyncio.to_thread(interrupted, project_paths(project)[0])
    if not state:
        return {"resumable": False}
    return {"resumable": True,
            "task": (state.get("task") or "")[:200],
            "phase": state.get("phase"),
            "conversation_id": state.get("conversation_id"),
            "steps_done": state.get("steps_done", 0)}


@app.post("/api/projects/{project_id}/conversations/{conversation_id}/messages")
async def post_message(project_id: str, conversation_id: str, msg: MessageCreate):
    """Accepts the message, saves it, and starts the agent in the background.

    This used to run the whole agent inline, so the HTTP request blocked for
    minutes and the UI could show nothing but a spinner. Now the timeline
    streams over /api/events while the task runs, and the final assistant
    message arrives in the TASK_DONE event (and on disk).
    """
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == project_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if current_task.running:
        raise HTTPException(status_code=409, detail="A task is already running")
    if not msg.content.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    # Claim the single-task slot before awaiting the conversation-file lock.
    # Otherwise two simultaneous POSTs can both observe `running == False` and
    # start separate engine threads after their independent writes complete.
    current_task.running = True

    user_msg = {
        "id": str(uuid.uuid4()),
        # This endpoint is a user submission, never an import mechanism.  A
        # caller-controlled `role` could otherwise forge assistant/system
        # history that the model reads on the next turn.
        "role": "user",
        "content": msg.content,
        "timestamp": time.time()
    }
    try:
        async with _locked_conversations(project_id) as conversations:
            conv = next((c for c in conversations if c["id"] == conversation_id), None)
            if not conv:
                raise HTTPException(status_code=404, detail="Conversation not found")
            conv.setdefault("messages", []).append(user_msg)
            # First message names the chat, so the sidebar reads like a task list
            if conv.get("title") in (None, "", "New chat", "New Chat"):
                first_line = msg.content.strip().splitlines()[0] if msg.content.strip() else ""
                if first_line:
                    conv["title"] = first_line[:60]
            save_conversations(project_id, conversations)
            conversation_title = conv.get("title")
    except Exception:
        current_task.running = False
        raise

    workspace = project_paths(project)[0]
    content = msg.content
    force_depth = None

    # ---- /resume: continue the interrupted run instead of starting over ----
    cmd_word = content.strip().split()[0].lower() if content.strip() else ""
    if cmd_word == "/resume":
        from thinking.run_state import interrupted, resume_prompt
        state = await asyncio.to_thread(interrupted, workspace)
        if not state:
            cmd_word = "__no_resume__"
        else:
            content = resume_prompt(state)
            force_depth = "direct"      # the research is already paid for
            cmd_word = ""               # fall through to the engine path

    # ---- instant server-side commands (no model, no engine) ----------------
    if cmd_word in _SLASH_COMMANDS - {"/resume"} or cmd_word == "__no_resume__":
        current_task.running = True
        current_task.gen += 1
        gen = current_task.gen
        current_task.prompt = msg.content
        current_task.started_at = time.time()
        current_task.project = project
        current_task.project_id = project_id
        current_task.conversation_id = conversation_id
        current_task.agent = None
        current_task.runner = None
        current_task.events = []
        _server_emit("TASK_START", {
            "gen": gen, "prompt": msg.content[:300], "project_id": project_id,
            "conversation_id": conversation_id,
            "started_at": current_task.started_at,
        })
        try:
            if cmd_word == "__no_resume__":
                reply, status = ("Nothing to resume — the last task in this "
                                 "project finished cleanly."), "done"
            else:
                reply, status = await _run_slash_command(cmd_word, workspace), "done"
        except Exception as e:
            logger.error(f"slash command {cmd_word} failed: {e}", exc_info=True)
            reply, status = f"Command failed: {e}", "error"
        await _finalize_task(gen, status, reply)
        return {"user_message": user_msg, "task": current_task.snapshot(),
                "title": conversation_title}

    current_task.running = True
    current_task.gen += 1
    gen = current_task.gen
    current_task.prompt = msg.content
    current_task.started_at = time.time()
    current_task.project = project
    current_task.project_id = project_id
    current_task.conversation_id = conversation_id
    current_task.agent = getattr(api, "agent", None)
    current_task.events = []
    _server_emit("TASK_START", {
        "gen": gen,
        "prompt": msg.content[:300],
        "project_id": project_id,
        "conversation_id": conversation_id,
        "started_at": current_task.started_at,
    })

    def make_coro():
        async def _run():
            from thinking.executor import set_workspace, reset_task_state
            set_workspace(workspace)
            reset_task_state()
            # Register persistent LSP overlay (optional, no-op if missing)
            try:
                import aeve_lsp
                aeve_lsp.register(workspace)
            except ImportError:
                pass
            # Passing conversation_id is what turns this from an isolated
            # request into a turn of an ongoing conversation: the engine loads
            # that chat's history before thinking, and appends to it after.
            # project_dir carries the ALREADY-RESOLVED workspace down to the
            # engine, so it never re-derives it from a possibly-stale config
            # snapshot and rebinds a mid-session-added project to the install
            # dir (S-W1).
            return await api.run_task(content,
                                      conversation_id=conversation_id,
                                      project_id=project_id,
                                      project_dir=workspace,
                                      force_task_depth=force_depth)
        return _run()

    runner = EngineRunner()
    current_task.runner = runner
    runner.start(make_coro, lambda status, result: _finalize_task(gen, status, result))

    return {"user_message": user_msg, "task": current_task.snapshot(),
            "title": conversation_title}


@app.get("/api/task")
async def get_task():
    """Current task status - lets a reloaded page restore the running banner."""
    snap = current_task.snapshot()
    if current_task.running and ui_bridge.current is not None:
        snap["question"] = ui_bridge.current.payload
    return snap


@app.post("/api/task/stop")
async def stop_task():
    if not current_task.running:
        return {"status": "idle"}
    gen = current_task.gen
    # 1. cooperative: the run's own agent (api.agent may have been swapped by a
    #    settings save mid-run — stop the one actually running)
    try:
        agent = current_task.agent
        if agent is not None:
            agent.stop("cancelled by user")
    except Exception:
        pass
    # 2. unblock any pending human-in-the-loop question the engine is awaiting
    _release_question()
    # 3. hard-cancel on this run's engine loop
    if current_task.runner is not None:
        current_task.runner.cancel()

    # 4. watchdog: keep re-cancelling (some library code retries straight
    #    through a CancelledError), and if the engine is wedged in blocking
    #    sync code where the cancel cannot land at all, close the run out
    #    UI-side anyway. The generation stamp keeps any late events from the
    #    zombie run out of the next task.
    runner = current_task.runner
    async def _watchdog():
        for _ in range(10):                 # re-cancel every 0.5s, close at 5s
            await asyncio.sleep(0.5)
            if not current_task.running or current_task.gen != gen:
                return                      # engine unwound properly
            if runner is not None:
                runner.cancel()             # hit the next await too
            _release_question()             # and any new question it raised
        await _finalize_task(gen, "cancelled",
                             "⏹ Stop requested. The engine did not unwind in "
                             "time (it may still be finishing a blocking call "
                             "in the background); its remaining output will be "
                             "ignored.")
    asyncio.create_task(_watchdog())
    return {"status": "stopping"}


@app.get("/api/events")
async def sse_events(replay: int = 0, conversation_id: str = ""):
    """Server-Sent Events feed of the live agent timeline.

    The client consumes this with a token-authenticated fetch stream (the
    injected fetch wrapper adds the header; EventSource cannot). `replay=1`
    first sends a TASK_SNAPSHOT carrying the buffered events of the task in
    flight, so a reloaded page rebuilds the timeline it missed.

    `conversation_id`, when given, scopes that replay: the buffered events of a
    task running in a DIFFERENT conversation are withheld, so opening one chat
    while a task runs in another no longer streams that other chat's tool
    output (which can include file contents) into this view. Omitted -> the
    old behaviour, for a client that does not send it.
    """
    q = hub.subscribe()

    async def gen():
        try:
            yield "retry: 2000\n\n"
            if replay:
                snap = current_task.snapshot()
                same_convo = current_task.conversation_id == conversation_id
                snap["events"] = (list(current_task.events)
                                  if current_task.running and same_convo else [])
                if current_task.running and same_convo and ui_bridge.current is not None:
                    snap["question"] = ui_bridge.current.payload
                yield f"data: {json.dumps({'type': 'TASK_SNAPSHOT', 'payload': snap})}\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    if conversation_id and ev.get("conversation_id") != conversation_id:
                        if ev.get("type") != "PROJECT_PROGRESS":
                            continue
                    yield f"data: {json.dumps(ev)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            hub.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store",
                                      "X-Accel-Buffering": "no"})


@app.get("/api/projects/{project_id}/changes")
async def get_changes(project_id: str):
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == project_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return await _collect_changes(project_paths(project)[0])


@app.get("/api/projects/{project_id}/diff")
async def get_diff(project_id: str, path: str = Query(...)):
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == project_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    root = project_paths(project)[0]
    try:
        full = str(safe_join(root, path))
    except PathNotAllowed:
        raise HTTPException(status_code=400, detail="Invalid path")
    rel = os.path.relpath(full, root).replace("\\", "/")
    diff_text = await asyncio.to_thread(_file_diff_sync, root, rel)
    return {"path": rel, "diff": diff_text}

#: Every top-level section a settings POST may carry, DERIVED from
#: settings_schema so the wire format cannot drift from the loader.
#:
#: The hand-written model this replaces declared five sections and omitted
#: `behaviour`, so the settings UI could POST an approval tier, receive a 200,
#: and have it silently discarded — a security control that appears saved but
#: is not. `aeve_api.update_settings` had already been fixed to handle the
#: field; the field never got that far, because the fix landed one layer below
#: the layer that dropped it.
def _settings_sections() -> tuple:
    import settings_schema
    return tuple(settings_schema.SECTIONS) + settings_schema.PASSTHROUGH_SECTIONS


SettingsUpdate = create_model(
    "SettingsUpdate",
    **{name: (Optional[Any], None) for name in _settings_sections()},
)

class ConversationUpdate(BaseModel):
    title: str

@app.get("/api/settings")
async def get_settings():
    # Masked: API-key values never leave the process. See AeveAPI.get_settings_public.
    return api.get_settings_public()

@app.post("/api/settings")
async def update_settings_endpoint(settings: SettingsUpdate):
    # Field-by-field copying was how `behaviour` got dropped: the model had no
    # such field, so there was no line to forget to write. Dumping every set
    # section means adding a setting cannot silently fail to save.
    update_data = {k: v for k, v in settings.model_dump(exclude_none=True).items()}

    api.update_settings(update_data)
    return {"status": "success"}

@app.get("/api/file-content")
async def get_file_content(path: str = Query(...), root: int = Query(0)):
    active_id = DEFAULT_CONFIG.active_project_id
    if not active_id:
        raise HTTPException(status_code=400, detail="No active project")

    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == active_id), None)
    if not project:
        raise HTTPException(status_code=400, detail="Project not found")
    paths = project_paths(project)
    if not (0 <= root < len(paths)) or not os.path.exists(paths[root]):
        raise HTTPException(status_code=400, detail="Folder not found")

    try:
        full_path = str(safe_join(paths[root], path))
    except PathNotAllowed:
        raise HTTPException(status_code=400, detail="Invalid path")
    
    if not os.path.exists(full_path) or not os.path.isfile(full_path):
        raise HTTPException(status_code=404, detail="File not found")
        
    # Check file size (< 2MB)
    if os.path.getsize(full_path) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large")
        
    # Read content
    try:
        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read file: {str(e)}")
        
    # Language detection
    ext = os.path.splitext(full_path)[1].lower()
    ext_map = {
        ".py": "python", ".js": "javascript", ".ts": "typescript",
        ".html": "html", ".css": "css", ".json": "json",
        ".md": "markdown", ".c": "c", ".cpp": "cpp", ".java": "java",
        ".rs": "rust", ".go": "go", ".rb": "ruby", ".toml": "toml",
        ".yaml": "yaml", ".yml": "yaml", ".xml": "xml", ".sql": "sql",
        ".sh": "shell", ".bat": "shell", ".txt": "plaintext"
    }
    language = ext_map.get(ext, "plaintext")
    
    return {
        "path": os.path.abspath(full_path),
        "content": content,
        "language": language
    }

@app.patch("/api/projects/{project_id}/conversations/{conversation_id}")
async def patch_conversation(project_id: str, conversation_id: str, conv_update: ConversationUpdate):
    async with _locked_conversations(project_id) as conversations:
        conv = next((c for c in conversations if c["id"] == conversation_id), None)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        conv["title"] = conv_update.title
        save_conversations(project_id, conversations)
        return dict(conv)

# --------------------------------------------------------------------------- #
# Attachments — files picked with the OS dialog land in the project's
# .aeve/uploads folder, where the agent's read tools can reach them.
# --------------------------------------------------------------------------- #
import base64
import re as _re

class UploadModel(BaseModel):
    name: str
    content_b64: str

_UPLOAD_MAX = 2 * 1024 * 1024   # 2 MB per file keeps prompts sane


@app.post("/api/projects/{project_id}/uploads")
async def upload_file(project_id: str, up: UploadModel):
    project = next((p for p in DEFAULT_CONFIG.projects if p["id"] == project_id), None)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    safe = _re.sub(r"[^\w.\- ()\[\]]+", "_", os.path.basename(up.name)).strip() or "file"
    try:
        blob = base64.b64decode(up.content_b64, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid file data")
    if len(blob) > _UPLOAD_MAX:
        raise HTTPException(status_code=400, detail="File too large (max 2 MB)")

    root = project_paths(project)[0]
    try:
        updir = str(safe_join(_project_aeve_dir(project), "uploads"))
        os.makedirs(updir, exist_ok=True)
        updir = str(safe_join(_project_aeve_dir(project), "uploads"))
    except (OSError, PathNotAllowed) as e:
        logger.error("Unsafe or inaccessible upload directory: %s", e)
        raise HTTPException(status_code=400, detail="Invalid project upload directory")
    def _write():
        stem, ext = os.path.splitext(safe)
        for n in range(1000):
            name = safe if n == 0 else f"{stem}-{n}{ext}"
            candidate = os.path.join(updir, name)
            try:
                # Exclusive creation closes the exists-then-write race between
                # two uploads with the same filename.
                with open(candidate, "xb") as f:
                    f.write(blob)
                return candidate
            except FileExistsError:
                continue
        raise OSError("could not allocate a unique upload filename")
    dest = await asyncio.to_thread(_write)
    rel = os.path.relpath(dest, root).replace("\\", "/")
    return {"path": rel, "name": os.path.basename(dest), "bytes": len(blob)}


# --------------------------------------------------------------------------- #
# MCP config — read/write mcp_config.json for the Settings popup.
# --------------------------------------------------------------------------- #

class McpConfigModel(BaseModel):
    content: str


_mcp_config_lock = asyncio.Lock()


def _mcp_config_path() -> Path:
    return APP_DIR / "mcp_config.json"


@app.get("/api/mcp-config")
async def get_mcp_config():
    p = _mcp_config_path()
    content = ""
    if p.exists():
        content = p.read_text(encoding="utf-8", errors="replace")
    servers = []
    try:
        data = json.loads(content or "{}")
        servers = list((data.get("mcpServers") or data.get("servers") or {}).keys())
    except Exception:
        pass
    return {"path": str(p), "content": content, "servers": servers}


@app.post("/api/mcp-config")
async def save_mcp_config(body: McpConfigModel):
    try:
        json.loads(body.content or "{}")
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {e}")
    import tempfile
    async with _mcp_config_lock:
        p = _mcp_config_path()
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".mcp_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body.content)
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    try:
        api._reload_agent()          # pick up new MCP servers on the next task
    except Exception as e:
        logger.warning(f"agent reload after MCP save failed: {e}")
    return {"status": "saved"}


from server_memory import router as memory_router
app.include_router(memory_router)

def start_bundled_ollama():
    import subprocess
    import atexit
    import os
    ollama_path = os.path.join(os.path.dirname(__file__), "ollama.exe")
    if os.path.exists(ollama_path):
        print(f"Starting bundled Ollama engine from {ollama_path}...")
        # 0x08000000 is CREATE_NO_WINDOW in Windows
        proc = subprocess.Popen([ollama_path, "serve"], creationflags=0x08000000)
        atexit.register(lambda: proc.terminate())

def main():
    start_bundled_ollama()
    nonce = os.environ.setdefault("AEVE_LAUNCH_NONCE", __import__("secrets").token_urlsafe(32))
    import socket
    requested = os.environ.get("AEVE_PORT")
    ports = [int(requested)] if requested else range(8000, 8020)
    listener = None
    for candidate in ports:
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", candidate))
            sock.listen(128)
            listener, port = sock, sock.getsockname()[1]
            break
        except OSError:
            sock.close()
    if listener is None:
        raise RuntimeError("no free port in range")
    print(f"Starting Aeve UI Server on http://localhost:{port}/?k={nonce}")
    # write it out so the desktop shell opens the right URL instead of a
    # hardcoded 8000 that may belong to something else entirely
    (APP_DIR / "server_port").write_text(str(port), encoding="utf-8")
    logger.info(f"Aeve API listening on 127.0.0.1:{port}")
    if os.environ.get("AEVE_DEV"):
        listener.close()  # reload needs to own/recreate the listener itself
        uvicorn.run(app, host="127.0.0.1", port=port, reload=True)
    else:
        uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port)).run(
            sockets=[listener])

if __name__ == "__main__":
    main()
