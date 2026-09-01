@echo off
REM ===========================================================================
REM  run_regress.bat -- DID MOVING THE BUILD TO RUST CHANGE ANY ANSWER?
REM
REM  The corpus build was rewritten in Rust. Every table it produces feeds the
REM  query path, so the only thing that matters is whether the two baselines
REM  this project rests on still hold:
REM
REM      ha_core   20 planted bugs, seed 91     PRESENT ANYWHERE 20/20
REM      ansible   50 planted bugs, seed 404,   PRESENT ANYWHERE 48/48
REM                held-out wording
REM
REM  Each corpus is checked TWICE over, and both checks have to pass:
REM
REM    TABLES   verify_rust_build.py compares all 13 tables key by key. This is
REM             the strict test -- if a table differs, the corpus is not the
REM             one the baselines were measured on, and a matching score below
REM             would only mean the difference did not happen to matter here.
REM
REM    PRESENCE c2e_rustload.py --eval plants the bugs, builds the corpus BOTH
REM             ways, and scores the same cases through each. The two columns
REM             must agree case by case, not merely in total: two builds can
REM             both score 20/20 while disagreeing about WHICH twenty.
REM
REM  The ansible run needs the MIRROR. plant_bugs writes 50 edits and reverts
REM  by `git checkout`, and D:\ansible-devel has no .git -- so mirror_repo.py
REM  copies the .py files to a scratch tree and the bugs are planted THERE.
REM  Your repo is opened read-only. The last step deletes the mirror.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\regress.log"
set "TEEPY=%CD%\c2e_tee.py"
set "HA=D:\ha_core"
set "ANSIBLE=D:\ansible-devel"
set "MIRROR=D:\_holdout_corpus"
set "EXE=%CD%\c2e_build\target\release\c2e_build.exe"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  REGRESSION - the Rust build against both baselines
echo #  log: %LOG%
echo ####################################################################

call :say "=== 1/8  building the Rust binary ==="
if not exist "c2e_build\Cargo.toml" (
  call :note "   [D:\Aeve\c2e_build\Cargo.toml missing -- nothing to build]"
  goto :finish
)
pushd c2e_build
call :run cargo build --release
popd
if not exist "%EXE%" (
  call :note "   [%EXE% was not produced; cargo on PATH? network for crates?]"
  goto :finish
)

REM ---------------------------------------------------------------- ha_core
call :say "=== 2/8  ha_core: planting 20 bugs (seed 91) ==="
call :run python -u plant_bugs.py %HA% --revert
call :run git -C %HA% checkout -- .
call :run python -u plant_bugs.py %HA% --n 20 --out cases-select.json --seed 91 --phrasing varied --force
if errorlevel 1 goto :cleanup_ha

call :say "=== 3/8  ha_core: ALL 13 TABLES, python vs rust ==="
call :run python -u verify_rust_build.py %HA% --exe "%EXE%"

call :say "=== 4/8  ha_core: PRESENCE both ways - expect 20/20 and 20/20 ==="
call :run python -u c2e_rustload.py --eval %HA% --cases cases-select.json --style vague --exe "%EXE%" --hop 0.5

:cleanup_ha
call :say "=== 5/8  ha_core: reverting ==="
call :run python -u plant_bugs.py %HA% --revert
call :run git -C %HA% status --porcelain

REM ---------------------------------------------------------------- ansible
call :say "=== 6/8  ansible: mirroring (your repo is READ-ONLY) ==="
call :run python -u mirror_repo.py "%ANSIBLE%" "%MIRROR%"
if errorlevel 1 (
  call :note "   [mirror failed -- skipping the held-out baseline]"
  goto :finish
)
call :run python -u plant_bugs.py %MIRROR% --n 50 --out cases-holdout50.json --seed 404 --phrasing varied --force
if errorlevel 1 goto :cleanup_mirror
call :run python -u holdout_symptoms.py cases-holdout50.json cases-holdout50-fresh.json 5

call :say "=== 7/8  ansible: ALL 13 TABLES, then PRESENCE - expect 48/48 ==="
call :run python -u verify_rust_build.py %MIRROR% --exe "%EXE%"
call :run python -u c2e_rustload.py --eval %MIRROR% --cases cases-holdout50-fresh.json --style vague --exe "%EXE%" --hop 0.5

:cleanup_mirror
call :say "=== 8/8  removing the mirror ==="
call :run python -u mirror_repo.py --clean "%MIRROR%"

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  Six lines decide it:
echo #    ha_core   ALL TABLES MATCH
echo #    ha_core   PRESENT ANYWHERE   python 20/20   rust 20/20
echo #    ha_core   agree on presence  20/20
echo #    ansible   ALL TABLES MATCH
echo #    ansible   PRESENT ANYWHERE   python 48/..   rust 48/..
echo #    ansible   agree on presence  50/50
echo #
echo #  "agree on presence" is the one people skip. Two builds can both
echo #  score 20/20 and disagree about which twenty; that would still be
echo #  a corpus difference, and it would still be a bug.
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
