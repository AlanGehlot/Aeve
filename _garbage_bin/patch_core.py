import pathlib

content = pathlib.Path(r'D:\Aeve\core.py').read_text(encoding='utf-8')

# Find the calls to self.thinker.process_task and self._execute_with_verification
# and change task=task to task=retrieval_query.
# Let's just use string replacement.

old_exec1 = '''                final_summary = await self._execute_with_verification(
                    task, decision_summary, history=history,
                    memory_context=context, direct=True, run_state=run_state,
                    build_check=did_plan)'''

new_exec1 = '''                # Pass the EXPANDED query to the LLM, not the ambiguous original task
                final_summary = await self._execute_with_verification(
                    retrieval_query, decision_summary, history=history,
                    memory_context=context, direct=True, run_state=run_state,
                    build_check=did_plan)'''

content = content.replace(old_exec1, new_exec1)

old_exec2 = '''            final_summary = await self._execute_with_verification(
                task, decision_summary, history=history, run_state=run_state)'''

new_exec2 = '''            # Pass the EXPANDED query to the LLM
            final_summary = await self._execute_with_verification(
                retrieval_query, decision_summary, history=history, run_state=run_state)'''

content = content.replace(old_exec2, new_exec2)

old_think = '''            architectural_decision = await self.thinker.process_task(
                task=task, memory_context=context, history=history,
                skip_tradeoff=(mode == triage.ASK))'''

new_think = '''            architectural_decision = await self.thinker.process_task(
                task=retrieval_query, memory_context=context, history=history,
                skip_tradeoff=(mode == triage.ASK))'''

content = content.replace(old_think, new_think)

pathlib.Path(r'D:\Aeve\core.py').write_text(content, encoding='utf-8')
print("Patched core.py to pass the EXPANDED query to the Main LLMs instead of the raw task!")
