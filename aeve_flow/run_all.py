import json
from run_full_pipeline import run_pipeline

def main():
    print("STARTING FULL END-TO-END SUITE")
    print("Big LLM Intents loaded. Dispatching to aeve_flow graph engine...\n")
    
    # 1. Ceval test
    intent_ceval = json.load(open("test_intent_ceval.json"))
    run_pipeline("TEST 1: ceval_buggy.c (Logic Flips & Missing Return)", "ceval_buggy.c", intent_ceval)
    
    # 2. Hard bug test
    intent_hard = json.load(open("test_intent_hard.json"))
    run_pipeline("TEST 2: sessions_hard_bug.py (Wrong Class & Wrong Variable)", "sessions_hard_bug.py", intent_hard)
    
    # 3. Nightmare loop test
    intent_nightmare = json.load(open("test_intent_nightmare.json"))
    run_pipeline("TEST 3: sessions_nightmare.py (Structural loop rewrite)", "sessions_nightmare.py", intent_nightmare)

if __name__ == "__main__":
    main()
