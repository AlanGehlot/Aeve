@echo off
REM ===========================================================================
REM  run_select.bat -- WHAT THE WEB SELECTS, ON ha_core.
REM
REM  This prints ONE thing: the runs of REAL SOURCE the query selected, with
REM  their real file and line. No ranking, no recall@k, no comparison against
REM  the answer. Read the lines and judge them yourself.
REM
REM  WHAT CHANGED SINCE run_web.bat
REM
REM  run_web.bat used --generate, which COMPOSED a line by walking a
REM  corpus-wide bigram table. Measured on the stand-in corpus: it produced
REM  "self = self = self = self", a sequence that occurs in no file, and
REM  scored 0/20. Every pair in such a chain is real and the chain is not.
REM
REM  --select stores LINES AS SEQUENCES instead, seeds on a wanted token,
REM  reads the line it sits in word by word, and keeps extending into the
REM  following lines while they still carry NEW wanted words -- abandoning the
REM  moment they stop. Nothing is composed, so nothing impossible can come
REM  out; the worst case is the wrong real line. Same measurement: 0/20 -> 10/20.
REM
REM  THE QUERY
REM    intent : programming terms the EFFECT implies (c2e_web.INTENT), keyed on
REM             the phrases plant_bugs actually emits.
REM    nouns  : the user words, KEPT ONLY IF ha_core CONTAINS THEM. `netatmo`
REM             survives, `heater` does not unless somebody typed it.
REM    wordnet: each of those bridged outward, filtered back to this corpus.
REM  The printout shows kept and dropped nouns per case so the expansion is
REM  auditable rather than believed.
REM
REM  BLIND. The web never reads `file`, `qname` or `line` -- delete those keys
REM  from the case file and the output is byte-identical. The bugs are planted
REM  only so that twenty SYMPTOMS exist.
REM
REM  CRLF endings, no ^ continuations.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\select.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  token web - SELECTION ONLY - log: %LOG%
echo ####################################################################

call :say "=== 1/3  restoring the corpus ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .

call :say "=== 2/3  planting 20 bugs (for their symptoms only) ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases-select.json --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 3/4  SELECT - the only output that matters here ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-select.json --style vague --select --top 50 --run 8 --score

call :say "=== 4/4  TRACE - every stage, held against the target line. ==="
call :say "         [0] is the dictionary right   [2] did the seam bridge"
call :say "         [4] did anything reach the buggy line at all"
call :run python -u c2e_web.py %CORPUS% --cases cases-select.json --style vague --trace 999

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  Read the `---` lines. Every one is a real location you can open.
echo #  The question is whether the right NEIGHBOURHOOD shows up, not
echo #  whether the top line is the bug.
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
