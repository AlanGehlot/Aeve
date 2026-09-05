@echo off
REM ===========================================================================
REM  run_l2d.bat -- the whole rank/ pipeline on 20 bugs injected into D:/L2D
REM
REM  WHY L2D AND NOT ha_core: on Home Assistant the tuner kept converging on
REM  fname=10.0 with every structural weight at zero, because the model has
REM  memorised HA's public API and can simply guess `async_setup_entry`. L2D is
REM  private. The model has never seen it, cannot guess the names, and the
REM  structural layers have to carry the result or there is no result. That is
REM  the test that decides whether this architecture is worth more work.
REM
REM  THE 20 BUGS ARE LIVE IN D:/L2D RIGHT NOW. Single-token mutations -- a
REM  comparison flipped, a boundary moved, a boolean inverted -- in 14 files.
REM  D:/L2D has NO .git, so revert_l2d_bugs.py is the only way back and it is
REM  hash-guarded. Run it when you are done:
REM
REM      python Aeve_web\rank\l2d\revert_l2d_bugs.py --check
REM      python Aeve_web\rank\l2d\revert_l2d_bugs.py
REM
REM  BEFORE THIS RUNS you need intents.json. Paste PROMPT_l2d_20.md into the
REM  fast model, save the reply as l2d\replies.json, and this script validates
REM  it. If the model returns stubs, step 2 REFUSES and nothing downstream runs.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "R=%CD%\Aeve_web\rank"
set "L=%R%\l2d"
set "LOG=%CD%\logs\l2d.log"
if not exist logs mkdir logs
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  rank/ on D:/L2D  --  20 injected bugs, blind symptoms
echo #  log -^> %LOG%
echo ####################################################################

call :say "=== 1/4  selftest (every layer) ==="
call :run python -u "%R%\selftest.py"
if errorlevel 1 (
  call :note "   [a layer is broken -- nothing below this means anything. STOP.]"
  goto :finish
)

call :say "=== 2/4  validate the model's flows ==="
if not exist "%L%\replies.json" (
  call :note "   [%L%\replies.json is missing.]"
  call :note "   [Paste %L%\PROMPT_l2d_20.md into the fast model, save the]"
  call :note "   [reply as replies.json in that folder, then re-run this bat.]"
  goto :finish
)
call :run python -u "%R%\regen_intents.py" --validate-only "%L%\replies.json" --cases "%L%\cases.json" --out "%L%\intents.json"
if errorlevel 1 (
  call :note "   [the flows were rejected -- read the reason above. Nothing was]"
  call :note "   [written. A stub or a degenerate batch stops here ON PURPOSE:]"
  call :note "   [that is exactly what silently produced 345 identical intents.]"
  goto :finish
)

call :say "=== 3/4  PHASE 1 (line generation) + PHASE 2 (alignment) -> npz ==="
REM  PHASE 1 RUNS HERE. It is not skipped and it is not a single stage -- it is
REM  the same chain c2e_web.py --select runs in run_func.bat, driven from
REM  web_locator.candidate_functions:
REM
REM     1  PROJECT DICTIONARY   Web().build over every file. Cached on the
REM                            CONTENT signature of the corpus -- injecting the
REM                            20 bugs invalidated it, so this run rebuilds and
REM                            the first case is slow.
REM     2  ENGLISH SPLIT        english_words(symptom), plain on purpose.
REM     3  SCOPE                the model's --dirs pick is the gate. scope_of
REM                            (first path-matching word of the complaint) is
REM                            the fallback when no pick is supplied.
REM     4  THE SWAP (the seam)  web.land_english -- english -> WordNet and
REM                            morphology -> kept only if THIS repo speaks it
REM                            -> the identifiers the repo builds from them.
REM     5  GENERATION           web.compose(run=8) -- the real lines.
REM     6  COLLAPSE             lines -> enclosing function.
REM
REM  The per-case funnel prints as terms/scope/lines/pool. Everything the rank
REM  stack does is PHASE 2 and starts from that pool -- a case whose target is
REM  missing from `pool` is a phase 1 failure and no weight below fixes it.
REM
REM  PHASE 1 TAKES THREE INPUTS FROM THE FAST MODEL, NOT ONE:
REM    --intents     the flow structure + possible_names   (replies.json)
REM    --terms       the query expansion                   (l2d\terms.json)
REM    --dirs-file   the directory judgement               (l2d\dirs.json)
REM  Only the first was wired up before, which left scope_of guessing the
REM  component from whichever English word of the complaint happened to sit in
REM  a path -- loop, index, keyword, block, model, provider -- and 13 of 20
REM  targets were gone before ranking ran.
REM
REM  terms.json and dirs.json are HAND-WRITTEN STAND-INS for the model, and
REM  they were written from the symptom text and the file and folder NAMES of
REM  D:/L2D only. No file in L2D was opened to write them, and neither was
REM  cases.json. Replace them with real model output when the prompt is
REM  extended; the format is in the README.
REM
REM  --root-prefix strips nothing here: cases.json already holds repo-relative
REM  paths. --split-at 14 puts 14 cases in TRAIN and 6 in TEST.
REM  NO --oracle: a case whose target retrieval never returns counts as a miss.
call :run python -u "%R%\features.py" --cases "%L%\cases.json" --symptoms "%L%\symptoms.json" --intents "%L%\intents.json" --terms "%L%\terms.json" --dirs-file "%L%\dirs.json" --root "D:\L2D" --split-at 14 --max-cands 300 --out "%L%\l2d.npz"
if errorlevel 1 goto :finish

call :say "=== 4/4  autotune ==="
REM  20 cases is FAR too few to trust a tuned number -- Hit@10 moves in steps of
REM  5 percentage points and the search has more freedom than the data. Read
REM  this run for the CEILING and the PARETO block, not for the headline.
call :run python -u "%R%\autotune.py" "%L%\l2d.npz" --group auto --gate auto --folds 4 --restarts 6 --patience 10 --cut 10 --out "%L%\weights.json" --report "%L%\gap.json"

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%   and  %L%\gap.json
echo #
echo #  READ IT IN THIS ORDER:
echo #    1. CEILING     -- how many of the 20 retrieval even found. Every
echo #                      case above that line is a retrieval problem and
echo #                      no weight fixes it.
echo #    2. PARETO      -- of the ones it found, how many are beaten on
echo #                      structure AND lexical AND name at once. Those
echo #                      cannot be fixed by moving the layer dials either.
echo #    3. GATE        -- whether conf*name + (1-conf)*structure beat
echo #                      weighting the layers side by side.
echo #    4. Hit@k       -- last, and with 20 cases treat it as a smoke
echo #                      test, not a measurement.
echo #
echo #  WHEN FINISHED, PUT L2D BACK:
echo #      python Aeve_web\rank\l2d\revert_l2d_bugs.py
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
