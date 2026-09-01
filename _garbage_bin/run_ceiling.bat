@echo off
REM ===========================================================================
REM  run_ceiling.bat -- IS 100%% AT RANK 100 EVEN POSSIBLE?
REM
REM  Every run so far has capped at 90-95%%, made of two separate 5%% holes:
REM  one case deleted by a gate, and one survivor ranked past 100. Those need
REM  opposite fixes, and removing gates makes the ranking problem harder, so
REM  chasing them alternately can go on forever.
REM
REM  This settles the question instead. WITH NOTHING DELETED, where does the
REM  answer actually rank? That is the ceiling; no gate work can beat it.
REM
REM    C1  --no-func-gate                      every function in the gated files
REM    C2  --no-gate --no-func-gate            EVERY FUNCTION IN THE REPO
REM
REM  Both run --no-vector. The embedding ranker is the only stage that needs a
REM  model, and embedding ~140,000 functions is ~170,000 chunks -- roughly 90
REM  minutes before the first case reports. Lexical and structural are pure
REM  index work over text that had to be rendered anyway, so dropping the
REM  vector makes the unrunnable configuration runnable.
REM
REM  READ THE RESULT AS A FLOOR ON THE CEILING, NOT AS A SCORE:
REM    * it is missing a whole ranker, so the real pipeline can only do better
REM      on cases where the vector agrees;
REM    * but if lexical and structural TOGETHER cannot place all 20 inside 100
REM      with nothing deleted, then no gate fix reaches 100@100 and the answer
REM      to the question is no.
REM
REM  --limit 6 on C2: it renders the whole repo per case. C1 runs all 20.
REM
REM  CRLF endings, no `^` continuations.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\ceiling.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "BASE=--model all-MiniLM-L6-v2 --device auto --skip-tests --stage2 0 --repo-index --style vague --no-vector"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  ceiling measurement - log: %LOG%
echo ####################################################################

call :say "=== 1/5  regression suite ==="
call :run python -u c2e_test.py
if errorlevel 1 (
    call :note "!! tests failed - the numbers below would be meaningless."
    goto :done
)

call :say "=== 2/5  planting 20 bugs ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases.json --force
if errorlevel 1 goto :done

call :say "=== C0/5  reference - normal gates, no vector (what the two "
call :say "           model-free rankers are worth on their own) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 400 --func-keep 1500 --admit-top 50 --explain --out logs\eval-C0-ref.json

call :say "=== C1/5  --no-func-gate - every function in the gated files ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 2000 --no-func-gate --explain --out logs\eval-C1-nofunc.json

call :say "=== C2/5  --no-gate --no-func-gate - EVERY FUNCTION IN THE REPO ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --no-gate --no-func-gate --limit 6 --explain --out logs\eval-C2-nothing.json

REM ---------------------------------------------------------------- @100
REM  The two holes in recall@100 need OPPOSITE fixes, so they get separate
REM  columns. C1/C2 remove deletion. C3 attacks the other one: a survivor
REM  ranked just outside 100 (hardware/__init__.py at 115 and 157) because
REM  every ranker finds boilerplate unremarkable. The only thing identifying
REM  it is that the user typed the name of the folder it lives in.
call :say "=== C3/5  + auto prior - the anchors already name a folder ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 2000 --no-func-gate --auto-prior 0.9 --auto-prior-floor 0.6 --explain --out logs\eval-C3-autoprior.json

call :say "=== 5/5  side by side ==="
call :run python -u c2e_summary.py logs\eval-C0-ref.json logs\eval-C1-nofunc.json logs\eval-C2-nothing.json logs\eval-C3-autoprior.json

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
python -u "%TEEPY%" "%LOG%" -- %*
if errorlevel 1 call :note "   [above step exited non-zero]"
exit /b
