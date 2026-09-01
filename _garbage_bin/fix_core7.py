import pathlib
content = pathlib.Path('core.py').read_text(encoding='utf-8')
content = content.replace('retrieval_query = build_retrieval_query(task, history)', 'retrieval_query = await build_retrieval_query(task, history, model=router_model, budget=self.budget, recent_tags=recent_tags_str)')
pathlib.Path('core.py').write_text(content, encoding='utf-8')
