@echo off
REM ===========================================================================
REM  run_gate.bat -- prices the FILE GATE fixes, on the style that exposes them.
REM
REM  WHY --style vague AND NOT user. The file gate lost 2 of 20 on `user` and
REM  4 of 20 on `vague`. A fix aimed at the file gate has to be measured where
REM  the file gate is failing, or the run reports noise. `run_arch.bat` uses
REM  `user`; this one uses `vague` deliberately, and the two tables must never
REM  be read side by side -- different questions, different denominators.
REM
REM  All four vague losses have one shape: the target matched exactly ONE
REM  anchor, and that anchor was the component name.
REM
REM    case 5   esphome    (0.7%)   only anchor matching the target
REM    case 8   hardware   (2.1%)   only anchor matching the target
REM    case 17  threshold  (1.3%)   only anchor matching the target
REM    case 14  extra     (10.7%)   NO component anchor at all
REM
REM  Summed IDF cannot keep a file that matches one rare anchor over files
REM  matching several mediocre ones. Case 14 is worse than that: the symptom
REM  says "my helpers" and `helpers` is not even an anchor -- select_anchors
REM  drops it as too common -- so there is NO lexical route to that file at all.
REM
REM    G0  as it stands
REM    G1  --reserve-frac 0     what the reservation as a whole is worth
REM    G2  --graph-gate 100     structure: neighbours of the top 100 kept files
REM    G3  --max-files 2000     the budget was rationing the CHEAP stage
REM    G4  G2 + G3 together
REM
REM  The reservation ORDERING fix (pools sorted by share of score rather than
REM  by the summed score that caused the problem) is unconditional -- it is a
REM  bug fix to an existing mechanism, not a feature. G1 prices the mechanism;
REM  the ordering within it is covered by the regression suite, which asserts
REM  the old ordering fails.
REM
REM  CRLF endings, no `^` continuations.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\gate.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "BASE=--model all-MiniLM-L6-v2 --device auto --skip-tests --stage2 0 --func-keep 1500 --repo-index --style vague --admit-top 50"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  file-gate ablation - log: %LOG%
echo ####################################################################

call :say "=== 1/8  regression suite ==="
call :run python -u c2e_test.py
if errorlevel 1 (
    call :note "!! tests failed - the ablations below would be meaningless."
    goto :done
)

call :say "=== 2/8  planting 20 bugs ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases.json --force
if errorlevel 1 goto :done

call :say "=== G0/8  as it stands ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 400 --explain --out logs\eval-G0-now.json

call :say "=== G1/8  --reserve-frac 0 - what the reservation is worth ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 400 --reserve-frac 0 --explain --out logs\eval-G1-noreserve.json

call :say "=== G1b/8 --path-weight 0 - what the PATH is worth to the gate ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 400 --path-weight 0 --explain --out logs\eval-G1b-nopath.json

call :say "=== G2/8  --graph-gate 100 - structure the gate has never used ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 400 --graph-gate 100 --explain --out logs\eval-G2-graphgate.json

call :say "=== G3/8  --max-files 2000 - the budget rationed the cheap stage ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 2000 --explain --out logs\eval-G3-wide.json

call :say "=== G4/8  --graph-gate 100 --max-files 2000 - both ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 2000 --graph-gate 100 --explain --out logs\eval-G4-both.json

call :say "=== G5/8  --graph-gate + --max-files 2000 + FORCED admission ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --max-files 2000 --graph-gate 100 --graph-force 60 --explain --out logs\eval-G5-forced.json

call :say "=== 8/8  side by side ==="
call :run python -u c2e_summary.py logs\eval-G0-now.json logs\eval-G1-noreserve.json logs\eval-G1b-nopath.json logs\eval-G2-graphgate.json logs\eval-G3-wide.json logs\eval-G4-both.json logs\eval-G5-forced.json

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
