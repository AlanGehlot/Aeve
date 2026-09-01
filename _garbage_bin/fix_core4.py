import pathlib, re
content = pathlib.Path('core.py').read_text(encoding='utf-8')

replacement = '''            # --- PHASE 1: LONG-TERM MEMORY ---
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

                retrieval_query = build_retrieval_query(task, history)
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
                    context = f"Recent Context Tags (Full search failed):\\n{recent_tags_str}"'''

content = re.sub(
    r'            # --- PHASE 1: LONG-TERM MEMORY ---.*?                    context = \"Recent context unavailable due to search failure\.\"',
    replacement,
    content,
    flags=re.DOTALL
)
pathlib.Path('core.py').write_text(content, encoding='utf-8')
