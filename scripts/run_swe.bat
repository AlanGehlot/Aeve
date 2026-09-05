@echo off
REM ===========================================================================
REM  run_swe.bat -- the whole pipeline on SWE-bench Lite, 300 real bugs.
REM
REM  WHAT MAKES THIS DIFFERENT FROM run_l2d.bat
REM
REM  Every instance is its own repository AT ITS OWN COMMIT -- Django appears
REM  a hundred times at a hundred commits -- and phase 1's first stage is a
REM  dictionary over the whole corpus. So this is ONE DICTIONARY BUILD PER
REM  COMMIT, and it takes hours, not minutes.
REM
REM  It is RESUMABLE. Each (repo, commit) group writes its own shard under
REM  swe\shards\, a finished shard is never rebuilt, and the merge at the end
REM  is exact -- verified against a single-process run, identical ranks under
REM  twelve random weight vectors. Close the window whenever you like and run
REM  it again; delete a shard to redo just that group.
REM
REM  SMOKE FIRST. `run_swe.bat smoke` does flask only (3 instances, minutes)
REM  and proves the whole chain before you commit a night to it.
REM
REM  ARGUMENTS
REM      run_swe.bat            everything
REM      run_swe.bat smoke      pallets/flask only
REM      run_swe.bat merge      merge existing shards and tune, no retrieval
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "R=%CD%\Aeve_web\rank"
set "S=%R%\swe"
set "REPOS=%CD%\swe_repos"
set "DATASET=D:\SWE-bench-main\swe_lite_tests.json"
set "FLOWS=%CD%\swe_lite_intents.json"
set "LOG=%CD%\logs\swe.log"
if not exist logs mkdir logs
if exist "%LOG%" del "%LOG%"

set "ONLY="
set "SKIPWORK="
if /I "%~1"=="smoke" set "ONLY=--repo pallets/flask"
if /I "%~1"=="merge" set "SKIPWORK=--merge-only"

echo ####################################################################
echo #  SWE-bench Lite  --  300 real bugs, real repositories, real issues
echo #  log -^> %LOG%
echo ####################################################################

call :say "=== 1/5  selftest (every layer) ==="
call :run python -u "%R%\selftest.py"
if errorlevel 1 (
  call :note "   [a layer is broken -- nothing below this means anything. STOP.]"
  goto :finish
)

call :say "=== 2/5  cases + symptoms + intents from the gold patches ==="
REM  The target is the function the maintainer's patch had to change, read off
REM  the pre-image. Insert-only patches are handled by splicing the added lines
REM  back in and walking the indentation -- that is where the code LANDS, not an
REM  estimate. Instances whose patch touches several functions are DROPPED: they
REM  have no single right answer at rank 1 and keeping the first would score the
REM  others as failures.
REM
REM  It also re-keys the flow file. swe_lite_intents.json was merged from 15
REM  batches that each number themselves 0..19, so `id` repeats fifteen times;
REM  the join has to go through instance_id or a Django flow gets paired with a
REM  SymPy bug. Read swe\flow_audit.txt when this finishes -- part of that file
REM  is generator filler (f0/f1/f2, "path 1"), and cases built on filler measure
REM  the lexical layer with a constant bolted to the side.
if not exist "%S%\cases.json" (
  call :run python -u "%S%\swe_prep.py" --dataset "%DATASET%" --repos "%REPOS%" --intents "%FLOWS%" --out-dir "%S%"
  if errorlevel 1 goto :finish
) else (
  call :note "   [swe\cases.json exists -- delete it to rebuild]"
)

call :say "=== 3/5  the other two phase 1 inputs: terms and dirs ==="
REM  A SWE issue usually contains the traceback or the module path outright, so
REM  unlike L2D these can be read straight out of the report. Evidence order:
REM  a real repository path in the text, then a dotted module, then word overlap
REM  with the directory names. Gated at the depth-2 ancestor: measured against
REM  the directory each gold patch touches, the precise directory lost the
REM  target 44 times out of 300 and its ancestor loses it 27. A case with NO
REM  directory gets NO GATE -- the whole repository -- because an empty gate
REM  must never mean an empty search.
REM  BOTH files are checked. They are written together and consumed together,
REM  so guarding on only one lets a half-deleted pair through: dirs.json there
REM  and terms.json gone means the run silently loses its query expansion, and
REM  nothing downstream says so.
set "NEEDIO="
if not exist "%S%\dirs.json"  set "NEEDIO=1"
if not exist "%S%\terms.json" set "NEEDIO=1"
if defined NEEDIO (
  call :run python -u "%S%\swe_terms_dirs.py" --cases "%S%\cases.json" --symptoms "%S%\symptoms.json" --repos "%REPOS%" --out-dir "%S%" --prompts "%S%\prompts"
  if errorlevel 1 goto :finish
) else (
  call :note "   [dirs.json and terms.json exist -- delete BOTH to rebuild]"
)

call :say "=== 4/5  retrieval + alignment, one shard per commit ==="
REM  THIS IS THE LONG ONE. Interrupt it freely; it resumes.
REM
REM  THE CAPS ARE MEASURED, NOT GUESSED. On the first full run, of 241 cases:
REM      159 present, 34 lost with a FULL pool, 25 lost to the gate,
REM       23 lost to the seam
REM  and the top-300 cut then threw away 44 targets retrieval had already
REM  found, dropping the ceiling from 66%% to 47.7%%. So --max-cands is 900 and
REM  --max-funcs is 3000. Rerun swe_ceiling.py after this to see what moved.
call :run python -u "%S%\swe_run.py" --dir "%S%" --repos "%REPOS%" --out "%S%\swe.npz" --max-cands 900 --max-funcs 3000 %ONLY% %SKIPWORK%
if errorlevel 1 goto :finish

call :say "=== 5/5  autotune ==="
REM  300 cases is enough for a tuned number to mean something -- unlike the 20
REM  on L2D -- but the split still decides whether it does. It is a hash of
REM  instance_id, so TRAIN and TEST are mixed across repositories: "the first
REM  80%%" would put whole projects on one side and measure cross-project
REM  transfer, which is a harder and different question.
REM
REM  ONE weight vector is fitted for ALL cases -- never per case, which would
REM  be fitting to the answer. --patience 10 makes --restarts a FLOOR: it keeps
REM  restarting from new random points and stops only when ten in a row fail to
REM  beat the best, so the search ends because it converged, not because a
REM  budget ran out. It prints CONVERGED and the restart it stopped at.
call :run python -u "%R%\autotune.py" "%S%\swe.npz" --group auto --gate auto --folds 5 --restarts 8 --patience 10 --cut 10 --out "%S%\weights.json" --report "%S%\gap.json"

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%  and  %S%\gap.json
echo #
echo #  READ IT IN THIS ORDER:
echo #    1. flow_audit.txt  -- how much of the flow file is a real model
echo #                          answer and how much is generator filler.
echo #    2. PRESENT (capped) -- the CEILING. Phase 1 either returned the
echo #                          target or it did not; no weight recovers it.
echo #    3. PARETO          -- of those it found, how many are beaten on
echo #                          structure AND lexical AND name at once.
echo #    4. Hit@k           -- last, and TEST only.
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
python -u "%CD%\c2e_tee.py" "%LOG%" -- %*
if errorlevel 1 exit /b 1
exit /b 0
