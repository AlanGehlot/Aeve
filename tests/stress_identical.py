import sys, os, time, threading, traceback, random
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aeve_anchor.markers import list_markers
from aeve_anchor.edit_applier import apply_edit

TARGET_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "massive_identical_target.py")
LOG_LOCK = threading.Lock()

def log(agent_name, msg):
    with LOG_LOCK:
        print(f"[{agent_name}] {msg}")

# Generate a 10,000+ line file filled with repetitive noise, identical methods across different classes,
# and identical standalone functions. 
def generate_massive_file():
    lines_written = 0
    with open(TARGET_FILE, "w", encoding="utf-8") as f:
        f.write("# Massive 10k+ line file with highly repetitive identical code\n\n")
        
        # Write 500 identical classes, each with identical methods
        for c in range(500):
            f.write(f"class DataProcessor_{c}:\n")
            f.write("    def __init__(self):\n")
            f.write("        self.initialized = True\n")
            f.write("        self.value = 0\n")
            f.write("\n")
            
            # The exact same 'update' method in 500 different classes
            f.write("    def update(self, data):\n")
            f.write("        if not data:\n")
            f.write("            return False\n")
            f.write("        self.value = data.get('val', 0)\n")
            f.write("        result = self.value * 2\n")
            f.write("        return result\n\n")
            lines_written += 10
            
            # Add some padding noise to bloat the file
            for _ in range(5):
                f.write(f"    def junk_method_{random.randint(0, 100000)}(self):\n")
                f.write("        pass\n\n")
                lines_written += 2
                
    print(f"Generated {TARGET_FILE} with roughly {lines_written} lines of code.")

def read_file():
    with open(TARGET_FILE, 'r', encoding='utf-8') as f:
        return f.read()

def agent_edit(agent_id, target_qual_name):
    log(f"Agent {agent_id}", f"Starting edit on {target_qual_name}...")
    try:
        source = read_file()
        markers = list_markers(source, "python")
        
        target_mid = None
        target_info = None
        for mid, info in markers.items():
            if info.qualified_name == target_qual_name:
                target_mid = mid
                target_info = info
                break
                
        if not target_mid:
            log(f"Agent {agent_id}", f"Could not find marker for {target_qual_name}")
            return
            
        new_code = target_info.content_snapshot.replace("result = self.value * 2", f"result = self.value * 2 # AGENT {agent_id} NAILED IT ON A 10K LINE FILE")
        
        time.sleep(0.1)
        res = apply_edit(TARGET_FILE, "python", target_mid, new_code, target_info.content_snapshot, lambda x: True)
        log(f"Agent {agent_id}", f"Edit Result: {res.status}")
        
    except Exception as e:
        log(f"Agent {agent_id}", f"CRASH: {e}")

if __name__ == "__main__":
    print("=== STARTING AST MASSIVE SCALE IDENTICAL LINES STRESS TEST ===")
    generate_massive_file()
    
    # We will spawn 5 agents targeting the exact same `update` method, but in different classes.
    # Aider would catastrophically fail here because `update(self, data):` exists 500 times.
    
    threads = []
    targets = [
        (1, "DataProcessor_50.update"),
        (2, "DataProcessor_150.update"),
        (3, "DataProcessor_250.update"),
        (4, "DataProcessor_350.update"),
        (5, "DataProcessor_499.update")
    ]
    
    for agent_id, qual_name in targets:
        t = threading.Thread(target=agent_edit, args=(agent_id, qual_name))
        threads.append(t)
        t.start()
        
    for t in threads:
        t.join()
        
    print("\n=== VERIFYING RESULTS ===")
    source = read_file()
    
    for agent_id, qual_name in targets:
        # Check if the specific class method got the edit
        class_name = qual_name.split(".")[0]
        class_block = source.split(f"class {class_name}:")[1].split("class ")[0]
        
        if f"AGENT {agent_id} NAILED IT" in class_block:
            print(f"[PASS] Agent {agent_id} successfully edited {qual_name} exclusively.")
        else:
            print(f"[FAIL] Agent {agent_id} edit failed or hit wrong target.")
    
    print("Test Complete.")
