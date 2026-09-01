@echo off
REM ===========================================================================
REM  run_swe_insert.bat -- THE 77 THAT WERE NEVER SCORED
REM
REM  The full run came back 202 PRESENT / 21 MISSED / 77 NO-TARGET. That last
REM  bucket is a quarter of the benchmark and it was not a result: those
REM  instances were identified from the patch and SKIPPED. Their gold patch
REM  only ADDS lines, so there is no pre-image line to find, so line presence
REM  is undefined for them.
REM
REM  Undefined is not the same as unreachable. An insertion still lands INSIDE
REM  a function, that function exists in the pre-image, it is in the corpus,
REM  and it is the unit the shortlist stage actually ranks. So this run puts
REM  the 77 through the IDENTICAL pipeline and scores them at function level:
REM
REM    reachable    the function the insertion lands in was in the pool
REM    a real miss  it had an enclosing function and the pool missed it
REM    NO-FUNCTION  the patch adds a new top-level function or a module-level
REM                 block -- no enclosing function on either side. Genuinely
REM                 invisible, and a limit of the UNIT, not of retrieval.
REM
REM  HOW THE FUNCTION IS DECIDED -- no heuristic, and this matters, because the
REM  obvious version is wrong. Taking the function of the lines an insertion
REM  sits BETWEEN fails on two ordinary shapes: those neighbours are often
REM  blank (no function at all), and at the end of a body they disagree (the
REM  body above, the NEXT function below). Instead the patch's added lines are
REM  spliced back into the pre-image file and the same indentation walk the
REM  corpus is indexed with is run over the result. That is the definition of
REM  which function the code lands in, not an estimate of it.
REM
REM  WHAT IT COSTS
REM    - the repos are ALREADY cloned by run_swe.bat; this is checkouts only
REM    - 77 instances, one corpus build and one query each
REM    - caches are deliberately NOT cleared: the builder has not changed, and
REM      a warm cache is most of why this is a short run rather than a long one
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\swe_insert.log"
set "TEEPY=%CD%\c2e_tee.py"
set "REPOS=D:\swe_repos"
set "EXE=%CD%\c2e_build\target\release\c2e_build.exe"
REM  Same as the full run. Changing it would make the two incomparable.
set "ADAPTIVE=20"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  SWE-bench Lite - the INSERT-ONLY instances, at function level
echo #  clones -^> %REPOS%      log -^> %LOG%
echo ####################################################################

call :say "=== 1/4  the splice, checked against diffs git produced ==="
REM  RUN THE SELFTEST FIRST. The number this whole run produces depends on one
REM  piece of arithmetic -- where an insertion goes in the pre-image -- and the
REM  last time a parser here looked wrong it was the hand-written test patch
REM  that was misaligned. So the selftest builds a file, edits it, and asks
REM  `git diff` for the patch; nothing in it is typed by hand. It also checks
REM  the spliced file equals the patched file byte for byte, because every
REM  function name is read off that splice.
call :run python -u swe_insert_selftest.py
if errorlevel 1 (
  call :note "   [the splice is wrong -- STOP. Every number below would be]"
  call :note "   [read off a file that is not the patched file.]"
  goto :finish
)

call :say "=== 2/4  the corpus builder ==="
if exist "c2e_build\Cargo.toml" (
  pushd c2e_build
  call :run cargo build --release
  popd
)
if exist "%EXE%" (
  call :note "   using the Rust builder: %EXE%"
) else (
  call :note "   [no Rust binary -- falling back to the PYTHON build, hours]"
)

call :say "=== 3/4  the insert-only instances ==="
REM  --only-insert selects them from the PATCH, the same way check() decides
REM  the verdict -- not from the previous run's JSON, which could drift out of
REM  agreement with it. Expect it to report 77 of 300.
call :run python -u swe_presence.py --repos "%REPOS%" --only-insert --exe "%EXE%" --hop 0.5 --adaptive %ADAPTIVE% --out logs/swe_insert.json

call :say "=== 4/4  done ==="

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%  and  logs\swe_insert.json
echo #
echo #  The block at the bottom splits the insert-only bucket three ways.
echo #  The one that matters is the middle one -- an enclosing function the
echo #  pool did not have. Those are real misses that the line metric was
echo #  hiding. The NO-FUNCTION count is the honest floor: patches that add
echo #  a function cannot be found by retrieving one.
echo #
echo #  REACHABLE at the end is PRESENT + the reachable inserts, i.e. what
echo #  the architecture can actually put in front of a model. It is NOT
echo #  comparable to anyone's resolve rate -- presence is the ceiling, and
echo #  the shortlist and the fix are still unmeasured on this benchmark.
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
