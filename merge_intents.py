import json
import glob
import os
import time

def merge():
    files = glob.glob(r'D:\Aeve\swe_intents\out_*.json')
    if len(files) < 15:
        print(f'Only {len(files)} / 15 files are ready. Waiting...')
        return
        
    all_intents = []
    for i in range(15):
        file = rf'D:\Aeve\swe_intents\out_{i}.json'
        if not os.path.exists(file):
            print(f'Missing {file}')
            return
            
        try:
            with open(file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                all_intents.extend(data)
        except Exception as e:
            print(f'Error reading {file}: {e}')
            return
            
    with open(r'D:\Aeve\swe_lite_intents.json', 'w', encoding='utf-8') as f:
        json.dump(all_intents, f, indent=2)
        
    print(f'Successfully merged {len(all_intents)} intents into D:\Aeve\swe_lite_intents.json!')

if __name__ == '__main__':
    merge()
