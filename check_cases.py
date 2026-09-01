import json
cases = json.load(open('d:/Aeve/cases_real.json'))
for i, c in enumerate(cases):
    print('Case', i, c['qname'], c['symptom'][:50])
