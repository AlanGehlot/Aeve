import pathlib
content = pathlib.Path('core.py').read_text(encoding='utf-8')
import re
content = re.sub(
    r'                convo_cutoff = self\.history\.elided_before\(conversation_id\).*?                    exclude_conversation_after=convo_cutoff\)',
    '''                try:
                    convo_cutoff = self.history.elided_before(conversation_id)
                    context = await self.memory_pipeline.get_context(
                        query=retrieval_query, top_k=5, project_id=project_id,
                        exclude_conversation_id=conversation_id, budget=self.budget,
                        exclude_conversation_after=convo_cutoff)
                except Exception as e:
                    logger.warning(f"Memory retrieval failed: {e}")
                    context = "Recent context unavailable due to search failure."''',
    content,
    flags=re.DOTALL
)
pathlib.Path('core.py').write_text(content, encoding='utf-8')
