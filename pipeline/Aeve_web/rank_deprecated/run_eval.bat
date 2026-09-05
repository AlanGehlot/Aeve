python features.py --cases swe_data/cases.json --symptoms swe_data/symptoms.json --intents swe_data/intents.json --root-key project --root-map root_map.json --root "D:/Aeve/swe_repos" --split-at 10 --out swe.npz
python tune.py swe.npz --group coarse
