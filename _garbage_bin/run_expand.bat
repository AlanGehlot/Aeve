@echo off
REM ===========================================================================
REM  run_expand.bat -- prices the QUERY EXPANDER, and nothing else.
REM
REM  Two runs, identical in every respect except whether the rankers are handed
REM  a plan. Same corpus, same 20 bugs, same model, same user phrasing. The
REM  difference between the two tables is what closing the vocabulary gap is
REM  worth, and it is the only number this file exists to produce.
REM
REM  IMPORTANT: llm_expand.py is a LOOKUP TABLE for twenty exact sentences.
REM  `plant_bugs.py --force` picks new bugs and therefore new symptoms, and the
REM  table will then match nothing. So this file does NOT re-plant: it uses the
REM  cases.json already on disk, which is the one the table was written
REM  against. llm_expand exits non-zero and names the misses if that stops
REM  being true -- do not ignore it, a partial plan file makes the second run a
REM  mixture and its recall number meaningless.
REM
REM  CRLF endings, no `^` continuations. run_diag.bat silently ate two whole
REM  stages that way; long lines are ugly, silent skipping is worse.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\expand.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  query-expander A/B - log: %LOG%
echo ####################################################################

call :say "=== 1/5  planting the SAME 20 bugs the plan table was written for ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases.json
if errorlevel 1 goto :done

call :say "=== 2/5  building the hand-written plans (stand-in for the LLM) ==="
call :run python -u llm_expand.py cases.json --style user --out logs\plans-user.json
if errorlevel 1 (
    call :say "!! plan table did not cover these cases - ABORTING, see above."
    goto :done
)

call :say "=== 3/5  CONTROL - user phrasing, no plan ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2 --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500 --repo-index --style user --explain --out logs\eval-X1-noplan.json

call :say "=== 4/5  TREATMENT - user phrasing + plan ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2 --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500 --repo-index --style user --plans logs\plans-user.json --explain --out logs\eval-X2-plan.json

call :say "=== 5/5  side by side ==="
call :run python -u c2e_summary.py logs\eval-X1-noplan.json logs\eval-X2-plan.json

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo ####################################################################
endlocal
pause
exit /b

REM --------------------------------------------------------------------------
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
REM The tee RUNS the command, so errorlevel is the command's own. After a cmd
REM pipe it would be the tee's, and a failing stage would look like a passing
REM one -- which has already happened here once.
python -u "%TEEPY%" "%LOG%" -- %*
if errorlevel 1 call :note "   [above step exited non-zero]"
exit /b
