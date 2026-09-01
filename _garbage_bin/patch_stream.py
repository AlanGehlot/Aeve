import re
import pathlib

content = pathlib.Path(r'D:\Aeve\memory\ui_stream.py').read_text(encoding='utf-8')

# 1. Add initialization for the live MD transcript in __init__
init_hook = '''        except OSError:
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
                f.write(f"\\n\\n# --- Session Start: {datetime.utcnow().isoformat()} ---\\n\\n")
        except OSError:
            pass'''

content = re.sub(
    r'except OSError:\n\s+pass',
    init_hook,
    content,
    count=1
)

# 2. Add a helper method to append to the MD file
helper_method = '''    def _write_event(self, event_type: str, data: dict):
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "timestamp": datetime.utcnow().isoformat() + "Z",
                    "type": event_type,
                    "data": data
                }) + "\\n")
        except Exception:
            pass
            
    def _append_md(self, text: str):
        try:
            with open(self.md_log_file, "a", encoding="utf-8") as f:
                f.write(text + "\\n\\n")
                f.flush()
        except Exception:
            pass'''

content = re.sub(
    r'def _write_event.*?pass',
    helper_method,
    content,
    flags=re.DOTALL
)

# 3. Inject MD appends into the logging functions
content = content.replace(
    'self._write_event("thought", {"message": message})',
    'self._write_event("thought", {"message": message})\n        self._append_md(f"**Thought:**\\n{message}")'
)

content = content.replace(
    'self._write_event("tool_call", {"tool": tool_name, "args": args})',
    'self._write_event("tool_call", {"tool": tool_name, "args": args})\n        self._append_md(f"**Tool Call ({tool_name}):**\\n`json\\n{json.dumps(args, indent=2)}\\n`")'
)

content = content.replace(
    'self._write_event("tool_result", {"tool": tool_name, "result": result_str})',
    'self._write_event("tool_result", {"tool": tool_name, "result": result_str})\n        self._append_md(f"**Tool Result ({tool_name}):**\\n`\\n{result_str[:1000]}\\n... (truncated)\\n`" if len(result_str) > 1000 else f"**Tool Result ({tool_name}):**\\n`\\n{result_str}\\n`")'
)

content = content.replace(
    'self._write_event("error", {"error": error})',
    'self._write_event("error", {"error": error})\n        self._append_md(f"**ERROR:** {error}")'
)

pathlib.Path(r'D:\Aeve\memory\ui_stream.py').write_text(content, encoding='utf-8')
print("Patched ui_stream.py to include live_transcript.md")
