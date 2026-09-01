import pathlib
content = pathlib.Path(r'D:\Aeve\core.py').read_text(encoding='utf-8')

# The function to insert
helper = '''
    def _condense_transcript(self, messages: list) -> str:
        log = []
        for msg in messages:
            role = msg.get("role", "")
            if role == "assistant":
                if msg.get("content"):
                    log.append(f"Thought: {msg['content']}")
                for tc in msg.get("tool_calls", []):
                    args_str = ""
                    if hasattr(tc, "function"):
                        name = tc.function.name
                        args_str = getattr(tc.function, "arguments", "")
                    elif isinstance(tc, dict) and "function" in tc:
                        name = tc["function"].get("name", "")
                        args_str = tc["function"].get("arguments", "")
                    else:
                        continue
                    if isinstance(args_str, str):
                        args_str = args_str[:500]
                    log.append(f"Action: {name} {args_str}")
            elif role == "tool":
                res = str(msg.get("content", ""))
                if len(res) > 300:
                    res = res[:150] + "\\n...[truncated]...\\n" + res[-150:]
                log.append(f"Result: {res}")
        return "\\n".join(log)

    async def _persist_turn('''

content = content.replace('    async def _persist_turn(', helper)

# Update _persist_turn to use it
old_call = '''        try:
            await self.record_interaction(
                task, decision_summary, final_summary, outcome,
                project_id, conversation_id, failure=failure)'''

new_call = '''        try:
            # Build condensed raw context
            raw_context = final_summary
            if hasattr(self.output_orchestrator, "messages"):
                condensed = self._condense_transcript(self.output_orchestrator.messages)
                if condensed.strip():
                    raw_context = f"{final_summary}\\n\\n--- CONDENSED EXECUTION LOG ---\\n{condensed}"

            await self.record_interaction(
                task, decision_summary, raw_context, outcome,
                project_id, conversation_id, failure=failure)'''

content = content.replace(old_call, new_call)
pathlib.Path(r'D:\Aeve\core.py').write_text(content, encoding='utf-8')
print("Patched core.py!")
