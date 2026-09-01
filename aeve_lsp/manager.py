# ──────────────────────────────────────────────────────────────────
# aeve_lsp/manager.py — Persistent LSP server manager
# ──────────────────────────────────────────────────────────────────
"""
Manages persistent LSP server subprocesses.  Lazy-starts a server the
first time a file of that language is checked, keeps it alive for
subsequent instant diagnostics, and shuts everything down cleanly.

Uses pylspclient for the JSON-RPC / LSP wire protocol.
"""

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional
from memory.logger import get_logger

from aeve_lsp.servers import (
    lang_for_ext, lang_id, server_available,
    server_cmd, server_settings, SERVERS,
)

logger = get_logger(__name__)

# ── Diagnostic representation ────────────────────────────────────

class Diagnostic:
    """A single LSP diagnostic, simplified."""
    __slots__ = ("line", "col", "severity", "message", "source")

    SEV_MAP = {1: "ERROR", 2: "WARNING", 3: "INFO", 4: "HINT"}

    def __init__(self, raw: dict):
        rng = raw.get("range", {}).get("start", {})
        self.line = rng.get("line", 0) + 1          # LSP is 0-indexed
        self.col = rng.get("character", 0)
        self.severity = self.SEV_MAP.get(raw.get("severity", 1), "ERROR")
        self.message = raw.get("message", "")
        self.source = raw.get("source", "")

    def __str__(self):
        return f"[Line {self.line}] [{self.severity}] {self.message}"


# ── Per-language server connection ───────────────────────────────

class _LspConnection:
    """One persistent connection to a single language server."""

    def __init__(self, lang: str, workspace_root: str):
        self.lang = lang
        self.workspace_root = workspace_root
        self.process: Optional[subprocess.Popen] = None
        self.client = None
        self.endpoint = None
        self._diagnostics: dict[str, list[Diagnostic]] = {}   # uri → diags
        self._lock = threading.Lock()
        self._ready = False
        self._opened_files: set[str] = set()

    # -- lifecycle ------------------------------------------------

    def start(self) -> bool:
        """Spawn the LSP server and run the initialize handshake."""
        cmd = server_cmd(self.lang)
        if not cmd:
            return False
        try:
            self.process = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                # Don't let the server inherit Aeve's console
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (FileNotFoundError, OSError) as e:
            logger.warning(f"aeve_lsp: could not start {cmd[0]}: {e}")
            return False

        try:
            from pylspclient import JsonRpcEndpoint, LspEndpoint, LspClient

            json_rpc = JsonRpcEndpoint(self.process.stdin, self.process.stdout)

            # Register callback for publishDiagnostics notifications
            notify_callbacks = {
                "textDocument/publishDiagnostics": self._on_diagnostics,
            }

            self.endpoint = LspEndpoint(
                json_rpc,
                notify_callbacks=notify_callbacks,
                timeout=10,
            )
            self.endpoint.daemon = True

            self.client = LspClient(self.endpoint)

            root_uri = Path(self.workspace_root).as_uri()
            self.client.initialize(
                processId=os.getpid(),
                rootUri=root_uri,
                rootPath=self.workspace_root,
                capabilities={
                    "textDocument": {
                        "publishDiagnostics": {"relatedInformation": True},
                        "synchronization": {
                            "didSave": True,
                            "willSave": False,
                        },
                    }
                },
                initializationOptions=server_settings(self.lang),
                workspaceFolders=[{"uri": root_uri, "name": os.path.basename(self.workspace_root)}],
                trace="off",
            )
            self.client.initialized()
            self._ready = True
            logger.info(f"aeve_lsp: {self.lang} server started ({cmd[0]})")
            return True

        except Exception as e:
            import traceback
            logger.warning(f"aeve_lsp: {self.lang} handshake failed: {e}\n{traceback.format_exc()}")
            self.stop()
            return False

    def stop(self):
        """Cleanly shut down the language server."""
        self._ready = False
        try:
            if self.client:
                self.client.shutdown()
                # exit is a notification, not a request
                self.endpoint.send_notification("exit")
        except Exception:
            pass
        try:
            if self.process and self.process.poll() is None:
                self.process.terminate()
                self.process.wait(timeout=3)
        except Exception:
            try:
                self.process.kill()
            except Exception:
                pass
        self.process = None
        self.client = None
        self.endpoint = None

    @property
    def alive(self) -> bool:
        return (
            self._ready
            and self.process is not None
            and self.process.poll() is None
        )

    # -- diagnostics ----------------------------------------------

    def _on_diagnostics(self, params):
        """Callback from pylspclient when server pushes diagnostics."""
        uri = params.get("uri", "").lower()
        raw_diags = params.get("diagnostics", [])
        with self._lock:
            self._diagnostics[uri] = [Diagnostic(d) for d in raw_diags]

    def get_diagnostics(self, file_path: str) -> Optional[list[Diagnostic]]:
        """
        Get cached diagnostics for a file.  If the file hasn't been
        opened yet, opens it and waits briefly for diagnostics.
        Returns None if no data is available (caller should fall back).
        """
        if not self.alive:
            return None

        uri = Path(file_path).as_uri().lower()

        # Open the file if we haven't already
        if uri not in self._opened_files:
            self._open_file(file_path, uri)

        # Wait a short time for diagnostics to arrive
        # (server may need a moment to analyze)
        with self._lock:
            cached = self._diagnostics.get(uri)
        if cached is not None:
            return cached

        # Wait up to 2 seconds for first diagnostics
        for _ in range(20):
            time.sleep(0.1)
            with self._lock:
                cached = self._diagnostics.get(uri)
            if cached is not None:
                return cached

        return None  # Server didn't respond in time, fall back to CLI

    def notify_change(self, file_path: str, content: str):
        """Notify the server that a file changed (after an edit)."""
        if not self.alive:
            return
        uri = Path(file_path).as_uri()
        try:
            self.endpoint.send_notification(
                "textDocument/didChange",
                textDocument={"uri": uri, "version": int(time.time())},
                contentChanges=[{"text": content}],
            )
            # Clear stale diagnostics so we wait for fresh ones
            with self._lock:
                self._diagnostics.pop(uri.lower(), None)
        except Exception:
            pass

    def _open_file(self, file_path: str, uri: str):
        """Send didOpen for a file."""
        try:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
            self.client.didOpen({
                "uri": uri,  # send original case to server
                "languageId": lang_id(self.lang),
                "version": 1,
                "text": text,
            })
            self._opened_files.add(uri.lower())
        except Exception as e:
            logger.debug(f"aeve_lsp: didOpen failed for {file_path}: {e}")


