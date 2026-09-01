import pathlib

lines = pathlib.Path('core.py.orig').read_text(encoding='utf-8').splitlines(True)

start_idx = -1
end_idx = -1

for i, line in enumerate(lines):
    if "router_model = (getattr(self.config, \"router_model\", None)" in line:
        start_idx = i
    if "exclude_conversation_after=convo_cutoff)" in line:
        end_idx = i

if start_idx != -1 and end_idx != -1:
    new_block = """            # --- TRIAGE UI BYPASSED ---
            router_model = (getattr(self.config, "router_model", None)
                            or getattr(self.config, "thinking_model", None))
            
            mode = triage.TASK
            depth = force_task_depth or getattr(self.config, "deliberation", "auto")
            if depth not in (triage.DIRECT, triage.DELIBERATE):
                depth = triage.DELIBERATE

            # --- PHASE 1: LONG-TERM MEMORY ---
            logger.info("PHASE 1: Retrieving Context via 3-Tier Router...")
            with self.budget.phase("memory"):
                # Fetch recent tags to give the Query Expander a "table of contents"
                loop = asyncio.get_running_loop()
                recent_mems = await loop.run_in_executor(
                    None, lambda: self.memory_pipeline.store.list_summaries(
                        project_id=project_id, limit=30))
                recent_tags_list = []
                for m in recent_mems:
                    if m.get("tags"):
                        recent_tags_list.append(f"[{m['id']}] " + ", ".join(m["tags"]))
                recent_tags_str = "\\n".join(recent_tags_list)

                retrieval_query = await build_retrieval_query(
                    task, history, model=router_model, budget=self.budget,
                    recent_tags=recent_tags_str)
                if retrieval_query != task:
                    logger.info(f"Retrieval query expanded from history: "
                                f"{retrieval_query[:120]!r}")
                try:
                    convo_cutoff = self.history.elided_before(conversation_id)
                    context = await self.memory_pipeline.get_context(
                        query=retrieval_query, top_k=5, project_id=project_id,
                        exclude_conversation_id=conversation_id, budget=self.budget,
                        exclude_conversation_after=convo_cutoff)
                except Exception as e:
                    logger.warning(f"Memory retrieval failed: {e}")
                    context = f"Recent Context Tags (Full search failed):\\n{recent_tags_str}\\n"
"""
    del lines[start_idx:end_idx+1]
    lines.insert(start_idx, new_block)

content = "".join(lines)
if 'import asyncio' not in content[:500]:
    content = 'import asyncio\n' + content

pathlib.Path('core.py').write_text(content, encoding='utf-8')
print(f"Replaced {start_idx} to {end_idx}")
