@echo off
REM ===========================================================================
REM  run_sense.bat -- does the SENSE SPACE carry information, or is it
REM                   decoration? Run on the 20 L2D bugs, which already have
REM                   cases, symptoms, intents, terms and dirs.
REM
REM  THE LAYER: one space that the REPORT and the CODE are both projected
REM  into -- WordNet senses (s:), tree-sitter captures from highlights.scm
REM  (c:), and repo words WordNet does not know (r:) -- plus a linkage map
REM  that gives each function the identifiers of what it CALLS at half
REM  weight and its class and module at a quarter. See
REM  Aeve_web\DESIGN_sense_space.md.
REM
REM  IT IS ONE SCALAR. `sense_sim` joins lexical, name_sim and n_paths_ratio,
REM  and the tuner weighs it like anything else. Nothing else changed.
REM
REM  READ STEP 2 FIRST. If sense ALONE cannot beat random on the corpus, the
REM  tuned numbers below are noise dressed up.
REM
REM  20 cases is a SMOKE TEST, not a measurement -- 14 train / 6 test, so a
REM  single case is 17% of TEST. It tells you whether to spend the hours on a
REM  SWE-bench rebuild, and nothing more.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "R=%CD%\Aeve_web\rank"
set "L=%R%\l2d"
set "LOG=%CD%\logs\sense.log"
if not exist logs mkdir logs
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  THE SENSE SPACE  --  ablation on 20 L2D bugs
echo #  log -^> %LOG%
echo ####################################################################

call :say "=== 1/4  selftest ==="
call :run python -u "%R%\selftest.py"
if errorlevel 1 goto :finish

call :say "=== 2/4  sense ALONE -- can it beat random with no other layer ==="
REM  Ranks every function in D:/L2D by sense similarity only. Read the median
REM  against the corpus size. The buried cases are the diagnosis: a report
REM  that says "it hangs" names nothing the code names, and no meaning layer
REM  fixes that -- it is what the structural layer is for.
call :run python -u "%R%\sense_probe.py" --cases "%L%\cases.json" --symptoms "%L%\symptoms.json" --intents "%L%\intents.json" --terms "%L%\terms.json" --root "D:\L2D" --out "%L%\sense_probe.json"

call :say "=== 3/4  build the cache WITH sense_sim ==="
call :run python -u "%R%\features.py" --cases "%L%\cases.json" --symptoms "%L%\symptoms.json" --intents "%L%\intents.json" --terms "%L%\terms.json" --dirs-file "%L%\dirs.json" --root "D:\L2D" --split-at 14 --max-cands 300 --out "%L%\sense.npz"
if errorlevel 1 goto :finish

call :say "=== 4/4  every layer, ablated, on ONE cache ==="
REM  One row per configuration: all layers, then each layer REMOVED, then
REM  each layer ALONE. Same candidates, same alignment, same everything --
REM  only the basis columns change, so nothing is confounded by a rebuild.
REM
REM  `minus X` equal to ALL LAYERS is the kill signal for X.
REM  `X ONLY` strong is the argument for making X a cheap first stage.
REM  `X ONLY` weak but `minus X` bad means X only works in combination, and
REM  a cascade would throw away exactly the interaction doing the work.
call :run python -u "%R%\ablate.py" "%L%\sense.npz" --group coarse --gate none --restarts 6 --patience 6 --cut 10 --out "%L%\ablation.json"

:finish

call :say "=== 2/4  sense ALONE -- can it beat random with no other layer ==="
REM  Ranks every function in D:/L2D by sense similarity only. Read the median
REM  against the corpus size. The buried cases are the diagnosis: a report
REM  that says "it hangs" names nothing the code names, and no meaning layer
REM  fixes that -- it is what the structural layer is for.
call :run python -u "%R%\sense_probe.py" --cases "%L%\cases.json" --symptoms "%L%\symptoms.json" --intents "%L%\intents.json" --terms "%L%\terms.json" --root "D:\L2D" --out "%L%\sense_probe.json"

call :say "=== 3/4  build the cache WITH sense_sim ==="
call :run python -u "%R%\features.py" --cases "%L%\cases.json" --symptoms "%L%\symptoms.json" --intents "%L%\intents.json" --terms "%L%\terms.json" --dirs-file "%L%\dirs.json" --root "D:\L2D" --split-at 14 --max-cands 300 --out "%L%\sense.npz"
if errorlevel 1 goto :finish

call :say "=== 4/5  tuned WITH the sense layer ==="
call :run python -u "%R%\autotune.py" "%L%\sense.npz" --group coarse --gate none --folds 4 --restarts 12 --patience 25 --max-restarts 400 --cut 10 --out "%L%\w_sense.json" --report "%L%\gap_sense.json"

call :say "=== 5/5  the SAME cache with the layer held at zero ==="
REM  --zero is why this is a fair comparison: identical candidates, identical
REM  alignment, identical everything, one weight forced to 0. A rebuild would
REM  confound the layer with whatever else moved.
call :run python -u "%R%\autotune.py" "%L%\sense.npz" --group coarse --gate none --folds 4 --restarts 12 --patience 25 --max-restarts 400 --cut 10 --zero sense_sim --out "%L%\w_nosense.json" --report "%L%\gap_nosense.json"

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me: %LOG%
echo #
echo #  HOW TO READ IT
echo #    step 2  median rank of sense ALONE vs the corpus size. Far below
echo #            half means the layer carries information by itself.
echo #    step 4  read the TEST columns, never TRAIN. TRAIN always improves
echo #            when you add a parameter -- that is what fitting is.
echo #    6 TEST cases means one case is 17 points. If the two runs differ
echo #    by less than that, you have learned nothing except that it did no
echo #    harm, and the answer needs the 240-case SWE cache rebuilt with
echo #    --sense to be worth anything.
echo ####################################################################
endlocal
pause
exit /b

:say
echo.>> "%LOG%"
echo %~1
echo %~1 >> "%LOG%"
exit /b

:run
python -u "%CD%\c2e_tee.py" "%LOG%" -- %*
if errorlevel 1 exit /b 1
exit /b 0
