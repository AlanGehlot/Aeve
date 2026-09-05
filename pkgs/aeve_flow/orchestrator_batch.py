import json

intent = json.load(open("test_intent.json"))

# The Big LLM provided the task with a batch number
task = intent["expectations"][0]
print(f"Task: {task['id']}")
print(f"Target Batch: {task['match']['batch']}")

# Simulate Small LLM response
small_llm_response = {
  "search_block": "        prep = self.prepare_request(req)",
  "new_code": "        log_request_dispatch(req)\n"
}

print(f"\nSmall LLM generated snippet: {small_llm_response['new_code'].strip()}")
print(f"Anchor search block: {small_llm_response['search_block'].strip()}")

# Format the aeve_edit tool payload
aeve_edit_payload = {
    "file": task['match']['file'],
    "batches": [task['match']['batch']],
    "search_block": small_llm_response["search_block"],
    # Append the new code before the search block
    "replace_block": small_llm_response["new_code"] + small_llm_response["search_block"]
}

print("\n--- FORMATTED aeve_edit TOOL CALL ---")
print(json.dumps(aeve_edit_payload, indent=2))
