import pathlib
content = pathlib.Path(r'D:\Aeve\thinking\prompts.py').read_text(encoding='utf-8')

old_rule = '''- No over-engineering: no features beyond what was asked, no refactors of
  untouched code, no helpers for one-time operations, no defensive handling
  for states that cannot occur, no docstrings on code you did not change.'''

new_rule = '''- No over-engineering: no features beyond what was asked, no refactors of
  untouched code, no helpers for one-time operations, no defensive handling
  for states that cannot occur, no docstrings on code you did not change.
- Architecture KISS (Keep It Stupidly Simple): When building new scripts, toy apps,
  or games, build them as a SINGLE cohesive file (e.g., game.py) unless explicitly
  instructed to modularize. Do not decouple logic into MVC components or multiple
  files (like dice.py, board.py, player.py). Pragmatism beats enterprise architecture.'''

content = content.replace(old_rule, new_rule)
pathlib.Path(r'D:\Aeve\thinking\prompts.py').write_text(content, encoding='utf-8')
print("Patched prompts.py with KISS rule!")