# ── Singleton manager ────────────────────────────────────────────

class LspManager:
    """
    Singleton that manages all LSP connections across languages.
    Lazy-starts servers on first use.
    """

    _instance: Optional["LspManager"] = None
    _lock = threading.Lock()

    def __init__(self, workspace_root: str):
        self.workspace_root = workspace_root
        self._connections: dict[str, _LspConnection] = {}
        self._failed: set[str] = set()   # languages we already tried and failed

    @classmethod
    def init(cls, workspace_root: str) -> "LspManager":
        """Initialize the global singleton."""
        with cls._lock:
            cls._instance = cls(workspace_root)
        return cls._instance

    @classmethod
    def instance(cls) -> Optional["LspManager"]:
        """Get the singleton (may be None if not initialized)."""
        return cls._instance

    def _get_connection(self, lang: str) -> Optional[_LspConnection]:
        """Get or lazily create a connection for a language."""
        if lang in self._failed:
            return None

        conn = self._connections.get(lang)
        if conn and conn.alive:
            return conn

        # Lazy start: check if server binary exists
        if not server_available(lang):
            self._failed.add(lang)
            return None

        # Start the server
        conn = _LspConnection(lang, self.workspace_root)
        if conn.start():
            self._connections[lang] = conn
            return conn
        else:
            self._failed.add(lang)
            return None

    # -- public API -----------------------------------------------

    def is_ready(self, lang: str) -> bool:
        """Check if an LSP server is available for a language."""
        if lang in self._failed:
            return False
        conn = self._connections.get(lang)
        return conn is not None and conn.alive

    def get_diagnostics(self, file_path: str) -> Optional[str]:
        """
        Get diagnostics formatted as a string (matching lsp_client.check_syntax output).
        Returns None to signal "fall back to CLI".
        """
        ext = os.path.splitext(file_path)[1]
        lang = lang_for_ext(ext)
        if not lang:
            return None

        conn = self._get_connection(lang)
        if not conn:
            return None

        diags = conn.get_diagnostics(file_path)
        if diags is None:
            return None

        if not diags:
            return "No syntax or type errors found! (LSP — full type checking)"

        # Only report errors and warnings, not hints
        errors = [d for d in diags if d.severity in ("ERROR", "WARNING")]
        if not errors:
            return "No syntax or type errors found! (LSP — full type checking)"

        lines = [f"Found {len(errors)} issues (LSP):"]
        for d in errors:
            lines.append(f"- {d}")
        return "\n".join(lines)

    def check_file(self, path: str):
        """
        Returns a verify.CheckResult if LSP has data, else None.
        """
        ext = os.path.splitext(path)[1]
        lang = lang_for_ext(ext)
        if not lang:
            return None

        conn = self._get_connection(lang)
        if not conn:
            return None

        diags = conn.get_diagnostics(path)
        if diags is None:
            return None

        # Import verify types lazily to avoid circular imports
        from thinking.verify import CheckResult, OK, BROKEN

        errors = [d for d in diags if d.severity in ("ERROR", "WARNING")]
        if not errors:
            return CheckResult(path, OK, None, "LSP")

        detail = "\n".join(str(d) for d in errors)
        return CheckResult(path, BROKEN, detail, "LSP")

    def notify_change(self, file_path: str, content: str):
        """Notify the appropriate LSP server that a file changed."""
        ext = os.path.splitext(file_path)[1]
        lang = lang_for_ext(ext)
        if not lang:
            return
        conn = self._connections.get(lang)
        if conn and conn.alive:
            conn.notify_change(file_path, content)

    def shutdown_all(self):
        """Shut down all running LSP servers."""
        for lang, conn in list(self._connections.items()):
            logger.info(f"aeve_lsp: shutting down {lang} server")
            conn.stop()
        self._connections.clear()
        self._failed.clear()
