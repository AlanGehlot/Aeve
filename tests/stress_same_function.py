import sys, os, time, threading
from aeve_anchor.markers import list_markers
from aeve_anchor.edit_applier import apply_edit

TARGET_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stress_target.py")
LOG_LOCK = threading.Lock()

def read_file():
    with open(TARGET_FILE, 'r', encoding='utf-8') as f:
        return f.read()

def agent_worker(agent_id, marker_id, info):
    new_code = info.content_snapshot.replace("def magnitude(", f"def magnitude_by_agent_{agent_id}(")
    res = apply_edit(TARGET_FILE, "python", marker_id, new_code, info.content_snapshot, lambda x: True)
    with LOG_LOCK:
        print(f"Agent {agent_id}: {res.status} - {res.reason}")

def run_test():
    source = read_file()
    markers = list_markers(source, "python")
    target_mid = None
    target_info = None
    for mid, info in markers.items():
        if info.qualified_name == "Vector2D.magnitude":
            target_mid = mid
            target_info = info
            break
            
    if not target_mid:
        print("Could not find Vector2D.magnitude")
        return

    threads = []
    for i in range(3):
        t = threading.Thread(target=agent_worker, args=(i, target_mid, target_info))
        threads.append(t)
        
    for t in threads: t.start()
    for t in threads: t.join()

if __name__ == "__main__":
    for run in range(10):
        print(f"--- RUN {run} ---")
        os.system(f"python -c \"import shutil; shutil.copy('stress_target_BACKUP.py', 'stress_target.py')\"")
        run_test()
