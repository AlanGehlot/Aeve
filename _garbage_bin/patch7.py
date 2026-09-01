import sys

def patch_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        content = f.read()

    old_block = '''            try:
                from aeve_graph.repomap import repo_map_for
                from thinking.executor import workspace_root, relevant_code_for
                loop = asyncio.get_running_loop()
                repo_map = await loop.run_in_executor(
                    None, lambda: repo_map_for(workspace_root(), 1200))
                relevant = await relevant_code_for(task, 6)
            except Exception as e:
                logger.warning(f"repo map / relevant-code skipped: {e}")'''

    new_block = '''            if not is_question:
                try:
                    from aeve_graph.repomap import repo_map_for
                    from thinking.executor import workspace_root, relevant_code_for
                    loop = asyncio.get_running_loop()
                    repo_map = await loop.run_in_executor(
                        None, lambda: repo_map_for(workspace_root(), 1200))
                    relevant = await relevant_code_for(task, 6)
                except Exception as e:
                    logger.warning(f"repo map / relevant-code skipped: {e}")'''

    content = content.replace(old_block, new_block)

    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)

patch_file(r'd:\Aeve\thinking\orchestrator_patched.py')
patch_file(r'd:\Aeve\thinking\orchestrator.py')
print('Done patching orchestrator for forced tools')
