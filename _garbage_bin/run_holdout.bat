@echo off
REM ===========================================================================
REM  run_holdout.bat -- ARE WE FIXING BUG-FINDING, OR THESE TWENTY BUGS?
REM
REM  THE FIRST NUMBERS THIS PROJECT HAS PRODUCED WITHOUT THE ANSWER IN THE
REM  INPUT. Until now every case carried a `queries` field built by
REM  interpolating the TARGET'S OWN FUNCTION NAME into code-shaped templates:
REM
REM      qname : EsphomeFan.async_set_percentage
REM      q0    : "an async function async set percentage taking self: ..."
REM
REM  c2e_eval fed those to the vector and lexical rankers in EVERY --style. The
REM  body was one template per bug kind, carrying no per-case information, so
REM  after filtering the only surviving signal was the name. It is not a
REM  hypothetical, it is the answer in a costume -- and it is an input that
REM  cannot exist, because a user does not know the function's name.
REM
REM  plant_bugs no longer emits the field. c2e_eval ignores it if an old case
REM  file still has one, and says so. There is no flag to forget.
REM
REM  The second thing held out here is the WORDING. There used to be exactly
REM  one sentence per bug kind -- seven phrasings, every run, forever -- and
REM  make_plans.EFFECT_TERMS keys on substrings of those exact strings while
REM  llm_expand.py is a lookup table for the twenty they produce. Four wordings
REM  per kind now; index 0 is the original, so `--phrasing legacy` reproduces
REM  the old runs.
REM
REM    H1  seed 7,  legacy wording    the set everything was tuned on
REM    H2  seed 91, VARIED wording    held-out bugs AND held-out words
REM    H3  H2 + make_plans            does the planner survive new words
REM
REM  H1 -> H2 IS THE QUESTION. If it collapses, the fixes were for this
REM  project's twenty bugs. If it holds, they were for bug finding.
REM
REM  NO --graph-gate in BASE. Measured: identical config except that flag took
REM  the shelly case from rank 3 to LOST and did not rescue the file it exists
REM  for. A holdout run with a known-harmful flag on measures the flag, not
REM  generalisation.
REM
REM  CRLF endings, no `^` continuations.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\holdout.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "BASE=--model all-MiniLM-L6-v2 --device auto --skip-tests --stage2 0 --repo-index --style vague --max-files 2000 --func-keep 1500 --admit-top 50"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  holdout - log: %LOG%
echo ####################################################################

call :say "=== 1/8  regression suite ==="
call :run python -u c2e_test.py
if errorlevel 1 (
    call :note "!! tests failed - the numbers below would be meaningless."
    goto :done
)

call :say "=== 2/8  restoring the corpus ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .
call :run git -C %CORPUS% status --porcelain

REM ------------------------------------------------------------- TUNED SET
call :say "=== 3/8  planting the TUNED set (seed 7, legacy wording) ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases-tuned.json --seed 7 --phrasing legacy --force
if errorlevel 1 goto :done

call :say "=== 4/9  REAL HyDE for the tuned set - hypotheses invented "
call :say "         from each symptom, name and body both. Blindness is "
call :say "         provable: delete file/qname/line from the case file "
call :say "         and the output is byte-identical. --report shows, "
call :say "         per case, which words of the real name a guess "
call :say "         happened to contain. ==="
call :run python -u llm_hyde.py cases-tuned.json --style vague --out logs\hyde-tuned.json --report

call :say "=== H1/9  TUNED set, symptom only ==="
call :run python -u c2e_eval.py %CORPUS% cases-tuned.json %BASE% --explain --out logs\eval-H1-tuned.json

call :say "=== H1b/9 TUNED set + REAL HyDE - what an invented hypothesis "
call :say "          is worth, as opposed to the answer in a costume ==="
call :run python -u c2e_eval.py %CORPUS% cases-tuned.json %BASE% --hyde logs\hyde-tuned.json --explain --out logs\eval-H1b-tuned-hyde.json

call :run python -u plant_bugs.py %CORPUS% --revert

REM ----------------------------------------------------------- HOLDOUT SET
call :say "=== 5/8  planting the HELD-OUT set (seed 91, varied wording) ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases-holdout.json --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 6/8  llm_expand vs the holdout - EXPECTED TO MATCH NONE. It is "
call :say "         a lookup table for twenty exact sentences; zero is the "
call :say "         honest result and it belongs on the record. ==="
call :run python -u llm_expand.py cases-holdout.json --style vague --out logs\plans-holdout-llm.json

call :say "=== 7/8  make_plans vs the holdout - the rule engine's turn ==="
call :run python -u make_plans.py %CORPUS% cases-holdout.json --style vague --out logs\plans-holdout.json

call :say "=== 8/9  REAL HyDE for the HELD-OUT set - the table is written "
call :say "         for twenty exact complaints, so on new wording it "
call :say "         SHOULD cover fewer. Whatever it covers is a genuine "
call :say "         prediction: nobody has seen these symptoms. ==="
call :run python -u llm_hyde.py cases-holdout.json --style vague --out logs\hyde-holdout.json --report

call :say "=== H2/9  HELD-OUT bugs and HELD-OUT words - THE QUESTION ==="
call :run python -u c2e_eval.py %CORPUS% cases-holdout.json %BASE% --explain --out logs\eval-H2-holdout.json

call :say "=== H2b/9 holdout + REAL HyDE - does an invented hypothesis "
call :say "          survive wording nobody tuned on ==="
call :run python -u c2e_eval.py %CORPUS% cases-holdout.json %BASE% --hyde logs\hyde-holdout.json --explain --out logs\eval-H2b-holdout-hyde.json

call :say "=== H3/9  holdout + make_plans - does the planner survive new words ==="
call :run python -u c2e_eval.py %CORPUS% cases-holdout.json %BASE% --plans logs\plans-holdout.json --explain --out logs\eval-H3-holdout-plan.json

call :say "=== 8/8  side by side ==="
call :run python -u c2e_summary.py logs\eval-H1-tuned.json logs\eval-H1b-tuned-hyde.json logs\eval-H2-holdout.json logs\eval-H2b-holdout-hyde.json logs\eval-H3-holdout-plan.json

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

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
