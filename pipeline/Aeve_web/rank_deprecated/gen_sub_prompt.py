import json

def main():
    prompts = [json.loads(x) for x in open('swe_data/intent_prompts.jsonl')]
    out = []
    
    prompt_str = "You are the Structural Intent LLM. You will read 12 bug symptoms and generate a JSON array of 12 objects. Save the array to D:/Aeve/Aeve_web/rank/swe_data/intents.json.\n\n"
    prompt_str += "For each object, you must provide:\n"
    prompt_str += "1. `id`: the exact id provided in the prompt.\n"
    prompt_str += "2. `possible_names`: identifiers the function might plausibly be called.\n"
    prompt_str += "3. `name_confidence`: 0.0 to 1.0 depending on how explicitly the name is given.\n"
    prompt_str += "4. `flow_pseudo_code`: Python pseudo-code representing the CONTROL AND DATA FLOW of the function.\n\n"
    
    prompt_str += "Here are the 12 symptoms:\n\n"
    for p in prompts:
        prompt_str += f"=== ID: {p['id']} | INSTANCE: {p['instance_id']} ===\n"
        prompt_str += f"SYMPTOM:\n{p['user']}\n"
        prompt_str += "="*40 + "\n\n"
        
    with open('subagent_prompt.txt', 'w', encoding='utf-8') as f:
        f.write(prompt_str)
        
if __name__ == "__main__":
    main()
