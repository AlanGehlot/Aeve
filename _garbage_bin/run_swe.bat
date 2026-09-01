@echo off
REM ===========================================================================
REM  run_swe.bat -- DOES ANY OF THIS SURVIVE REAL BUGS?
REM
REM  Every number in this project traces back to plant_bugs, which mutates ONE
REM  EXISTING LINE and then writes a symptom about it. That generator cannot
REM  produce the case its own design would fail on, so 20/20 and 48/48 say
REM  nothing about real bugs. SWE-bench Lite is 300 real issues with the
REM  maintainers' real patches. One question, no model, no API cost:
REM
REM      does the candidate pool contain a line the gold patch touches?
REM
REM  THREE OUTCOMES, AND THEY MUST NOT BE CONFLATED:
REM
REM    PRESENT    a line the patch deletes or replaces is in the pool.
REM    MISSED     such a line exists and the pool does not have it. Retrieval
REM               failed. The report says whether the SCOPE COLLAPSED (the pool
REM               was most of the repo) which is a different bug from the seam
REM               missing the line.
REM    NO-TARGET  the patch only ADDS lines. There is no buggy line to be
REM               present -- the bug is code nobody wrote. The web retrieves
REM               lines that EXIST, so this class is structurally invisible and
REM               no tuning changes it. plant_bugs cannot generate one, which
REM               is exactly why nobody knows how big this bucket is.
REM
REM  "60% present" means completely different things depending on whether the
REM  other 40% is MISSED or NO-TARGET. That split is the point of the run.
REM
REM  WHAT IT COSTS
REM    - clones ~11 repos in full (django and sympy are large): 3-5 GB
REM    - one `git checkout` and one CORPUS BUILD per instance, 300 of them
REM    - this is where the Rust builder earns itself; --exe is passed below and
REM      falls back to the Python build if the binary is not there
REM
REM  Start with --limit 25 if you want a number in minutes rather than hours.
REM  Change LIMIT below; 0 means all 300.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\swe.log"
set "TEEPY=%CD%\c2e_tee.py"
set "REPOS=D:\swe_repos"
set "EXE=%CD%\c2e_build\target\release\c2e_build.exe"
set "LIMIT=0"
REM  If scope_of resolves to this many files or fewer, distrust it and search
REM  the whole repo. 11 of the first 13 misses had a scope of 1-18 files out of
REM  thousands. A too-wide scope costs RANK, which later stages fix; a too-
REM  narrow one costs PRESENCE, which nothing downstream can recover.
set "ADAPTIVE=20"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  SWE-bench Lite - PRESENCE against real patches
echo #  clones -^> %REPOS%      log -^> %LOG%
echo ####################################################################

call :say "=== 1/4  dependencies ==="
call :run python -u -c "import datasets;print('datasets',datasets.__version__)"
if errorlevel 1 (
  call :note "   [pip install datasets    -- the instances live on HuggingFace,]"
  call :note "   [ not in D:\SWE-bench-main, which is only the grading harness]"
  goto :finish
)
call :run git --version
if errorlevel 1 (
  call :note "   [git is not on PATH; every instance needs a checkout]"
  goto :finish
)

call :say "=== 2/4  the corpus builder ==="
REM  REBUILD IT. This bat ran a STALE .exe once -- the sources on disk had a
REM  UTF-8 fix that the binary did not, so it panicked on a Hebrew character
REM  1/300 instances in and the error pointed at a line that was by then a
REM  comment. A 300-instance run is far too expensive to start against a
REM  binary nobody checked, so build first; cargo no-ops when it is current.
if exist "c2e_build\Cargo.toml" (
  pushd c2e_build
  call :run cargo build --release
  popd
)
if exist "%EXE%" (
  call :note "   using the Rust builder: %EXE%"
) else (
  call :note "   [no Rust binary -- falling back to the PYTHON build.]"
  call :note "   [300 builds of django/sympy in Python is hours. Run]"
  call :note "   [run_rust.bat first if you want this to finish today.]"
)

call :say "=== 2b/4  clearing stale caches ==="
REM  The web cache is keyed on CORPUS CONTENT plus a builder version. Bumping
REM  the version is what makes a corrected build miss the pickle it used to
REM  write -- but the OLD files linger and cost disk, and a run that started
REM  before the bump may have written some. Clear them so this run cannot be
REM  reading anything a previous, differently-behaved builder produced.
if exist ".c2e_dict_*.pkl" del /q ".c2e_dict_*.pkl"
if exist ".c2e_rust*.bin" del /q ".c2e_rust*.bin"
if exist ".c2e_rust*.bin.fcache" del /q ".c2e_rust*.bin.fcache"
if exist ".c2e_rust*.bin.badparse.txt" del /q ".c2e_rust*.bin.badparse.txt"
call :note "   cleared; the first instance of each repo rebuilds"

call :say "=== 3/4  presence over SWE-bench Lite ==="
call :run python -u swe_presence.py --repos "%REPOS%" --limit %LIMIT% --exe "%EXE%" --hop 0.5 --adaptive %ADAPTIVE% --out logs/swe_presence.json

call :say "=== 4/4  done ==="

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%  and  logs\swe_presence.json
echo #
echo #  The four numbers at the bottom:
echo #    PRESENT    n/300  and what %% that is OF THE ONES WITH A TARGET
echo #    MISSED     n/300  retrieval failed  (how many from scope collapse)
echo #    NO-TARGET  n/300  insert-only patches, invisible by construction
echo #    ERROR      n/300  clone/checkout problems, not results
echo #
echo #  If PRESENT is high among instances that HAVE a target line, the
echo #  architecture transfers and the remaining work is ranking and
echo #  multi-hunk. If NO-TARGET is large, line-presence is the wrong
echo #  foundation for real bugs and it is better to know now.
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
