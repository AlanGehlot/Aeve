import pathlib

content = pathlib.Path(r'D:\Aeve\core.py').read_text(encoding='utf-8')

old_persist = '''        try:
            await self.record_interaction(
                task, decision_summary, final_summary, outcome=outcome,
                project_id=project_id, conversation_id=conversation_id,
                failure=failure or getattr(self.budget, "stop_reason", "") or "",
                phase=(getattr(self.budget, "failed_phase", "")
                       or getattr(self.budget, "last_phase", "") or ""))
        except BaseException as e:'''

new_persist = '''        try:
            # Grab the actual raw transcript to store in FAISS instead of just the summary!
            msgs = []
            if hasattr(self, "thinker") and hasattr(self.thinker, "messages") and self.thinker.messages:
                msgs.extend(self.thinker.messages)
            if hasattr(self, "output_orchestrator") and hasattr(self.output_orchestrator, "messages") and self.output_orchestrator.messages:
                msgs.extend(self.output_orchestrator.messages)
            
            raw_transcript = self._condense_transcript(msgs) if msgs else final_summary

            await self.record_interaction(
                task, decision_summary, raw_transcript, outcome=outcome,
                project_id=project_id, conversation_id=conversation_id,
                failure=failure or getattr(self.budget, "stop_reason", "") or "",
                phase=(getattr(self.budget, "failed_phase", "")
                       or getattr(self.budget, "last_phase", "") or ""))
        except BaseException as e:'''

content = content.replace(old_persist, new_persist)
pathlib.Path(r'D:\Aeve\core.py').write_text(content, encoding='utf-8')
print("Patched core.py to save the condensed raw transcript to FAISS!")
