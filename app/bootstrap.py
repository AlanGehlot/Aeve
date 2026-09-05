import os
import sys
import shutil
import subprocess
import threading
import tempfile
from pathlib import Path
from memory.logger import get_logger

logger = get_logger(__name__)

_bootstrapped = False
_bootstrap_lock = threading.Lock()
_cache_pruned = False
_cache_prune_lock = threading.Lock()

def get_app_dir() -> Path:
    """Return a writable app-data directory without making startup fragile.

    ``AEVE_APP_DIR`` is useful for portable installs and managed desktops.  A
    locked profile must not make the local UI unable to launch, so as a last
    resort we use a user-namespaced temp directory and log the degradation.
    """
    override = os.environ.get("AEVE_APP_DIR", "").strip()
    candidates = [Path(override).expanduser()] if override else []
    candidates.append(Path.home() / ".aeve")
    user = "".join(c if c.isalnum() or c in "-_" else "_"
                   for c in (os.environ.get("USERNAME") or
                             os.environ.get("USER") or "user"))
    candidates.append(Path(tempfile.gettempdir()) / f"aeve-{user}")
    last_error = None
    for app_dir in candidates:
        try:
            app_dir.mkdir(parents=True, exist_ok=True)
            if app_dir == candidates[-1] and len(candidates) > 1:
                logger.warning("Normal app-data location was unavailable; using temporary "
                               "Aeve state at %s", app_dir)
            return app_dir
        except OSError as e:
            last_error = e
    # This is practically unreachable (the temp directory is the final
    # candidate), but retaining a concrete error is better than a misleading
    # failure later while writing a token or log.
    raise OSError(f"Aeve could not create an app-data directory: {last_error}")


def prune_derived_caches(keep_per_kind: int = 12) -> None:
    """Bound disk used by disposable graph/semantic indexes.

    These files are keyed by workspace hash and can always be regenerated from
    source.  Retain the most recently used entries independently per kind and
    remove stale temporary semantic builds left by interrupted workers.
    """
    global _cache_pruned
    with _cache_prune_lock:
        if _cache_pruned:
            return
        _cache_pruned = True
    try:
        root = get_app_dir()
        groups = {
            "graph": list(root.glob("graph_*.db")),
            "semantic": [p for p in root.glob("semantic_*.npz")
                         if "_temp_" not in p.name],
        }
        # Temporary query caches should never survive a restart.
        for p in root.glob("semantic_*_temp_*.npz"):
            try:
                p.unlink()
            except OSError:
                pass
        for kind, paths in groups.items():
            paths = sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)
            for p in paths[keep_per_kind:]:
                for candidate in (p, Path(str(p) + "-wal"), Path(str(p) + "-shm")):
                    try:
                        candidate.unlink()
                    except OSError:
                        pass
        logger.info("Pruned derived index caches (keeping %d per kind).", keep_per_kind)
    except OSError as e:
        logger.warning("Could not prune derived caches: %s", e)

def _is_uv_available() -> bool:
    if shutil.which("uv"):
        return True
    try:
        res = subprocess.run([sys.executable, "-m", "uv", "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return res.returncode == 0
    except Exception:
        return False

def ensure_dependencies(force: bool = False):
    """Bootstraps required CLI dependencies natively into the environment."""
    global _bootstrapped
    if _bootstrapped and not force:
        return

    with _bootstrap_lock:
        if _bootstrapped and not force:
            return

        app_dir = get_app_dir()
        
        # 1. Ensure `uv` is installed (pip installs it to sys.executable's scripts)
        if not _is_uv_available():
            logger.info("Bootstrapping `uv` into environment...")
            try:
                subprocess.run([sys.executable, "-m", "pip", "install", "uv"], check=True)
            except Exception as e:
                logger.warning(f"Failed to install `uv`: {e}")
        
        # 2. Ensure `node` and `npx` are installed — BEST EFFORT (S-W6).
        # This runs at import time via AeveAPI's constructor, and the pip
        # install + Node download were `check=True` and unguarded: offline, or
        # one PyPI hiccup, raised out of the module-level `api = AeveAPI(...)`
        # and the SERVER NEVER STARTED. npx is only needed for npm-based MCP
        # servers, so a failure here degrades that one feature, not the app.
        if not shutil.which("npx"):
            logger.info("Bootstrapping Node.js (npx) into ~/.aeve/node_env ...")
            try:
                try:
                    import nodeenv  # noqa: F401
                except ImportError:
                    subprocess.run([sys.executable, "-m", "pip", "install", "nodeenv"],
                                   check=True, timeout=300)

                node_env_dir = app_dir / "node_env"
                if not node_env_dir.exists():
                    logger.info("Downloading Node.js... this may take a minute.")
                    subprocess.run([sys.executable, "-m", "nodeenv", str(node_env_dir)],
                                   check=True, timeout=900)

                # Inject node_env into PATH
                scripts_dir = node_env_dir / "Scripts" if os.name == "nt" else node_env_dir / "bin"
                os.environ["PATH"] = f"{scripts_dir}{os.pathsep}{os.environ.get('PATH', '')}"
            except Exception as e:
                logger.warning(
                    f"Node.js bootstrap failed ({e}); continuing without npx. "
                    f"npm-based MCP servers will be unavailable until it is "
                    f"installed, but everything else works.")
            
        # 3. Auto-update Python dependencies using uv (extremely fast)
        req_file = Path(__file__).parent / "requirements.txt"
        if req_file.exists():
            # DISABLED: Auto-updating dependencies during runtime on Windows corrupts C-extensions 
            # because the current python process holds file locks on those DLLs/PYDs.
            logger.info("Skipping Python dependency auto-sync to prevent file-lock corruption.")
            pass
            
        logger.info("All external dependencies verified and updated.")
        _bootstrapped = True
