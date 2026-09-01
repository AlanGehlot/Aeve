import os

repo_std = 'd:/Aeve/bench_repos/pandas_standard'
repo_aeve = 'd:/Aeve/bench_repos/pandas_aeve'

def reset_repo(path):
    os.system(f'cd {path} && git restore . && git clean -fd')

reset_repo(repo_std)
reset_repo(repo_aeve)

def inject_bugs(repo):
    # Bug 1: Syntax Error in series.py (replace combine with broken syntax)
    series_path = os.path.join(repo, 'pandas', 'core', 'series.py')
    with open(series_path, 'r', encoding='utf-8') as f:
        series_code = f.read()
    series_code = series_code.replace('def combine(', 'def combine(self, other, func, fill_value=None # BUG MISSING PAREN')
    with open(series_path, 'w', encoding='utf-8') as f:
        f.write(series_code)

    # Bug 2: Logical Error in frame.py (replace dropna 'any' with 'all')
    frame_path = os.path.join(repo, 'pandas', 'core', 'frame.py')
    with open(frame_path, 'r', encoding='utf-8') as f:
        frame_code = f.read()
    frame_code = frame_code.replace("how: AnyAll | NoDefault = no_default", "how: AnyAll | NoDefault = 'all'")
    with open(frame_path, 'w', encoding='utf-8') as f:
        f.write(frame_code)

    # Bug 3: Subtle Error in readers.py (change read_csv default sep to semicolon)
    readers_path = os.path.join(repo, 'pandas', 'io', 'parsers', 'readers.py')
    with open(readers_path, 'r', encoding='utf-8') as f:
        read_code = f.read()
    read_code = read_code.replace('sep: str | None | lib.NoDefault = no_default,', "sep: str | None | lib.NoDefault = ';',")
    with open(readers_path, 'w', encoding='utf-8') as f:
        f.write(read_code)

inject_bugs(repo_std)
inject_bugs(repo_aeve)
print('Bugs injected successfully.')
