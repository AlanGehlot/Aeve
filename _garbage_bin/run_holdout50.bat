@echo off
REM ===========================================================================
REM  run_holdout50.bat -- IS IT UNIVERSAL, OR DID WE POLISH IT AGAINST ha_core?
REM
REM  Everything measured so far: one repo (ha_core), 20 bugs, and symptoms
REM  drawn from `plant_bugs.BEHAVIOUR` -- the same 28 sentences that an audit
REM  showed had leaked into a hand-written lexicon and two phrase->code-shape
REM  tables. Those are deleted; the English->token bridge is derived from the
REM  corpus now. "Derived" is a claim, and this is the test of it.
REM
REM  THREE THINGS CHANGE AT ONCE, ALL HELD OUT:
REM    repo      ansible, never seen -- other vocabulary, layout, conventions
REM    count     50 bugs, not 20
REM    wording   holdout_symptoms.py rewrites every symptom from a SECOND
REM              phrasing table, 78% of whose vocabulary does not appear in
REM              plant_bugs' sentences. Nothing in c2e_web has seen these.
REM
REM  YOUR REPO IS NEVER WRITTEN TO.
REM
REM  The first version of this file planted into D:\ansible-devel and relied
REM  on `plant_bugs --revert`, which restores by running `git checkout`. That
REM  tree has no .git, so the fifty edits would have been permanent -- and the
REM  manifest is no fallback, because it stores before.strip()[:120], having
REM  already lost the indentation and truncated any long line. So this mirrors
REM  the .py files to a scratch tree and plants THERE. The original is opened
REM  read-only. Cleanup is deleting the mirror, which the last step does.
REM
REM  (The earlier file also closed its own window on the git check: it used
REM  `goto :eof`, which skips the pause at the bottom. That is why it looked
REM  like a crash. There is no git check any more.)
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\holdout50.log"
set "TEEPY=%CD%\c2e_tee.py"
set "SOURCE=D:\ansible-devel"
set "CORPUS=D:\_holdout_corpus"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  HELD-OUT RUN - new repo, 50 bugs, new wording
echo #  log: %LOG%
echo #  source (read-only): %SOURCE%
echo #  scratch mirror     : %CORPUS%
echo ####################################################################

call :say "=== 1/6  mirroring the .py files (your repo is not written to) ==="
call :run python -u mirror_repo.py "%SOURCE%" "%CORPUS%"
if errorlevel 1 (
  call :note "   [mirror failed -- stopping before anything is planted]"
  goto :finish
)

call :say "=== 2/6  planting 50 bugs in the MIRROR (seed 404) ==="
call :run python -u plant_bugs.py %CORPUS% --n 50 --out cases-holdout50.json --seed 404 --phrasing varied --force
if errorlevel 1 goto :finish

call :say "=== 3/6  rewriting symptoms in held-out wording ==="
call :run python -u holdout_symptoms.py cases-holdout50.json cases-holdout50-fresh.json 5
if errorlevel 1 goto :finish

call :say "=== 4/6  HELD-OUT WORDING at --top 500 - presence + list length ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-holdout50-fresh.json --style vague --select --top 500 --run 8 --score --hop 0.5

call :say "=== 4b/6 HELD-OUT WORDING at --top 20 - the READABLE depth ==="
call :say "        20 lines is ~256 tokens. This is the number a person, or a"
call :say "        fixer paying per query, actually gets to look at."
call :run python -u c2e_web.py %CORPUS% --cases cases-holdout50-fresh.json --style vague --select --top 20 --run 8 --score --hop 0.5

call :say "=== 5/6  CONTROL - same 50 bugs, plant_bugs' OWN wording ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-holdout50.json --style vague --select --top 500 --run 8 --score --hop 0.5

call :say "=== 6/6  removing the mirror ==="
call :run python -u mirror_repo.py --clean "%CORPUS%"

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  Two PRESENT ANYWHERE lines. Step 4 is the held-out wording, step 5
echo #  the wording every earlier number was measured on. If 4 is far below
echo #  5, the words were doing the work rather than the method.
echo ####################################################################
endlocal
pause
exit /b

:say
echo.>> "%LOG%"
echo %~1
echo %~1 >> "%LOG%"
exit /b

:note
echo %~1
echo %~1 >> "%LOG%"
exit /b

:run
python -u "%TEEPY%" "%LOG%" -- %*
if errorlevel 1 call :note "   [above step exited non-zero]"
exit /b
