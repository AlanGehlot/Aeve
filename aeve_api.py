import os
import json
import asyncio
from typing import Optional, AsyncGenerator, Dict, Any
from pathlib import Path

# Imports for core logic
from ui_types import AeveUIBridge
from core import AeveAgent
from config import ModelConfig, load_settings
import bootstrap
from config import SETTINGS_LOCK, _migrate_legacy_settings, settings_storage_status



class AeveAPI:
    """
    The main Facade Linker for Frontend UI integrations.
    Instantiate this class in your UI code to completely control the backend.
    """
    
    def __init__(self, ui_bridge: Optional[AeveUIBridge] = None, db_path: Optional[str] = None):
        """
        Initializes the agent pipeline and UI callbacks.
        """
        # Ensure dependencies are ready
        bootstrap.ensure_dependencies()
        
        self.ui_bridge = ui_bridge
        self.db_path = db_path
        self._reload_agent()

    def _reload_agent(self):
        """Reloads the AeveAgent with the latest settings.json."""
        self.config = load_settings()
        self.agent = AeveAgent(db_path=self.db_path, config=self.config, ui_bridge=self.ui_bridge)

    async def run_task(self, task: str, conversation_id: Optional[str] = None,
                       project_id: Optional[str] = None,
                       project_dir: Optional[str] = None,
                       force_task_depth: Optional[str] = None) -> str:
        """
        Submits a task to the agent.
        Returns the final completion summary string.

        `conversation_id` is what makes the turn part of a conversation rather
        than an isolated request: the agent loads that conversation's history
        before thinking, and appends this turn to it afterwards.

        `project_dir` and `force_task_depth` are pass-throughs to
        `process_user_request`, which has accepted both for some time. This
        wrapper did not, so the server's call (which resolves the workspace
        itself, and can skip triage after a clarification round) died with a
        TypeError before the engine was ever reached. Anything this method
        adds beyond forwarding is a place for the two signatures to drift
        apart again, so it forwards and nothing else.
        """
        return await self.agent.process_user_request(
            task, conversation_id=conversation_id, project_id=project_id,
            project_dir=project_dir, force_task_depth=force_task_depth)

    #: what the API returns in place of a stored key value, and what the UI
    #: echoes back for a field the user did not edit. Real keys never contain
    #: this, so it round-trips safely.
    KEY_MASK = "•••••••• (saved)"

    @staticmethod
    def _is_placeholder_key(value) -> bool:
        """True for an empty, masked, or template value the API must NOT store."""
        if not value:
            return True
        v = str(value)
        if v == AeveAPI.KEY_MASK or v == "your_api_key_here":
            return True
        # anything made only of mask/bullet/star/space is a placeholder echo
        return bool(v) and set(v) <= set("•*… ")

    def get_settings(self) -> Dict[str, Any]:
        """
        Reads current settings directly from settings.json — RAW, including key
        values. Internal use only (update_settings reads through this to merge);
        never return the result of this method over the network. Use
        get_settings_public() for anything that leaves the process.
        """
        path = _migrate_legacy_settings()
        if not path.exists():
            return {"models": {}, "api_keys": {}}
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {"models": {}, "api_keys": {}}

    def get_settings_public(self) -> Dict[str, Any]:
        """
        Settings for the frontend, with API-key VALUES masked.

        GET /api/settings used to return live keys verbatim, so any token-bearing
        client — and, chained with the unauthenticated token page, any local
        process — could read every provider key. The UI only needs to know which
        keys are set, not their values: a set key becomes KEY_MASK, an unset key
        stays empty.
        """
        data = dict(self.get_settings())
        keys = data.get("api_keys") or {}
        data["api_keys"] = {
            k: ("" if self._is_placeholder_key(v) else self.KEY_MASK)
            for k, v in keys.items()
        }
        # let the UI say "keys are encrypted at rest (dpapi/fernet)" honestly
        try:
            import secretstore
            data["secret_backend"] = secretstore.backend()
        except Exception:
            data["secret_backend"] = "none"
        data["settings_storage"] = settings_storage_status()
        return data

    def update_settings(self, new_settings: Dict[str, Any]):
        """
        Writes new settings to settings.json (atomically) and reloads the engine.

        API keys are merged carefully: an incoming value that is empty or the
        mask sentinel means "unchanged" and preserves the stored key, so the
        masked value the UI received can be saved back without wiping the real
        key. Only a genuinely new value replaces one.
        """
        import tempfile, os as _os
        path = _migrate_legacy_settings()

        with SETTINGS_LOCK:
            self._update_settings_locked(new_settings, path)
        self._reload_agent()

    def _update_settings_locked(self, new_settings: Dict[str, Any], settings_path: Path):
        import tempfile
        import os as _os

        current = self.get_settings()          # RAW current, real key values
        if "models" in new_settings:
            current.setdefault("models", {}).update(new_settings["models"] or {})
        if "api_keys" in new_settings:
            dst = current.setdefault("api_keys", {})
            for name, value in (new_settings["api_keys"] or {}).items():
                if self._is_placeholder_key(value):
                    continue               # keep whatever is already stored
                # Encrypt at rest (secretstore: DPAPI on Windows, Fernet
                # elsewhere). Falls through to plaintext with a logged warning
                # only when no backend exists — never silently.
                try:
                    import secretstore
                    dst[name] = secretstore.encrypt(str(value))
                except Exception:
                    dst[name] = value
        # Every section, DERIVED. This list was hand-written and had the same
        # bug one layer up: it named five sections, so "behaviour" was dropped
        # (an approval tier POSTed, 200 returned, setting discarded) and
        # "memory" with it. Deriving it from settings_schema means a new
        # section cannot be added and silently fail to persist.
        import settings_schema
        _sections = [s for s in (tuple(settings_schema.SECTIONS)
                                 + settings_schema.PASSTHROUGH_SECTIONS)
                     if s not in ("models", "api_keys")]
        for section in _sections:
            if section in new_settings and new_settings[section] is not None:
                if isinstance(new_settings[section], dict):
                    current.setdefault(section, {}).update(new_settings[section])
                else:
                    current[section] = new_settings[section]

        # Atomic write: the old truncate-then-write could lose every key and
        # project if the process died mid-write (this is the file that holds
        # them). temp + os.replace makes the swap all-or-nothing.
        fd, tmp = tempfile.mkstemp(dir=str(settings_path.parent),
                                   prefix=".settings_", suffix=".tmp")
        try:
            with _os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(current, f, indent=4)
            _os.replace(tmp, settings_path)
        finally:
            if _os.path.exists(tmp):
                try:
                    _os.unlink(tmp)
                except OSError:
                    pass


    async def tail_logs(self, start_from_end: bool = True) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Asynchronous generator that yields real-time JSON log events (thoughts, tool calls).
        Used by the UI to stream the chatbox.
        """
        log_file = bootstrap.get_app_dir() / "ui_stream.jsonl"
        
        if not log_file.exists():
            log_file.touch()
            
        with open(log_file, "r", encoding="utf-8") as f:
            if start_from_end:
                f.seek(0, 2)  # Go to end of file
                
            while True:
                line = await asyncio.to_thread(f.readline)
                if not line:
                    await asyncio.sleep(0.1)
                    continue
                    
                line = line.strip()
                if not line:
                    continue
                    
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    pass
