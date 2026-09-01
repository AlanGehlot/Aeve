@echo off
REM ===========================================================================
REM  run_rust.bat -- IS THE RUST BUILD THE SAME CORPUS, AND HOW FAST?
REM
REM  Two questions, and the first one gates the second. A build that is 10x
REM  faster and subtly different is worse than no build at all: every table
REM  feeds the query path that scores 20/20 here and 48/48 on ansible, and a
REM  near-miss produces a corpus unlike the one those numbers were measured on
REM  with no exception, no warning, and nothing to notice for months.
REM
REM    STEP 3  verify_rust_build.py -- every table, Python vs Rust, key by key.
REM            ALL TABLES MATCH or the rest of this run means nothing.
REM    STEP 4  the same 20 planted bugs, scored through BOTH builds, with the
REM            per-case rank and pool size side by side. `PRESENT ANYWHERE`
REM            must read 20/20 for both, and `agree on presence` must be 20/20.
REM
REM  READING THE LATENCY
REM
REM    BUILD is the number this port is about: Python ~198s cold on ha_core,
REM    Rust is what we are measuring. Both are one-time per corpus and cached.
REM
REM    QUERY is NOT a Rust speedup. Whichever build runs first pays NLTK's
REM    one-time WordNet load -- ~3.6s, once per process, measured -- and the
REM    second one inherits it. Python runs first here, so it absorbs that cost
REM    and Rust looks ~10x faster at query time. It is not. Per-case query time
REM    after the first case is ~0.03s scope+land plus compose, identically for
REM    both, because the query path is the SAME CODE reading the same dicts.
REM
REM  THREADS
REM
REM    The builder defaults to CORES MINUS ONE, floored at 1 and capped at 6.
REM    This runs on a laptop next to an editor, a build and the agent that
REM    called it -- taking all four cores on a four-core machine means the rest
REM    of the system fights the indexer for every one of them. Past ~6 the
REM    serial aggregation is the bottleneck anyway.
REM
REM    Override with THREADS below (0 = use every core, for a dedicated box).
REM    Step 3 is run at several counts because parallelism that changes the
REM    RESULT is the failure that matters, not parallelism that is merely slow.
REM
REM  If step 3 says a table differs, stop: the name it prints is the bug, and
REM  step 4's numbers are measuring a corpus we did not mean to build.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\rust.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "CASES=cases-select.json"
set "EXE=%CD%\c2e_build\target\release\c2e_build.exe"
REM  empty = cores-1 (the default). Set a number to pin it; 0 = every core.
set "THREADS="
set "THREADFLAG="
if not "%THREADS%"=="" set "THREADFLAG=--threads %THREADS%"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  RUST CORPUS BUILD - equivalence first, then latency
echo #  log: %LOG%
echo ####################################################################

call :say "=== 1/5  building the Rust binary (first run fetches 103 crates) ==="
REM  `pushd` into a directory that does not exist SUCCEEDS AT THE BAT LEVEL --
REM  it prints "The system cannot find the path specified" and leaves you in
REM  the current directory, so `cargo build` then ran in D:\Aeve and failed
REM  with "could not find Cargo.toml", which reads like a cargo problem and is
REM  not one. Check for the file first and say what is actually missing.
if not exist "c2e_build\Cargo.toml" (
  call :note "   [D:\Aeve\c2e_build\Cargo.toml is missing.]"
  call :note "   [The crate is four .rs files plus Cargo.toml; if you have]"
  call :note "   [c2e_build.tar.gz instead, unpack it here first:]"
  call :note "   [    tar -xzf c2e_build.tar.gz]"
  goto :finish
)
pushd c2e_build || goto :finish
call :run cargo build --release
popd
if not exist "%EXE%" (
  call :note "   [%EXE% was not produced.]"
  call :note "   [ - is cargo on PATH?  `cargo --version`]"
  call :note "   [ - the first build fetches 103 crates and needs network]"
  goto :finish
)
call :note "   built %EXE%"

call :say "=== 2/5  planting the same 20 bugs (seed 91, as every earlier run) ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .
call :run python -u plant_bugs.py %CORPUS% --n 20 --out %CASES% --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 3/5  EQUIVALENCE - every table, Python vs Rust ==="
call :run python -u verify_rust_build.py %CORPUS% --exe "%EXE%" %THREADFLAG%
if errorlevel 1 (
  call :note "   [TABLES DIFFER -- step 4 below is measuring the wrong corpus.]"
  call :note "   [Send me the table name it printed; that is the bug.]"
)

call :say "=== 3b/5  the SAME check at 1 and 4 threads ==="
call :note "   Parallelism that changes the RESULT is the failure that matters."
call :note "   All three of these must say ALL TABLES MATCH."
call :run python -u verify_rust_build.py %CORPUS% --exe "%EXE%" --threads 1
call :run python -u verify_rust_build.py %CORPUS% --exe "%EXE%" --threads 4

call :say "=== 4/5  20/20 THROUGH BOTH BUILDS, with per-case rank and latency ==="
call :run python -u c2e_rustload.py --eval %CORPUS% --cases %CASES% --style vague --exe "%EXE%" --hop 0.5

call :say "=== 5/5  tokeniser and declared_in selftests (belt and braces) ==="
REM  NOT through :run -- that tees stdout into the log, which would swallow the
REM  redirect and write a 60MB JSON dump into rust.log.
"%EXE%" --selftest %CORPUS% > logs\tok.jsonl 2>> "%LOG%"
"%EXE%" --selftest-decl %CORPUS% > logs\decl.jsonl 2>> "%LOG%"
call :note "   wrote logs\tok.jsonl and logs\decl.jsonl (diffed by verify above)"

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  The three lines that matter:
echo #    ALL TABLES MATCH              (step 3 -- gates everything else)
echo #    PRESENT ANYWHERE  python n/20  rust n/20     both must be 20/20
echo #    BUILD  python Xs  rust Ys  Zx               the actual answer
echo #
echo #  Ignore the QUERY line as a Rust result: it is NLTK's one-time
echo #  WordNet load landing in whichever build runs first.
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
