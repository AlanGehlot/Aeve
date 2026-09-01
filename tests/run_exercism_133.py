import os
import sys
import glob
import json
import subprocess
import time
import google.generativeai as genai

AEVE_ROOT = r"D:\Aeve"
EXERCISM_DIR = os.path.join(AEVE_ROOT, "tmp.benchmarks", "exercism", "python", "exercises", "practice")

def find_symbol(query: str, directory: str):
    """Finds a function or class symbol in the given directory using Aeve Graph."""
    db_path = os.path.join(directory, "aeve.db")
    # Build index
    subprocess.run([sys.executable, os.path.join(AEVE_ROOT, "aeve_graph", "index.py"), directory, db_path], capture_output=True)
    
    # Query sqlite
    import sqlite3
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("SELECT qname, path, start_line, end_line, signature FROM nodes WHERE name LIKE ? LIMIT 10", (f"%{query}%",))
        rows = cur.fetchall()
        conn.close()
        
        if not rows:
            return f"No matches found for {query}"
            
        out = [f"=== SYMBOL MATCHES: {query} ==="]
        for qn, path, s, e, sig in rows:
            out.append(f"{qn} in {path}:{s}-{e}")
            out.append(f"    {sig}")
        return "\n".join(out)
    except Exception as e:
        return f"Error finding symbol: {e}"

def aeve_read(filepath: str, lang: str, marker: str):
    """Reads a file using Aeve's context bundler."""
    cmd = [sys.executable, os.path.join(AEVE_ROOT, "aeve_read_cli.py"), "--file", filepath, "--lang", lang, "--marker", marker]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        return res.stdout
    except Exception as e:
        return str(e)

def aeve_edit(filepath: str, lang: str, marker: str, new_code: str):
    """
    Apply a search and replace to a file. 
    The new_code MUST contain exact batch and block formats.
    """
    new_code_path = os.path.join(AEVE_ROOT, "tmp_new_code.txt")
    last_known_path = os.path.join(AEVE_ROOT, "tmp_last_known.txt")
    
    with open(new_code_path, "w", encoding="utf-8") as f:
        f.write(new_code)
    with open(last_known_path, "w", encoding="utf-8") as f:
        f.write("")
        
    cmd = [sys.executable, os.path.join(AEVE_ROOT, "aeve_edit_cli.py"), "--file", filepath, "--lang", lang, "--marker", marker, "--new-code-file", new_code_path, "--last-known-file", last_known_path]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return res.stdout
    except Exception as e:
        return str(e)

def run_bash(command: str):
    """Runs a shell command in the current working directory."""
    try:
        res = subprocess.run(command, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return res.stdout + "\n" + res.stderr
    except Exception as e:
        return str(e)

def run_task(exercise_dir: str, model):
    """Runs a single exercism task."""
    exercise_name = os.path.basename(exercise_dir)
    docs_path = os.path.join(exercise_dir, ".docs", "instructions.md")
    if not os.path.exists(docs_path):
        return "Skipped: No instructions"
        
    with open(docs_path, "r", encoding="utf-8") as f:
        instructions = f.read()

    prompt = f"Exercise: {exercise_name}\n\n{instructions}\n\nYou are in directory: {exercise_dir}. The main code file is typically {exercise_name.replace('-', '_')}.py. Please use your tools to find and edit the code to pass the tests. The tests are in {exercise_name.replace('-', '_')}_test.py. When done, output FINISHED."
    
    chat = model.start_chat(enable_automatic_function_calling=True)
    
    # Change CWD for run_bash
    os.chdir(exercise_dir)
    
    print(f"Starting agent on {exercise_name}...")
    try:
        response = chat.send_message(prompt)
        
        for _ in range(8):
            text = response.text if hasattr(response, 'text') else ""
            if "FINISHED" in text:
                break
            response = chat.send_message("Please continue. Run tests to verify (e.g., pytest). If done, output FINISHED.")
    except Exception as e:
        return f"Error: {e}"

    # Run tests to verify
    print(f"Verifying {exercise_name}...")
    test_res = subprocess.run(["pytest", f"{exercise_name.replace('-', '_')}_test.py"], capture_output=True, text=True)
    if test_res.returncode == 0:
        return "PASS"
    else:
        return "FAIL"

def main():
    with open(os.path.join(AEVE_ROOT, 'settings.json'), 'r') as f:
        settings = json.load(f)
        api_key = settings.get('api_keys', {}).get('GEMINI_API_KEY')
        genai.configure(api_key=api_key)
        
    system_instruction = (
        "You are an AI software engineer solving a Python exercise. "
        "Use run_bash to explore files and run 'pytest'. "
        "Use find_symbol to locate code constructs if needed. "
        "Use aeve_read to read code (requires language string and marker string). "
        "Use aeve_edit to apply fixes. You MUST format aeve_edit new_code exactly with TARGET BATCHES: X and <<<< SEARCH ... ==== REPLACE ... >>>> blocks. "
        "Once you verify all tests pass, output FINISHED."
    )
    
    model = genai.GenerativeModel("gemini-1.5-flash", tools=[find_symbol, aeve_read, aeve_edit, run_bash], system_instruction=system_instruction)
    
    exercises = sorted([os.path.join(EXERCISM_DIR, d) for d in os.listdir(EXERCISM_DIR) if os.path.isdir(os.path.join(EXERCISM_DIR, d))])
    
    results = {"PASS": 0, "FAIL": 0, "OTHER": 0}
    with open(os.path.join(AEVE_ROOT, "BENCHMARK_133_RESULTS.md"), "w") as f:
        f.write("# Aeve 133 Exercism Benchmark Results\n\n")
    
    for ex in exercises:
        max_retries = 3
        for attempt in range(max_retries):
            res = run_task(ex, model)
            if "429" in res or "Quota" in res:
                print(f"Rate limited on {os.path.basename(ex)}. Sleeping for 60s...")
                time.sleep(60)
            else:
                break
                
        ex_name = os.path.basename(ex)
        print(f"[{ex_name}] Result: {res}")
        
        with open(os.path.join(AEVE_ROOT, "BENCHMARK_133_RESULTS.md"), "a") as f:
            f.write(f"- **{ex_name}**: {res}\n")
            
        if "PASS" in res:
            results["PASS"] += 1
        elif "FAIL" in res:
            results["FAIL"] += 1
        else:
            results["OTHER"] += 1
            
        time.sleep(5) # avoid rate limits
        
    print(f"\nFinal Results: {results}")
    with open(os.path.join(AEVE_ROOT, "BENCHMARK_133_RESULTS.md"), "a") as f:
        f.write(f"\n## Final Score\n- PASS: {results['PASS']}\n- FAIL: {results['FAIL']}\n- OTHER: {results['OTHER']}\n")

if __name__ == "__main__":
    main()
