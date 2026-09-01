import pathlib
import re

content = pathlib.Path('core.py').read_text(encoding='utf-8')

# 1. Add import asyncio
if 'import asyncio' not in content[:500]:
    content = 'import asyncio\n' + content

# 2. Triage Phase Replacement
triage_pattern = re.compile(
    r'            with self\.budget\.phase\("triage"\) as ph:.*?            if mode == triage\.CHAT:',
    re.DOTALL
)
triage_replacement = '''            # Triage UI bypassed
            mode = triage.TASK
            depth = force_task_depth or getattr(self.config, "deliberation", "auto")
            if depth not in (triage.DIRECT, triage.DELIBERATE):
                depth = triage.DELIBERATE

            if False:'''
content = triage_pattern.sub(triage_replacement, content, count=1)

# 3. Memory Phase Replacement
memory_pattern = re.compile(
    r'            # --- PHASE 1: LONG-TERM MEMORY ---.*?            if context:',
    re.DOTALL
)
memory_replacement = '''            # --- PHASE 1: LONG-TERM MEMORY ---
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
                    context = f"Recent Context Tags (Full search failed):\\n{recent_tags_str}"

            if context:'''
content = memory_pattern.sub(memory_replacement, content, count=1)

pathlib.Path('core.py').write_text(content, encoding='utf-8')
print("Done")
