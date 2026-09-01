import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import asyncio
import json
import subprocess
from typing import List, Dict, Any
from memory.logger import get_logger
from core import AeveAgent
from config import ModelConfig
from ui_types import AeveUIBridge

# Set API Key for Litellm
if not os.environ.get("GEMINI_API_KEY"):
    os.environ["GEMINI_API_KEY"] = "dummy_key_for_testing"

logger = get_logger(__name__)

class MockUIBridge(AeveUIBridge):
    async def ask_user_callback(self, matrix) -> str:
        # In eval mode, if it hits a tradeoff it can't resolve, we auto-fail the task instead of hanging
        raise Exception("HITL required but agent is in headless eval mode")
        
    async def ask_user_string_callback(self, question: str) -> str:
        # Auto-approve terminal commands in eval mode
        return "yes"

# Mock dataset simulating SWE-bench style problems
MOCK_DATASET = [
    {
        "id": "task_01",
        "instruction": "Fix the function `add_numbers` in `math_utils.py` to return the sum of two numbers. Currently it subtracts them.",
        "setup_script": "echo 'def add_numbers(a, b): return a - b' > math_utils.py",
        "validation_script": "python -c \"from math_utils import add_numbers; assert add_numbers(2, 3) == 5\""
    },
    {
        "id": "task_02",
        "instruction": "Create a file named hello.py that prints 'Hello, World!'",
        "setup_script": "if exist hello.py del /F /Q hello.py",
        "validation_script": "python hello.py",
        "expected_output": "Hello, World!"
    }
]

class EvalHarness:
    def __init__(self, dataset: List[Dict[str, Any]] = MOCK_DATASET):
        self.dataset = dataset
        self.results = []
        # Use the specific fast model requested by the user
        self.config = ModelConfig(thinking_model="gemini/gemini-3.5-flash")

    async def run_evals(self, max_tasks: int = 10):
        """Runs the evaluation suite on the first `max_tasks` tasks."""
        logger.info(f"Starting Eval Suite. Running {min(len(self.dataset), max_tasks)} tasks.")
        
        passed = 0
        total = 0
        
        # Per-phase metrics
        total_patch_attempts = 0
        total_patch_success_no_retry = 0
        total_errors = 0
        total_errors_corrected = 0
        
        for idx, task in enumerate(self.dataset[:max_tasks]):
            total += 1
            logger.info(f"--- Running Eval Task {idx + 1}/{min(len(self.dataset), max_tasks)}: {task['id']} ---")
            
            # Setup environment
            logger.info("Running setup script...")
            subprocess.run(task["setup_script"], shell=True, check=True)
            
            # Boot Agent
            logger.info("Booting AeveAgent...")
            # Use a fresh memory store for each eval run to isolate context
            agent = AeveAgent(db_path=f"eval_memory_{task['id']}.db", config=self.config, ui_bridge=MockUIBridge())
            
            agent_result = None
            try:
                # Give the agent the instruction
                agent_result = await agent.process_user_request(task["instruction"])
            except Exception as e:
                logger.error(f"Agent crashed during task {task['id']}: {e}")
            
            # Calculate metrics if available
            if agent_result and hasattr(agent_result, "messages") and agent_result.messages:
                last_was_error = False
                for msg in agent_result.messages:
                    if msg.get("role") == "tool":
                        content = msg.get("content", "")
                        name = msg.get("name", "")
                        
                        is_err = "Execution failed with the following traceback" in content
                        if is_err:
                            total_errors += 1
                            if name == "patch":
                                total_patch_attempts += 1
                            last_was_error = True
                        else:
                            if name == "patch":
                                total_patch_attempts += 1
                                if not last_was_error:
                                    total_patch_success_no_retry += 1
                            
                            if last_was_error:
                                total_errors_corrected += 1
                            last_was_error = False
                            
            # Validate
            logger.info("Running validation script...")
            try:
                result = subprocess.run(task["validation_script"], shell=True, capture_output=True, text=True, encoding='utf-8')
                if result.returncode == 0:
                    logger.info(f"[PASSED] Task {task['id']} (Retries: {retries})")
                else:
                    logger.error(f"[FAILED] Task {task['id']}. \nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}")
                    
            except subprocess.CalledProcessError as e:
                logger.error(f"[FAILED] Task {task['id']}. Validation failed with code {e.returncode}.\nSTDOUT: {e.stdout}\nSTDERR: {e.stderr}")
                self.results.append({"id": task["id"], "status": "fail"})
                
            # Cleanup memory file
            try:
                os.remove(f"eval_memory_{task['id']}.db")
            except:
                pass
                
        pass_rate = (passed / total) * 100 if total > 0 else 0
        patch_no_retry_rate = (total_patch_success_no_retry / total_patch_attempts) * 100 if total_patch_attempts > 0 else 0
        error_correction_rate = (total_errors_corrected / total_errors) * 100 if total_errors > 0 else 0
        
        logger.info(f"=== EVAL RUN COMPLETE ===")
        logger.info(f"Total: {total}, Passed: {passed}, Pass@1: {pass_rate:.2f}%")
        logger.info(f"Phase 4: % Edits Applied Without Retry: {patch_no_retry_rate:.2f}% ({total_patch_success_no_retry}/{total_patch_attempts})")
        logger.info(f"Phase 3: % Errors Self-Corrected: {error_correction_rate:.2f}% ({total_errors_corrected}/{total_errors})")
        
        # Save results
        with open("eval_results.json", "w") as f:
            json.dump({
                "tasks": self.results,
                "metrics": {
                    "pass_rate": pass_rate,
                    "patch_no_retry_rate": patch_no_retry_rate,
                    "error_correction_rate": error_correction_rate
                }
            }, f, indent=2)
            
if __name__ == "__main__":
    harness = EvalHarness()
    asyncio.run(harness.run_evals())
