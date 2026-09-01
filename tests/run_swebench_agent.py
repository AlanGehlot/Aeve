import sys
import json
import subprocess
import google.generativeai as genai

def read_file(filepath: str, lang: str, marker: str):
    """Reads a file using Aeve's context bundler. For languages like python use lang='python'."""
    cmd = ["python", "/opt/aeve/aeve_read_cli.py", "--file", filepath, "--lang", lang, "--marker", marker]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        return res.stdout
    except Exception as e:
        return str(e)

def edit_file(filepath: str, lang: str, marker: str, new_code: str):
    """
    Apply a search and replace to a file. 
    The new_code MUST contain exact batch and block formats. 
    Example new_code:
    TARGET BATCHES: 1, 2
    <<<< SEARCH
    def foo():
        pass
    ==== REPLACE
    def foo():
        return True
    >>>>
    """
    with open("/tmp/new_code.txt", "w", encoding="utf-8") as f:
        f.write(new_code)
    with open("/tmp/last_known.txt", "w", encoding="utf-8") as f:
        f.write("")
        
    cmd = ["python", "/opt/aeve/aeve_edit_cli.py", "--file", filepath, "--lang", lang, "--marker", marker, "--new-code-file", "/tmp/new_code.txt", "--last-known-file", "/tmp/last_known.txt"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return res.stdout
    except Exception as e:
        return str(e)

def run_bash(command: str):
    """Runs a shell command to list directories, find files, or run tests."""
    try:
        res = subprocess.run(command, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return res.stdout + "\n" + res.stderr
    except Exception as e:
        return str(e)

def main():
    if len(sys.argv) < 2:
        print("Usage: python run_swebench_agent.py <prompt_file>")
        sys.exit(1)
        
    with open(sys.argv[1], 'r', encoding='utf-8') as f:
        prompt = f.read()
        
    with open('/opt/aeve/settings.json', 'r') as f:
        settings = json.load(f)
        api_key = settings.get('api_keys', {}).get('GEMINI_API_KEY')
        genai.configure(api_key=api_key)
        
    system_instruction = (
        "You are an AI software engineer solving a GitHub issue. "
        "You are inside a Linux testbed directory with the codebase. "
        "Use run_bash to explore the codebase. "
        "Use read_file to read code (requires language string and marker string). "
        "Use edit_file to apply fixes. You MUST format edit_file new_code exactly with TARGET BATCHES: X and <<<< SEARCH ... ==== REPLACE ... >>>> blocks. "
        "Once you are confident the issue is fixed, call run_bash with 'echo FINISHED' to signal completion."
    )
    
    model = genai.GenerativeModel("gemini-3.1-pro-preview", tools=[read_file, edit_file, run_bash], system_instruction=system_instruction)
    chat = model.start_chat(enable_automatic_function_calling=True)
    
    print("Starting agent loop...")
    response = chat.send_message(prompt)
    
    for _ in range(5):
        text = response.text if hasattr(response, 'text') else ""
        if "FINISHED" in text:
            print("Finished detected.")
            break
        response = chat.send_message("Please continue your analysis and fixing process. If done, output FINISHED.")

if __name__ == "__main__":
    main()
