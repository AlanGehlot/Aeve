"""
CONCURRENT STRESS TEST — 3 "agents" simultaneously editing the same file 
using Aeve's actual aeve_anchor tools (markers, edit_applier, context_bundler, fingerprint).

This test proves or disproves race conditions, data corruption, and architectural loopholes.
"""
import sys, os, time, threading, traceback, hashlib, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aeve_anchor.markers import list_markers, insert_markers, list_all_addressable_units
from aeve_anchor.edit_applier import apply_edit
from aeve_anchor.context_bundler import ContextBundler
from aeve_anchor.fingerprint import compute_fingerprint
from aeve_anchor.skeleton import generate_skeleton
from aeve_anchor.symbol_table import SymbolTable
from aeve_anchor.fuzzy_fallback import resolve_fuzzy

TARGET_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stress_target.py")
LOG_LOCK = threading.Lock()
RESULTS = {"agent_1": [], "agent_2": [], "agent_3": []}

def log(agent_name, msg):
    with LOG_LOCK:
        ts = time.strftime("%H:%M:%S")
        entry = f"[{ts}] [{agent_name}] {msg}"
        print(entry)
        RESULTS[agent_name].append(entry)

def read_file():
    with open(TARGET_FILE, 'r', encoding='utf-8') as f:
        return f.read()

def file_hash():
    return hashlib.md5(read_file().encode()).hexdigest()[:8]

# ============================================================
# AGENT 1: Reads markers, renames Vector2D methods by editing via marker IDs
# ============================================================
def agent_1_rename_methods():
    agent = "agent_1"
    log(agent, "=== STARTING: Rename Vector2D methods ===")
    
    try:
        # Step 1: Read file and list markers
        source = read_file()
        log(agent, f"File hash before: {file_hash()}")
        markers = list_markers(source, "python")
        log(agent, f"Found {len(markers)} markers total")
        
        # Step 2: Get context via skeleton
        skeleton = generate_skeleton(source, "python")
        log(agent, f"Skeleton built: {len(skeleton)} chars (vs {len(source)} raw)")
        
        # Step 3: Find Vector2D.magnitude and Vector2D.normalize
        target_edits = {}
        for mid, info in markers.items():
            if info.qualified_name == "Vector2D.magnitude":
                target_edits["magnitude"] = (mid, info)
                log(agent, f"Found Vector2D.magnitude -> marker {mid} at L{info.unit_start_line}")
            elif info.qualified_name == "Vector2D.normalize":
                target_edits["normalize"] = (mid, info)
                log(agent, f"Found Vector2D.normalize -> marker {mid} at L{info.unit_start_line}")
            elif info.qualified_name == "Vector2D.dot":
                target_edits["dot"] = (mid, info)
                log(agent, f"Found Vector2D.dot -> marker {mid} at L{info.unit_start_line}")
        
        # Step 4: Edit — rename magnitude to compute_magnitude
        if "magnitude" in target_edits:
            mid, info = target_edits["magnitude"]
            new_code = info.content_snapshot.replace("def magnitude(", "def compute_magnitude_agent1(")
            new_code += "\n    # AGENT 1 WAS HERE - RENAMED THIS METHOD\n"
            log(agent, f"Attempting edit on marker {mid}...")
            time.sleep(0.01)  # Tiny delay to increase collision chance
            result = apply_edit(TARGET_FILE, "python", mid, new_code, info.content_snapshot, lambda x: True)
            log(agent, f"Edit result for magnitude: status={result.status}, reason={result.reason}")
        
        # Step 5: Edit — rename normalize to compute_normalize 
        if "normalize" in target_edits:
            mid, info = target_edits["normalize"]
            new_code = info.content_snapshot.replace("def normalize(", "def compute_normalize_agent1(")
            new_code += "\n    # AGENT 1 RENAMED NORMALIZE TOO\n"
            log(agent, f"Attempting edit on marker {mid}...")
            result = apply_edit(TARGET_FILE, "python", mid, new_code, info.content_snapshot, lambda x: True)
            log(agent, f"Edit result for normalize: status={result.status}, reason={result.reason}")
            
        # Step 6: Edit — rename dot to inner_product
        if "dot" in target_edits:
            mid, info = target_edits["dot"]
            new_code = info.content_snapshot.replace("def dot(", "def inner_product_agent1(")
            log(agent, f"Attempting edit on marker {mid}...")
            result = apply_edit(TARGET_FILE, "python", mid, new_code, info.content_snapshot, lambda x: True)
            log(agent, f"Edit result for dot: status={result.status}, reason={result.reason}")
        
        log(agent, f"File hash after: {file_hash()}")
        
    except Exception as e:
        log(agent, f"CRASH: {e}\n{traceback.format_exc()}")
    
    log(agent, "=== FINISHED ===")

