@echo off
REM ===========================================================================
REM  run_agent_bug.bat -- THE WEB LANE, INSIDE THE AGENT, END TO END.
REM
REM  find_bug now runs three stages:
REM
REM    GENERATE   c2e_web derives the candidate LINES from the symptom, then
REM               collapses them onto enclosing FUNCTIONS. No model. This is
REM               the step that owns presence (20/20 ha_core, 48/48 ansible).
REM    SHORTLIST  ONE call to config's router_model (the FAST tier) with the
REM               function names. Measured: target function 20/20, 19 at #1.
REM    FIX        ONE call to thinking_model with the SOURCE of the top 5,
REM               retriever-flagged lines marked `>`.
REM
REM  Neither tier is named in the code -- both come from config.
REM
REM  It falls back to the old fanout locator on any failure, so the worst case
REM  is the behaviour that shipped before. Set AEVE_FIND_BUG_ENGINE=fanout to
REM  force the old path and compare.
REM
REM  PLANT FIRST. The bug is an uncommitted working-tree change, so it has to
REM  exist before the agent runs -- and note that means `git diff` shows it,
REM  which is why an agent WITH git access is not a fair baseline here.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\agentbug.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
if exist "%LOG%" del "%LOG%"

call :say "=== 1/3  planting the same 20 bugs (seed 91) ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases-select.json --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 2/3  the web lane on every case (fast shortlist + strong fix) ==="
call :run python -u web_locator_eval.py %CORPUS% --cases cases-select.json --style vague --out logs/agentbug

call :say "=== 3/3  the SAME cases through the old fanout, to compare ==="
set "AEVE_FIND_BUG_ENGINE=fanout"
call :run python -u web_locator_eval.py %CORPUS% --cases cases-select.json --style vague --engine fanout --out logs/agentbug-fanout
set "AEVE_FIND_BUG_ENGINE="

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  Per case: the shortlist rank of the true function, whether the
echo #  drafted fix matches the planted line, and the token cost of both
echo #  model calls. The comparison line at the end is web vs fanout on
echo #  the same twenty bugs.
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
