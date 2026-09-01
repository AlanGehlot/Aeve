@echo off
REM ===========================================================================
REM  run_web.bat -- WHAT DOES THE WEB ACTUALLY GENERATE?
REM
REM  This prints ONE thing: the lines the token web composes from each of the
REM  twenty symptoms. No ranking, no recall@k, no comparison against the
REM  answer. Read the lines first and judge them yourself.
REM
REM  That order is deliberate. This project spent a week believing numbers
REM  produced by a harness that was feeding the answer into the query, and the
REM  leak survived because everyone read the recall table and nobody read the
REM  input. So: output first, metric second.
REM
REM  WHAT IT BUILDS
REM    corpus half   token co-occurrence within a unit, PMI-weighted.
REM                  Answers "what else is this about" -- expansion.
REM    bigram half   ORDERED adjacency in the rendered English. Co-occurrence
REM                  is a set and a line is a sequence, so generation needs
REM                  this and cannot use the first.
REM    english half  WordNet lemmas, kept ONLY if this repo speaks them.
REM                  Optional -- runs without nltk and says so.
REM
REM  WHAT IT THEN DOES
REM    symptom -> terms -> land on code tokens -> beam-search a line whose
REM    every word is drawn from this repo's own vocabulary, connected the way
REM    this repo connects it. Three lines per symptom, because betting on one
REM    shape is how the first run of this project lost its cases.
REM
REM  MEASURED ON A STAND-IN CORPUS (python stdlib, 343 files, 12,636 units):
REM    co-occurrence 1.3s, bigrams 0.3s, 103 MB.
REM  ha_core is ~10x that, so expect roughly 15s of graph building on top of
REM  the ~2 minutes build_index takes to render 15,831 files, and ~1 GB.
REM
REM  For nltk:  pip install nltk  then  python -c "import nltk;nltk.download('wordnet')"
REM  Without it the English half is empty and the run says so -- the corpus and
REM  bigram halves still work, and on the stand-in corpus they did 92% of the
REM  landing anyway.
REM
REM  CRLF endings, no `^` continuations.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\web.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  token web - generation only - log: %LOG%
echo ####################################################################

call :say "=== 1/3  restoring the corpus ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .

REM  The bugs are planted only so the twenty SYMPTOMS exist. The web never
REM  reads `file`, `qname` or `line` -- delete those keys and its output is
REM  byte-identical. Nothing below scores anything against the answer.
call :say "=== 2/3  planting 20 bugs (for their symptoms only) ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases-web.json --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 3/3  GENERATE - the only output that matters here ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-web.json --style vague --generate

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #
echo #  Read the `-^>` lines. The question is not whether they are correct
echo #  code -- they are not meant to be. It is whether they land in the
echo #  right NEIGHBOURHOOD of vocabulary, because that is all an
echo #  approximate match needs.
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
