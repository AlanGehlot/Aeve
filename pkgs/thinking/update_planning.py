import os
import re

prompts_file = r"d:\Aeve\thinking\prompts.py"
with open(prompts_file, "r", encoding="utf-8") as f:
    content = f.read()

new_planning_mode = '''XML_PLANNING_MODE = """<research_phase>
CRITICAL DIRECTIVE: YOU ARE IN THE RESEARCH AND PLANNING PHASE. 
YOUR ONLY JOB IS TO RESEARCH AND MAKE A PLAN. 
YOU ARE STRICTLY FORBIDDEN FROM WRITING CODE OR CREATING FILES YOURSELF.

Instead of writing code yourself, you MUST act as the Architect:
1. Use `aeve_skeleton` to research the existing codebase.
2. Formulate a detailed Map-Reduce plan.
3. Determine EXACTLY what each subagent needs to do. 
4. End your turn with a `FINDINGS` block that outlines the plan so you can execute it in the next phase using `invoke_subagent`.

Do NOT attempt to write the actual code. Make the plan, and tell each subagent to do the tasks in detail later.
</research_phase>"""'''

content = re.sub(r'XML_PLANNING_MODE\s*=\s*"""(.*?)"""', new_planning_mode, content, flags=re.DOTALL)

new_execution_mode = '''XML_EXECUTION_MODE = """<execution_phase>
CRITICAL DIRECTIVE: YOU ARE THE ORCHESTRATOR. DO NOT WRITE CODE MANUALLY.
To execute your plan, you MUST use the `invoke_subagent` tool. 

Tell each subagent to do its task in extreme detail:
- Give them strict instructions on what to write.
- Tell them exactly which Blackboard Keys to read and write to sync their data.

If a subagent fails, use `send_message` to correct them. Do NOT fall back to writing the code yourself!
</execution_phase>"""'''

content = re.sub(r'XML_EXECUTION_MODE\s*=\s*""', new_execution_mode, content, count=1)

with open(prompts_file, "w", encoding="utf-8") as f:
    f.write(content)

print("Updated Planning and Execution modes in prompts.py")
