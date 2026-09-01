import pathlib
content = pathlib.Path('core.py').read_text(encoding='utf-8')
import re
content = re.sub(
    r'                    ph\.detail = \(f\"→ \{mode\}\".*?            if mode == triage\.CHAT:',
    '''            mode = triage.TASK
            depth = force_task_depth or getattr(self.config, "deliberation", "auto")
            if depth not in (triage.DIRECT, triage.DELIBERATE):
                depth = triage.DELIBERATE

            if False:''',
    content,
    flags=re.DOTALL
)
pathlib.Path('core.py').write_text(content, encoding='utf-8')