# ============================================================
# AGENT 2: Reads markers, adds garbage methods to PhysicsBody and Matrix4x4
# ============================================================
def agent_2_add_junk():
    agent = "agent_2"
    log(agent, "=== STARTING: Add junk to PhysicsBody and Matrix4x4 ===")
    
    try:
        source = read_file()
        log(agent, f"File hash before: {file_hash()}")
        markers = list_markers(source, "python")
        log(agent, f"Found {len(markers)} markers total")
        
        # Get context bundle
        try:
            bundler = ContextBundler(TARGET_FILE, "python")
            ctx = bundler.build_context(focus_marker=None)
            log(agent, f"Context bundle size: {len(str(ctx))} chars")
        except Exception as e:
            log(agent, f"Context bundle failed (expected?): {e}")
        
        # Find PhysicsBody.apply_force
        target_edits = {}
        for mid, info in markers.items():
            if info.qualified_name == "PhysicsBody.apply_force":
                target_edits["apply_force"] = (mid, info)
                log(agent, f"Found PhysicsBody.apply_force -> marker {mid}")
            elif info.qualified_name == "Matrix4x4.multiply":
                target_edits["multiply"] = (mid, info)
                log(agent, f"Found Matrix4x4.multiply -> marker {mid}")
            elif info.qualified_name == "PhysicsBody.update":
                target_edits["update"] = (mid, info)
                log(agent, f"Found PhysicsBody.update -> marker {mid}")
        
        # Edit apply_force — add a huge docstring and junk code
        if "apply_force" in target_edits:
            mid, info = target_edits["apply_force"]
            junk = '''    def apply_force(self, force: Vector3D) -> None:
        """
        AGENT 2 MODIFIED THIS METHOD!!!
        Added a completely unnecessary 50-line docstring.
        This is stress testing whether concurrent edits corrupt the file.
        Lorem ipsum dolor sit amet, consectetur adipiscing elit.
        """ * 5
        # AGENT 2: Adding unnecessary validation
        if force is None:
            raise ValueError("AGENT 2 SAYS: force cannot be None!")
        if not isinstance(force, Vector3D):
            raise TypeError("AGENT 2 SAYS: force must be Vector3D!")
        if self.is_static:
            return
        self.acceleration = Vector3D(
            self.acceleration.x + force.x / self.mass,
            self.acceleration.y + force.y / self.mass,
            self.acceleration.z + force.z / self.mass
        )
        # AGENT 2 WAS HERE'''
            log(agent, f"Attempting edit on apply_force marker {mid}...")
            result = apply_edit(TARGET_FILE, "python", mid, junk, info.content_snapshot, lambda x: True)
            log(agent, f"Edit result for apply_force: status={result.status}, reason={result.reason}")
        
        # Edit multiply — replace entirely with broken code
        if "multiply" in target_edits:
            mid, info = target_edits["multiply"]
            broken = '''    def multiply(self, other: 'Matrix4x4') -> 'Matrix4x4':
        # AGENT 2: I replaced the matrix multiply with garbage
        result = Matrix4x4()
        result.data[0][0] = 42  # EVERYTHING IS 42 NOW
        result.data[1][1] = 42
        result.data[2][2] = 42
        result.data[3][3] = 42
        # AGENT 2 DESTROYED MATRIX MATH
        return result'''
            log(agent, f"Attempting edit on multiply marker {mid}...")
            time.sleep(0.005)  # Tiny stagger
            result = apply_edit(TARGET_FILE, "python", mid, broken, info.content_snapshot, lambda x: True)
            log(agent, f"Edit result for multiply: status={result.status}, reason={result.reason}")
            
        # Edit update — add infinite loop
        if "update" in target_edits:
            mid, info = target_edits["update"]
            evil = '''    def update(self, dt: float) -> None:
        # AGENT 2: EVIL INFINITE LOOP (just kidding, it's gated)
        import random
        if random.random() < 0.0001:
            while True: pass  # AGENT 2's Easter egg
        if self.is_static:
            return
        self.velocity = Vector3D(
            self.velocity.x + self.acceleration.x * dt,
            self.velocity.y + self.acceleration.y * dt,
            self.velocity.z + self.acceleration.z * dt
        )
        self.position = Vector3D(
            self.position.x + self.velocity.x * dt,
            self.position.y + self.velocity.y * dt,
            self.position.z + self.velocity.z * dt
        )
        self.acceleration = Vector3D(0, 0, 0)'''
            log(agent, f"Attempting edit on update marker {mid}...")
            result = apply_edit(TARGET_FILE, "python", mid, evil, info.content_snapshot, lambda x: True)
            log(agent, f"Edit result for update: status={result.status}, reason={result.reason}")
        
        log(agent, f"File hash after: {file_hash()}")
        
    except Exception as e:
        log(agent, f"CRASH: {e}\n{traceback.format_exc()}")
    
    log(agent, "=== FINISHED ===")

