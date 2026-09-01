import sys, shutil
shutil.copy(r'd:\Aeve\thinking\orchestrator.py.orig', r'd:\Aeve\thinking\orchestrator.py')
shutil.copy(r'd:\Aeve\thinking\orchestrator.py.orig', r'd:\Aeve\thinking\orchestrator_patched.py')

def patch_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        content = f.read()

    # 1. Update process_task signature
    content = content.replace('skip_tradeoff: bool = False,', 'skip_tradeoff: bool = False,\n                             is_question: bool = False,')
    
    # 2. Update PromptEngine.build_thinking_prompt call
    old_prompt_call = '''        system_content = PromptEngine.build_thinking_prompt(self.project_rules,
                                                            allow_sub_agents=self.allow_sub_agents)'''
    new_prompt_call = '''        system_content = PromptEngine.build_thinking_prompt(self.project_rules,
                                                            allow_sub_agents=self.allow_sub_agents, is_question=is_question)'''
    content = content.replace(old_prompt_call, new_prompt_call)

    # 3. Patch relevant_code block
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

patch_file(r'd:\Aeve\thinking\orchestrator.py')
patch_file(r'd:\Aeve\thinking\orchestrator_patched.py')
print('Done clean patch')
