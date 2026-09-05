@echo off
setlocal enabledelayedexpansion
REM ===================================================================
REM  Aeve reorg
REM
REM   1. c2e_build and c2e_index  ->  engine\, beside the Python they
REM      replace. rust_paths.py already searches there.
REM   2. code2english and everything that only exists to check it  ->
REM      old_depreciated\.  The renderer is not on the bug-finding path
REM      and nothing imports it any more.
REM   3. c2e_render and c2e_extract -> old_depreciated\. They are the
REM      Rust ports OF the renderer, so they go with it.
REM   4. dead .orig / .rej / _patched copies -> old_depreciated\.
REM
REM  NOTHING IS DELETED HERE. Everything lands in old_depreciated\.
REM  Run the tests, then aeve_purge.bat to remove it for good, or
REM  aeve_reorg_undo.bat to put it all back.
REM
REM  Run this from the repo root. Commit or stash first.
REM ===================================================================

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\engine" (
  echo ERROR: no engine\ under "%ROOT%". Put this .bat in the repo root.
  exit /b 1
)
set "DEP=%ROOT%\old_depreciated"
if not exist "%DEP%\engine\"   mkdir "%DEP%\engine"
if not exist "%DEP%\thinking\" mkdir "%DEP%\thinking"

echo.
echo === repo root: %ROOT%
echo.

REM --- 1. the two crates that are still used --------------------------
echo === 1. crates -^> engine\
for %%C in (c2e_build c2e_index) do (
  if exist "%ROOT%\rust\%%C\" (
    if exist "%ROOT%\engine\%%C\" (
      echo   SKIP  %%C -- engine\%%C already exists
    ) else (
      move "%ROOT%\rust\%%C" "%ROOT%\engine\%%C" >nul && echo   moved rust\%%C -^> engine\%%C
    )
  ) else (
    if exist "%ROOT%\engine\%%C\" ( echo   ok    %%C already in engine\ ) else ( echo   MISS  %%C not found )
  )
)

REM --- 2. the renderer's Rust ports -----------------------------------
echo.
echo === 2. renderer crates -^> old_depreciated\
for %%C in (c2e_render c2e_extract) do (
  for %%D in ("%ROOT%\rust\%%C" "%ROOT%\engine\%%C") do (
    if exist "%%~D\" (
      if exist "%DEP%\%%C\" ( echo   SKIP  %%C -- already in old_depreciated\ ) else (
        move "%%~D" "%DEP%\%%C" >nul && echo   moved %%C -^> old_depreciated\%%C
      )
    )
  )
)
if exist "%ROOT%\rust\" (
  dir /b "%ROOT%\rust" 2>nul | findstr "." >nul
  if errorlevel 1 ( rmdir "%ROOT%\rust" & echo   removed empty rust\ ) else ( echo   kept rust\ -- not empty )
)

REM --- 3. code2english and its tooling --------------------------------
REM  code2english.py   the AST -> English renderer. c2e_web's own header
REM                    says the rendering measured worthless (lexical 0%%
REM                    and structural 0%% at rank 1). Nothing imports it:
REM                    its two survivors are now engine\c2e_terms.py.
REM  c2e_check.py      diffs c2e_render against the Python renderer.
REM  c2e_doctor.py     checks the renderer and the embedding cache.
REM                    The crate health check it also did now lives in
REM                    engine\rust_paths.py -- run that instead.
REM  c2e_eval.py       the old FileGate/FunctionGate/embedding harness.
echo.
echo === 3. code2english + its tooling -^> old_depreciated\
REM  c2e_rustload.py   Rust analysed, then Python REBUILT every dict so the
REM                    query path would not change. Its own comment: binary
REM                    ~15s, rebuild ~57s -- 38s of pure Python became 55s.
REM                    engine\rust_web.py does the opposite: the index IS the
REM                    web, nothing is rebuilt, 4.2s -> 0.25s.
for %%F in (code2english.py c2e_check.py c2e_doctor.py c2e_eval.py c2e_rustload.py) do (
  if exist "%ROOT%\engine\%%F" (
    move /Y "%ROOT%\engine\%%F" "%DEP%\engine\" >nul && echo   moved engine\%%F
  ) else ( echo   ok    %%F already gone )
)

REM --- 4. dead copies nothing imports ---------------------------------
REM  prompts_patched.py is NOT here: engine\build_prompts.py line 2 does
REM  `import thinking.prompts_patched as p`, so it is live.
echo.
echo === 4. dead files -^> old_depreciated\
set /a D=0
for %%F in (executor lsp_client mcp_client orchestrator patch_tool prompts rules_parser tools tradeoff) do (
  for %%E in (orig rej) do (
    if exist "%ROOT%\pkgs\thinking\%%F.py.%%E" (
      move /Y "%ROOT%\pkgs\thinking\%%F.py.%%E" "%DEP%\thinking\" >nul & set /a D+=1
    )
  )
)
for %%F in (executor_new.py executor_patched.py lsp_client_patched.py mcp_client_patched.py orchestrator_patched.py patch_tool_patched.py rules_parser_patched.py tools_patched.py tradeoff_patched.py canonical_diff_auditor_TEMP.py c2e_web.polyglot.py) do (
  if exist "%ROOT%\pkgs\thinking\%%F" (
    move /Y "%ROOT%\pkgs\thinking\%%F" "%DEP%\thinking\" >nul & set /a D+=1
  )
)
echo   %D% dead file^(s^) moved

REM --- 5. prove it still works ----------------------------------------
echo.
echo === 5. crates
python "%ROOT%\engine\rust_paths.py" c2e_build c2e_index
echo.
echo === 6. does the engine still import with code2english gone?
python -c "import sys,os; sys.path[:0]=[r'%ROOT%\pkgs\thinking', r'%ROOT%\pkgs', r'%ROOT%\engine']; import c2e_web, c2e_terms, rust_paths, rust_compose, rust_web, web_locator, filesel; print('  ok: every module on the bug-finding path imports')"

echo.
echo Done. Nothing was deleted -- it is all in old_depreciated\.
echo   run your tool, then:  aeve_purge.bat   to delete old_depreciated\
echo   or:                   aeve_reorg_undo.bat   to put it all back
endlocal
