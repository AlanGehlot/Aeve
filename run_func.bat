@echo off
REM ===========================================================================
REM  run_func.bat -- TWO QUESTIONS, BOTH ABOUT THINGS I ADDED ON AN ARGUMENT
REM                 RATHER THAN A MEASUREMENT.
REM
REM  1) --func P   Does ranking by ENCLOSING FUNCTION beat ranking by line?
REM                Each line's score is summed over its enclosing def and
REM                divided by len**P, and the best functions' lines print
REM                together.
REM                  P=0.0  pure sum   P=0.5  sqrt   P=1.0  mean
REM                Ordering only -- nothing is dropped, so PRESENT ANYWHERE
REM                must stay 20/20 in every run. If it moves, that is a bug.
REM
REM                Expect 0.5 and 1.0 to be duds: a module-level line is a
REM                group of size 1 and is never divided, while a 20-line
REM                function is divided by 20**P, so singletons win
REM                structurally at P>=0.5 -- and ~20% of the pool is
REM                module-level. 0.0 is the setting with a real chance.
REM
REM  2) --ab       Is the synonym expansion in the agent lane worth its cost?
REM                `thinking/synonyms.expand` (thesaurus + WordNet, filtered by
REM                repo_vocab so only fragments THIS repo uses survive) was
REM                wired into web_locator because the project already had it
REM                and it has the right shape. That is an argument, not a
REM                measurement -- and an UNFILTERED WordNet expansion was
REM                measured on this corpus before and its noise matched the
REM                targets, which is exactly why this needs checking.
REM
REM                No model is called. It reports, for expansion on and off:
REM                  PRESENT  is the target's function in the pool at all
REM                  POOL     how many functions the fast tier must read
REM                  TIME     scope+land is 94% of local time already
REM
REM                If PRESENT is equal and the pool and the time are bigger,
REM                the expansion is pure cost and should default off.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\func.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "CASES=cases-select.json"
if exist "%LOG%" del "%LOG%"

call :say "=== 1/6  restoring and planting (seed 91, same as every run) ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .
call :run python -u plant_bugs.py %CORPUS% --n 20 --out %CASES% --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 2/6  BASELINE - per-line ordering, today's behaviour ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5

call :say "=== 3/6  --func 0.0   (pure sum) ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5 --func 0.0

call :say "=== 4/6  --func 0.5   (sqrt) ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5 --func 0.5

call :say "=== 5/6  --func 1.0   (mean) ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5 --func 1.0

call :say "=== 6/6  SYNONYM EXPANSION A/B - the agent lane, no model ==="
call :run python -u thinking\web_locator.py --ab %CORPUS% --cases %CASES% --style vague --hop 0.5

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  Steps 2-5: PRESENT ANYWHERE must be 20/20 in all four (ordering
echo #  only). PRINTED WITHIN is the number being moved; baseline is 7/20.
echo #
echo #  Step 6: two blocks, expand OFF then ON. Equal PRESENT with a
echo #  bigger pool and more time means the expansion is pure cost.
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
