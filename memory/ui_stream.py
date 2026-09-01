import json
import os
from datetime import datetime
from pathlib import Path
import bootstrap

class UIStreamLogger:
    """
    Singleton logger that writes structured JSONL events to .aeve/ui_stream.jsonl
    Used by the frontend chatbox to render the agent's real-time actions.
    """
    _instance = None
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(UIStreamLogger, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance
        
    def __init__(self):
        if self._initialized:
            return
            
        self._initialized = True
        app_dir = bootstrap.get_app_dir()
        self.log_file = app_dir / "ui_stream.jsonl"

        # This file only ever grew. It exists for live rendering (the durable
        # copy of each task's events is saved with the conversation), so on
        # startup an oversized one is archived rather than appended to forever.
        try:
            if self.log_file.exists() and self.log_file.stat().st_size > 5 * 1024 * 1024:
                old = self.log_file.with_suffix(".jsonl.old")
                if old.exists():
                    old.unlink()
                os.replace(self.log_file, old)
        except OSError:
            pass
            
        # Live MD Transcript setup
        self.md_log_file = app_dir / "logs" / "live_transcript.md"
        try:
            self.md_log_file.parent.mkdir(parents=True, exist_ok=True)
            if self.md_log_file.exists() and self.md_log_file.stat().st_size > 2 * 1024 * 1024:
                old = self.md_log_file.with_suffix(".md.old")
                if old.exists(): old.unlink()
                os.replace(self.md_log_file, old)
            
            # Start a new session block
            with open(self.md_log_file, "a", encoding="utf-8") as f:
                f.write(f"\n\n# --- Session Start: {datetime.utcnow().isoformat()} ---\n\n")
        except OSError:
            pass

        # Ensure file exists
        if not self.log_file.exists():
            self.log_file.touch()
            
    #: high-frequency transient events that stream to the UI but are NOT worth
    #: a disk write each — an ASSISTANT_DELTA can fire several times a second,
    #: and the full text arrives later as a normal AGENT_THINKING / the reply
    _NO_DISK = {"ASSISTANT_DELTA", "ASSISTANT_STREAM_END"}

    def _write_event(self, event_type: str, payload: dict):
        if event_type in self._NO_DISK:
            return                      # SSE fan-out happens in the server hook
            
        event = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "type": event_type,
            "payload": payload
        }
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(event) + "\n")
        except Exception:
            pass
            
        # Write to the live MD transcript
        try:
            with open(self.md_log_file, "a", encoding="utf-8") as f:
                if event_type == "AGENT_THINKING":
                    f.write(f"**Thought:**\n{payload.get('message', '')}\n\n")
                elif event_type == "TOOL_CALL":
                    f.write(f"**Tool Call ({payload.get('tool_name')}):**\n```json\n{json.dumps(payload.get('args',{}), indent=2)}\n```\n\n")
                elif event_type == "TOOL_RESULT":
                    res = str(payload.get('result', ''))
                    if len(res) > 1000:
                        res = res[:1000] + "\n... (truncated)"
                    f.write(f"**Tool Result ({payload.get('tool_name')}):**\n```\n{res}\n```\n\n")
                elif event_type == "ERROR":
                    f.write(f"**ERROR:** {payload.get('message', '')}\n\n")
                f.flush()
        except Exception:
            pass

    def log_thought(self, message: str):
        self._write_event("AGENT_THINKING", {"message": message})

    def log_assistant_delta(self, text: str, phase: str = "execution",
                            start: bool = False):
        """A live slice of the assistant's reply, as it is being generated."""
        self._write_event("ASSISTANT_DELTA",
                          {"text": text, "phase": phase, "start": start})

    def log_assistant_stream_end(self, phase: str = "execution"):
        self._write_event("ASSISTANT_STREAM_END", {"phase": phase})

    def log_phase(self, name: str, state: str, seconds: float = 0.0,
                  detail: str = ""):
        """
        Mark a pipeline stage starting or finishing.

        Without these the UI shows tool rows and thinking blocks but nothing
        about the structure around them, so a 107-second turn looks like one
        undifferentiated wait. `state` is "start" or "end"; the UI renders a
        running stage with a spinner and a finished one with its duration, so
        it is visible *while* it happens rather than only in the summary.
        """
        self._write_event("PHASE", {"name": name, "state": state,
                                    "seconds": round(seconds, 2),
                                    "detail": detail})
        
    def log_tool_call(self, tool_name: str, args: dict):
        self._write_event("TOOL_CALL", {"tool_name": tool_name, "args": args})
        
    def log_tool_result(self, tool_name: str, result: str):
        # Truncate extremely long results for the UI
        if len(result) > 2000:
            result = result[:1000] + "\n\n...[Truncated for UI]...\n\n" + result[-1000:]
        self._write_event("TOOL_RESULT", {"tool_name": tool_name, "result": result})
        
    def log_tradeoff(self, matrix_dict: dict):
        self._write_event("TRADE_OFF_MATRIX", matrix_dict)
        
    def log_error(self, error: str):
        self._write_event("ERROR", {"message": error})

# Global instance for easy importing
stream_logger = UIStreamLogger()
