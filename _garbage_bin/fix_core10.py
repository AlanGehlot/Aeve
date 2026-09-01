import pathlib
content = pathlib.Path('core.py').read_text(encoding='utf-8')
content = content.replace('            mode = triage.TASK', '            router_model = getattr(self.config, "router_model", None) or getattr(self.config, "thinking_model", None)\n            mode = triage.TASK')
pathlib.Path('core.py').write_text(content, encoding='utf-8')