# ============================================================
# AGENT 3: Reads context, edits EventBus and Scene, tries to use stale markers
# ============================================================
def agent_3_stale_markers():
    agent = "agent_3"
    log(agent, "=== STARTING: Stale marker attack on EventBus and Scene ===")
    
    try:
        source = read_file()
        log(agent, f"File hash before: {file_hash()}")
        markers = list_markers(source, "python")
        log(agent, f"Found {len(markers)} markers total")
        
        # Build symbol table
        table = SymbolTable(source, "python")
        log(agent, f"Symbol table built with {len(table.all_markers())} entries")
        
        # Find targets
        target_edits = {}
        for mid, info in markers.items():
            if info.qualified_name == "EventBus.emit":
                target_edits["emit"] = (mid, info)
                log(agent, f"Found EventBus.emit -> marker {mid}")
            elif info.qualified_name == "Scene.add_entity":
                target_edits["add_entity"] = (mid, info)
                log(agent, f"Found Scene.add_entity -> marker {mid}")
            elif info.qualified_name == "Entity.__repr__":
                target_edits["repr"] = (mid, info)
                log(agent, f"Found Entity.__repr__ -> marker {mid}")
        
        # STALE MARKER ATTACK: Sleep to let other agents edit first,
        # then try to edit with our stale marker IDs and content snapshots
        log(agent, "Sleeping 0.1s to let other agents go first (stale marker test)...")
        time.sleep(0.1)
        log(agent, f"File hash after sleep (should differ if others edited): {file_hash()}")
        
        # Try to edit EventBus.emit with STALE content
        if "emit" in target_edits:
            mid, info = target_edits["emit"]
            new_code = '''    def emit(self, event_type: str, data: Any = None) -> None:
        # AGENT 3: Added logging to every event
        print(f"[AGENT3-EVENT] Emitting {event_type} with data={data}")
        if event_type in self.listeners:
            for callback in self.listeners[event_type]:
                try:
                    callback(data)
                except Exception as e:
                    print(f"[AGENT3-EVENT] Listener error: {e}")'''
            log(agent, f"Attempting STALE edit on emit marker {mid}...")
            result = apply_edit(TARGET_FILE, "python", mid, new_code, info.content_snapshot, lambda x: True)
            log(agent, f"STALE edit result for emit: status={result.status}, reason={result.reason}")
        
        # Try to edit Scene.add_entity with STALE content
        if "add_entity" in target_edits:
            mid, info = target_edits["add_entity"]
            new_code = '''    def add_entity(self, entity: Entity) -> None:
        # AGENT 3: Added duplicate detection
        if entity.id in self.entities:
            raise ValueError(f"AGENT 3 SAYS: Entity {entity.id} already exists!")
        self.entities[entity.id] = entity
        print(f"[AGENT3] Added entity {entity.name}")'''
            log(agent, f"Attempting STALE edit on add_entity marker {mid}...")
            result = apply_edit(TARGET_FILE, "python", mid, new_code, info.content_snapshot, lambda x: True)
            log(agent, f"STALE edit result for add_entity: status={result.status}, reason={result.reason}")
        
        # Try editing Entity.__repr__ — this is most likely to be affected by other agents' edits 
        # since Entity is defined near Vector2D/PhysicsBody
        if "repr" in target_edits:
            mid, info = target_edits["repr"]
            new_code = '''    def __repr__(self) -> str:
        # AGENT 3 MODIFIED THIS
        return f"Entity(id={self.id}, name='{self.name}', active={self.is_active}, tags={self.tags}, components={list(self.components.keys())})"'''
            log(agent, f"Attempting STALE edit on __repr__ marker {mid}...")
            result = apply_edit(TARGET_FILE, "python", mid, new_code, info.content_snapshot, lambda x: True)
            log(agent, f"STALE edit result for __repr__: status={result.status}, reason={result.reason}")
        
        # NOW: Re-read the file and see if markers still make sense
        log(agent, "Re-reading file to check marker consistency...")
        new_source = read_file()
        new_markers = list_markers(new_source, "python")
        log(agent, f"Markers after all edits: {len(new_markers)}")
        
        # Check for stale markers that no longer exist
        stale_count = 0
        for old_mid in markers:
            if old_mid not in new_markers:
                stale_count += 1
        log(agent, f"Stale markers (existed before but not after): {stale_count}")
        
        # Check for new markers that appeared
        new_count = 0
        for new_mid in new_markers:
            if new_mid not in markers:
                new_count += 1
        log(agent, f"New markers (didn't exist before): {new_count}")
        
        log(agent, f"File hash after: {file_hash()}")
        
    except Exception as e:
        log(agent, f"CRASH: {e}\n{traceback.format_exc()}")
    
    log(agent, "=== FINISHED ===")


