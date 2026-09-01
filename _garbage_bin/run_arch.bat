@echo off
REM ===========================================================================
REM  run_arch.bat -- prices EACH architectural fix separately, in order.
REM
REM  Six runs, same 20 bugs, same model, same realistic user phrasing. Each run
REM  turns on exactly one more thing than the one before it, so the difference
REM  between two adjacent tables is that one change and nothing else. A batch
REM  of fixes measured only in aggregate teaches you nothing about which fix
REM  earned its keep -- and this codebase has already shipped one "improvement"
REM  (fuse_scores) that measured WORSE than what it replaced.
REM
REM    F0  the old pipeline           --admit-top 0 --no-pin
REM    F1  + admit floor              (arch #1, function gate stops deleting)
REM    F2  + plan prior admits files  (arch #1, file gate stops deleting)
REM    F3  + mined vocabulary         (arch #5, the user/developer word gap)
REM    F4  + reference graph          (arch #4, codebase as graph not bag)
REM    F5  + git evidence             (arch #3, signal not from the renderer)
REM
REM  The Rust extractor now indexes the file path, so FunctionGate.SCHEMA went
REM  2 -> 3 and the 122,000-row keyword index REBUILDS on the first run below.
REM  Expect the first eval to be several minutes slower than the rest. That is
REM  the rebuild, not a regression.
REM
REM  CRLF endings, no `^` continuations -- run_diag.bat silently ate two whole
REM  stages that way.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\arch.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "BASE=--model all-MiniLM-L6-v2 --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500 --repo-index --style user"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  architecture ablation - log: %LOG%
echo ####################################################################

call :say "=== 1/10  rebuilding the rust binaries (the extractor CHANGED) ==="
pushd c2e_extract & call :run cargo build --release & popd
pushd c2e_render  & call :run cargo build --release & popd

call :say "=== 2/10  doctor - including the new extractor-contract check ==="
call :run python -u c2e_doctor.py %CORPUS%

call :say "=== 3/10  regression suite ==="
call :run python -u c2e_test.py
if errorlevel 1 (
    call :note "!! tests failed - the ablations below would be meaningless."
    goto :done
)

call :say "=== 4/10  planting 20 bugs (symptom leak now recorded per style) ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases.json --force
if errorlevel 1 goto :done

call :say "=== 5/10  hand-written query plans (stand-in for a real expander) ==="
call :run python -u llm_expand.py cases.json --style user --out logs\plans-user.json

call :say "=== F0/10  BASELINE - the old pipeline, gates delete ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --admit-top 0 --no-pin --explain --out logs\eval-F0-old.json

call :say "=== F1/10  + ADMIT FLOOR (arch #1, function gate) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --admit-top 50 --no-pin --explain --out logs\eval-F1-floor.json

call :say "=== F2/10  + PLAN PRIOR ADMITS FILES (arch #1, file gate) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --admit-top 50 --plans logs\plans-user.json --explain --out logs\eval-F2-pin.json

call :say "=== F3/10  + MINED VOCABULARY (arch #5) - first run parses the repo ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --admit-top 50 --plans logs\plans-user.json --expand --explain --out logs\eval-F3-expand.json

call :say "=== F4/10  + REFERENCE GRAPH (arch #4) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --admit-top 50 --plans logs\plans-user.json --expand --graph-alpha 0.4 --explain --out logs\eval-F4-graph.json

call :say "=== F5/10  + GIT EVIDENCE (arch #3) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --admit-top 50 --plans logs\plans-user.json --expand --graph-alpha 0.4 --git-weight 0.15 --explain --out logs\eval-F5-git.json

call :say "=== F6/10  + NESTED REFIT of the top 100 (arch: recall@1 headroom) ==="
call :run python -u c2e_eval.py %CORPUS% cases.json %BASE% --admit-top 50 --plans logs\plans-user.json --expand --graph-alpha 0.4 --refit-top 100 --explain --out logs\eval-F6-refit.json

call :say "=== 10/10  every step side by side ==="
call :run python -u c2e_summary.py logs\eval-F0-old.json logs\eval-F1-floor.json logs\eval-F2-pin.json logs\eval-F3-expand.json logs\eval-F4-graph.json logs\eval-F5-git.json logs\eval-F6-refit.json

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
REM pipe it would be the tee's, and a failing stage would look identical to a
REM passing one -- which has already happened here once.
python -u "%TEEPY%" "%LOG%" -- %*
if errorlevel 1 call :note "   [above step exited non-zero]"
exit /b
