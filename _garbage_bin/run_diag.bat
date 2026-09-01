@echo off
REM ===========================================================================
REM  NO CARET CONTINUATIONS, CRLF LINE ENDINGS. This file was LF-only with 22
REM  `^` continuations, and cmd.exe silently swallowed the lines after two of
REM  them: RUN A3 and the entire query-plan step vanished from a 40-minute run
REM  with no error anywhere -- the plan file was never built, so the run that
REM  was supposed to measure the planner ran without one and looked identical
REM  to the run before it. Long lines are ugly; silent skipping is worse.
REM
REM  run_diag.bat — one command, one log, everything needed to diagnose.
REM
REM  Writes EVERYTHING to logs\diag.log as well as the screen, so the whole run
REM  can be pasted back in one piece. Output is piped, so the progress bars
REM  degrade to periodic percentage lines instead of writing thousands of
REM  carriage-return frames into the file.
REM
REM  ORDER IS DELIBERATE. Every ablation below is meaningless if the doctor
REM  finds a stale binary or a damaged corpus, so the doctor runs first and
REM  says so loudly.
REM
REM    run_diag.bat            check, then run every ablation
REM    run_diag.bat restore    ALSO `git checkout -- .` the corpus first
REM    run_diag.bat quick      doctor + tests + RUN A only (~5 min)
REM ===========================================================================
setlocal EnableDelayedExpansion
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
REM Piped python defaults to the console codepage on Windows, so the log
REM would be a mix of cp1252 and utf-8. Pin it.
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
REM ABSOLUTE. A relative log path breaks the moment a stage runs under
REM `pushd c2e_extract` -- Tee-Object then tries c2e_extract\logs\diag.log,
REM which does not exist, and that stage vanishes from the log entirely.
set "LOG=%CD%\logs\diag.log"
REM ABSOLUTE, for the same reason LOG is: `pushd c2e_extract` changes the
REM working directory, so a relative script path fails to open and the whole
REM command -- INCLUDING the cargo build -- never runs at all.
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
if exist "%LOG%" del "%LOG%"

REM Tee needs PowerShell. Without it, fall back to append-only redirection --
REM the log is still complete, the screen just goes quiet during long stages.
REM Tee via python, never PowerShell: `Tee-Object -Encoding` is 7+ only, and
REM on 5.1 the whole pipeline dies and every stage disappears from the log.
set "TEE=1"
if not exist "%TEEPY%" set "TEE=0"
if "%TEE%"=="0" echo (c2e_tee.py missing - output goes to %LOG% only)

echo ####################################################################
echo #  c2e diagnostic - log: %LOG%
echo ####################################################################

REM ---------------------------------------------------------------- build
call :say "=== 1/9  building the rust binaries (always, never `if not exist`) ==="
pushd c2e_extract & call :run cargo build --release & popd
pushd c2e_render  & call :run cargo build --release & popd

REM ---------------------------------------------------------------- restore
if /i "%~1"=="restore" (
    call :say "=== restoring the corpus ==="
    call :run python -u plant_bugs.py %CORPUS% --revert
    call :run git -C %CORPUS% checkout -- .
    call :run git -C %CORPUS% status --porcelain
)

REM ---------------------------------------------------------------- doctor
call :say "=== 2/9  doctor - the checks that catch silent invalidation ==="
call :run python -u c2e_doctor.py %CORPUS%

call :say "=== 3/9  regression suite ==="
call :run python -u c2e_test.py

REM ---------------------------------------------------------------- plant
call :say "=== 4/9  planting 20 bugs ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases.json --force
if errorlevel 1 goto :done

REM ---------------------------------------------------------------- RUN A
call :say "=== 5/9  RUN A - the current configuration (baseline) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2     --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500 --repo-index --explain --out logs\eval-A-baseline.json

REM ---------------------------------------------------------------- STYLES
REM SAME 20 BUGS, DIFFERENT REPORTER. One phrasing is a bet on how articulate
REM the user is. `terse` (RUN A) names the function but not the observable --
REM which is backwards: no user says "async setup entry", every user says
REM "binary sensor". These two say how much articulacy the system needs.
call :say "=== 5b/9  RUN A-user  - how a normal user would report it ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2     --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500 --repo-index --style user --out logs\eval-A2-styleuser.json

call :say "=== 5c/9  RUN A-vague - the least informative report ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2     --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500 --repo-index --style vague --out logs\eval-A3-stylevague.json

REM ----------------------------------------------------------- QUERY PLAN
REM What an LLM given the SYMPTOM AND THE DIRECTORY LISTING is worth. The
REM planner is deliberately blind -- it reads only the symptom text and keys
REM its answer by a hash of it, so it cannot have looked up the answer. Two
REM things retrieval cannot produce for itself: developer vocabulary for the
REM user's words, and a prior over which files matter.
call :say "=== 5d/9  building query plans (symptom + directory only) ==="
call :run python -u make_plans.py %CORPUS% cases.json --style user --out logs\plans-user.json

call :say "=== 5e/9  RUN A-plan - user phrasing + LLM plan ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2     --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500     --repo-index --style user --plans logs\plans-user.json --out logs\eval-A4-plan.json

if /i "%~1"=="quick" goto :summary

REM ---------------------------------------------------------------- RUN B
REM What the SYMPTOM TEXT is worth. Same corpus, same model, the only
REM difference is whether the rankers get the user's own words.
call :say "=== 6/9  RUN B - --no-symptom-query (prices the symptom text) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2     --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500 --repo-index --no-symptom-query --out logs\eval-B-nosymptom.json

REM ---------------------------------------------------------------- RUN C
REM What the FUNCTION-GATE CAP costs. It bound on 17 of 20 cases at 1500, so
REM the answer sitting at 1501 is not hypothetical.
call :say "=== 7/9  RUN C - --func-keep 6000 (prices the cap) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2     --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 6000 --repo-index --out logs\eval-C-cap6000.json

REM ---------------------------------------------------------------- RUN D
REM What the FILE GATE costs. This is the stage that lost 3 cases outright.
REM Limited to 6 cases because it renders the whole repo per case.
call :say "=== 8/9  RUN D - --no-gate, 6 cases (prices the file gate) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2     --device auto --skip-tests --stage2 0 --func-keep 1500 --repo-index --no-gate --limit 6 --out logs\eval-D-nofilegate.json

REM ---------------------------------------------------------------- RUN E
REM What the FUNCTION GATE costs. Slowest of the lot - it embeds everything
REM the file gate kept, which is the cost the gate exists to avoid.
call :say "=== 9/9  RUN E - --no-func-gate, 6 cases (prices the function gate) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json --model all-MiniLM-L6-v2     --device auto --max-files 400 --skip-tests --stage2 0 --no-func-gate --limit 6 --out logs\eval-E-nofuncgate.json

:summary
call :say "=== summary - every run side by side ==="
call :run python -u c2e_summary.py logs\eval-A-baseline.json     logs\eval-A2-styleuser.json logs\eval-A3-stylevague.json     logs\eval-A4-plan.json     logs\eval-B-nosymptom.json logs\eval-C-cap6000.json logs\eval-D-nofilegate.json logs\eval-E-nofuncgate.json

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
if "%TEE%"=="1" (
    REM The tee RUNS the command, so %errorlevel% below is the command's own.
    REM After a cmd pipe it would be the tee's, and a failing stage would look
    REM exactly like a passing one -- which already happened once.
    python -u "%TEEPY%" "%LOG%" -- %*
    if errorlevel 1 call :note "   [above step exited non-zero]"
) else (
    %* >> "%LOG%" 2>&1
)
exit /b
