import os

repo = 'd:/Aeve/bench_repos/pandas'

def reset_repo(path):
    os.system(f'cd {path} && git restore . && git clean -fd')

reset_repo(repo)

def inject_bugs(repo):
    # Bug 1: Syntax Error in series.py
    series_path = os.path.join(repo, 'pandas', 'core', 'series.py')
    with open(series_path, 'r', encoding='utf-8') as f:
        series_code = f.read()
    series_code = series_code.replace('def combine(', 'def combine(self, other, func, fill_value=None # BUG MISSING PAREN')
    with open(series_path, 'w', encoding='utf-8') as f:
        f.write(series_code)

    # Bug 2: Logical Error in frame.py
    frame_path = os.path.join(repo, 'pandas', 'core', 'frame.py')
    with open(frame_path, 'r', encoding='utf-8') as f:
        frame_code = f.read()
    frame_code = frame_code.replace("how: AnyAll | lib.NoDefault = lib.no_default,", "how: AnyAll | lib.NoDefault = 'all', # BUG FLIPPED")
    with open(frame_path, 'w', encoding='utf-8') as f:
        f.write(frame_code)

    # Bug 3: Subtle Error in readers.py
    readers_path = os.path.join(repo, 'pandas', 'io', 'parsers', 'readers.py')
    with open(readers_path, 'r', encoding='utf-8') as f:
        read_code = f.read()
    read_code = read_code.replace("sep: str | None | lib.NoDefault = lib.no_default,", "sep: str | None | lib.NoDefault = ';', # BUG SEMICOLON")
    with open(readers_path, 'w', encoding='utf-8') as f:
        f.write(read_code)

inject_bugs(repo)
print('Bugs injected into original pandas repo successfully.')