# ============================================================
# RUN ALL 3 AGENTS CONCURRENTLY
# ============================================================
if __name__ == "__main__":
    print("=" * 70)
    print("AEVE CONCURRENT STRESS TEST — 3 AGENTS, 1 FILE, NO MERCY")
    print("=" * 70)
    print(f"Target: {TARGET_FILE}")
    print(f"Initial hash: {file_hash()}")
    print(f"Initial line count: {len(read_file().splitlines())}")
    print()
    
    initial_source = read_file()
    initial_markers = list_markers(initial_source, "python")
    print(f"Initial markers: {len(initial_markers)}")
    print()
    
    # Launch all 3 concurrently
    t1 = threading.Thread(target=agent_1_rename_methods, name="Agent1")
    t2 = threading.Thread(target=agent_2_add_junk, name="Agent2")
    t3 = threading.Thread(target=agent_3_stale_markers, name="Agent3")
    
    start = time.time()
    t1.start()
    t2.start()
    t3.start()
    
    t1.join()
    t2.join()
    t3.join()
    elapsed = time.time() - start
    
    print()
    print("=" * 70)
    print(f"ALL AGENTS FINISHED in {elapsed:.2f}s")
    print("=" * 70)
    
    # POST-MORTEM
    print("\n--- POST-MORTEM ANALYSIS ---\n")
    
    final_source = read_file()
    final_lines = final_source.splitlines()
    print(f"Final line count: {len(final_lines)} (was {len(initial_source.splitlines())})")
    print(f"Final hash: {file_hash()}")
    
    # Check if Python can still parse it
    try:
        compile(final_source, TARGET_FILE, 'exec')
        print("SYNTAX CHECK: [PASS] File is still valid Python")
    except SyntaxError as e:
        print(f"SYNTAX CHECK: [FAIL] FILE IS CORRUPTED — {e}")
    
    # Check markers
    try:
        final_markers = list_markers(final_source, "python")
        print(f"Final markers: {len(final_markers)} (was {len(initial_markers)})")
        
        # Check which agents' edits survived
        agent1_survived = "compute_magnitude_agent1" in final_source
        agent2_survived = "AGENT 2 WAS HERE" in final_source or "AGENT 2 DESTROYED" in final_source
        agent3_survived = "AGENT3-EVENT" in final_source or "AGENT 3 SAYS" in final_source
        
        print(f"\nAgent 1 edits survived: {'[PASS]' if agent1_survived else '[FAIL]'}")
        print(f"Agent 2 edits survived: {'[PASS]' if agent2_survived else '[FAIL]'}")
        print(f"Agent 3 edits survived: {'[PASS]' if agent3_survived else '[FAIL]'}")
        
        # Count how many agent signatures are in the file
        a1_count = final_source.count("agent1")
        a2_count = final_source.count("AGENT 2")
        a3_count = final_source.count("AGENT3") + final_source.count("AGENT 3")
        print(f"\nAgent 1 fingerprints in file: {a1_count}")
        print(f"Agent 2 fingerprints in file: {a2_count}")
        print(f"Agent 3 fingerprints in file: {a3_count}")
        
    except Exception as e:
        print(f"MARKER CHECK: ❌ Tree-sitter can't parse the result — {e}")
    
    # Check for data corruption patterns
    print("\n--- CORRUPTION CHECKS ---")
    
    # Check for duplicate function definitions
    func_defs = [l.strip() for l in final_lines if l.strip().startswith("def ")]
    from collections import Counter
    dupes = {name: count for name, count in Counter(func_defs).items() if count > 1}
    if dupes:
        print(f"[FAIL] DUPLICATE FUNCTION DEFINITIONS FOUND:")
        for name, count in dupes.items():
            print(f"   '{name}' appears {count} times")
    else:
        print("[PASS] No duplicate function definitions")
    
    # Check for overlapping edits (agent markers interleaved)
    lines_with_agent = [(i, l) for i, l in enumerate(final_lines) if "AGENT" in l]
    if lines_with_agent:
        prev_agent = None
        interleaves = 0
        for lineno, line in lines_with_agent:
            if "AGENT 1" in line or "agent1" in line:
                curr = "1"
            elif "AGENT 2" in line:
                curr = "2"
            elif "AGENT 3" in line or "AGENT3" in line:
                curr = "3"
            else:
                curr = "?"
            if prev_agent and curr != prev_agent:
                interleaves += 1
            prev_agent = curr
        print(f"Agent marker interleaves (edit mixing): {interleaves}")
    
    # Write full log
    log_path = os.path.join(os.path.dirname(TARGET_FILE), "stress_test_log.md")
    with open(log_path, 'w', encoding='utf-8') as f:
        f.write("# Concurrent Stress Test Results\n\n")
        for agent_name in ["agent_1", "agent_2", "agent_3"]:
            f.write(f"## {agent_name}\n```\n")
            f.write("\n".join(RESULTS[agent_name]))
            f.write("\n```\n\n")
    print(f"\nFull log written to: {log_path}")
