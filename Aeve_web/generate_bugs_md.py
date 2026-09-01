import json

def main():
    cases = json.load(open('dataset_all.json', encoding='utf-8'))
    symptoms = json.load(open('dataset_all_symptoms.json', encoding='utf-8'))
    intents = json.load(open('dataset_all_intents.json', encoding='utf-8'))
    
    with open('345_BUGS_LIST.md', 'w', encoding='utf-8') as f:
        f.write("# L2D and LN 345 Synthetic Bugs List\n\n")
        f.write("This document contains the 345 cases extracted from L2D and LN, along with their hallucinated symptoms and generated intents.\n\n")
        
        for i, (case, symptom, intent) in enumerate(zip(cases, symptoms, intents)):
            f.write(f"### Bug {i+1} (`{case.get('project', 'unknown')}`)\n")
            f.write(f"- **File:** `{case.get('file', 'unknown')}`\n")
            f.write(f"- **Target Function:** `{case.get('qname', 'unknown')}`\n")
            f.write(f"- **Symptom:** {symptom.get('symptom', 'unknown')}\n")
            
            f.write(f"- **Intent Names:** {intent.get('possible_names', [])}\n")
            f.write(f"- **Intent Flow:**\n```python\n{intent.get('flow_pseudo_code', '')}\n```\n\n")
            
    print("Wrote 345_BUGS_LIST.md")

if __name__ == '__main__':
    main()
