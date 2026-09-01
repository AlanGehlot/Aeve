import sys
sys.path.append("d:\\Aeve")
from thinking.scope_guard import is_fix_existing
task = "no dag system is not working previously it used to ask confirmation of planning now it just invoke the agent. just for rn force it to use dag system"
print("is_fix_existing:", is_fix_existing(task, "C:/dummy"))
from thinking.planner import wants_plan
print("wants_plan:", wants_plan(task))
from thinking.triage import route
import asyncio
async def test():
    r = await route(task, [], "deepinfra/zai-org/GLM-5.2")
    print("route:", r)
asyncio.run(test())
