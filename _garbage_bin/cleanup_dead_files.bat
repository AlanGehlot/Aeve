@echo off
REM ============================================================================
REM  Aeve dead-file cleanup  (review 2026-08-20, item #15 + #21)
REM  Deletes ONLY abandoned patch artifacts (_patched.py / .orig / .rej) and
REM  fix_syntax.py, plus stale __pycache__ dirs. The live files (executor.py,
REM  orchestrator.py, core.py, ...) are the canonical ones and are NOT touched.
REM
REM  Nothing here is imported by the running app -- _patched/.orig/.rej are
REM  git/patch leftovers. Review the list, then run this from the Aeve root.
REM  Tip: run `git status` first if this repo is tracked, so you can eyeball
REM  exactly what disappears.
REM ============================================================================
setlocal
cd /d "%~dp0"
echo Running dead-file cleanup in %CD%
echo.

REM --- thinking\ : one abandoned _patched.py + .orig + .rej per module -------
for %%F in (
  "thinking\executor_patched.py"
  "thinking\executor.py.orig"
  "thinking\executor.py.rej"
  "thinking\lsp_client_patched.py"
  "thinking\lsp_client.py.orig"
  "thinking\lsp_client.py.rej"
  "thinking\mcp_client_patched.py"
  "thinking\mcp_client.py.orig"
  "thinking\mcp_client.py.rej"
  "thinking\orchestrator_patched.py"
  "thinking\orchestrator.py.orig"
  "thinking\orchestrator.py.rej"
  "thinking\patch_tool_patched.py"
  "thinking\patch_tool.py.orig"
  "thinking\patch_tool.py.rej"
  "thinking\prompts_patched.py"
  "thinking\prompts.py.orig"
  "thinking\prompts.py.rej"
  "thinking\rules_parser_patched.py"
  "thinking\rules_parser.py.orig"
  "thinking\rules_parser.py.rej"
  "thinking\tools_patched.py"
  "thinking\tools.py.orig"
  "thinking\tools.py.rej"
  "thinking\tradeoff_patched.py"
  "thinking\tradeoff.py.orig"
  "thinking\tradeoff.py.rej"
  "thinking\fix_syntax.py"
  "config.py.orig"
  "config.py.rej"
  "core.py.orig"
  "core.py.rej"
  "requirements.txt.orig"
  "requirements.txt.rej"
  "mcp_config.json.orig"
  "mcp_config.json.rej"
) do (
  if exist %%F (
    echo   deleting %%F
    del /f /q %%F
  ) else (
    echo   skip     %%F  (not present)
  )
)

echo.
echo --- removing stale __pycache__ directories (mixed 3.12/3.14 .pyc) ---
for /d /r %%D in (__pycache__) do (
  echo   rmdir %%D
  rmdir /s /q "%%D"
)

echo.
echo Done. Verify with `git status` (if tracked) before committing.
endlocal
