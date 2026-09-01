import sys
sys.path.append("d:\\Aeve")
from thinking.triage import route_turn
task = "no dag system is not working previously it used to ask confirmation of planning now it just invoke the agent. just for rn force it to use dag system"
print("route_turn:", route_turn(task))
