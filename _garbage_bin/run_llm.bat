@echo off
REM ===========================================================================
REM  run_llm.bat -- ONE model call per case, over NAMES, not lines.
REM
REM  The candidate list is ~4,300 lines (~55,000 tokens) -- the wrong thing to
REM  send. The same scope holds ~1,600 distinct identifiers (~7,700 tokens),
REM  and that is where the discrimination is: 263 of them occur on exactly ONE
REM  line, so naming one names the line.
REM
REM  The model never sees the source. It sees the complaint and the vocabulary,
REM  and whatever it replies is intersected with the real scope vocabulary
REM  before it is allowed to matter. It RE-WEIGHTS: no line is admitted or
REM  removed, so presence cannot fall. A missing or wrong reply leaves the run
REM  exactly as it is today.
REM
REM  Step 3 uses jina-code from D:\Aeve\models. If sentence-transformers
REM  is not installed the step says so and stops cleanly; steps 4 and 5
REM  still run, 5 simply without a reply file.
REM
REM  Steps 4 and 5 are the comparison: same corpus, same cases, same seed, with
REM  and without the model.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\llm.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "CASES=cases-select.json"
set "MODEL=D:\Aeve\models\jina-code"
if exist "%LOG%" del "%LOG%"

call :say "=== 1/5  restoring and planting 20 bugs (seed 91) ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .
call :run python -u plant_bugs.py %CORPUS% --n 20 --out %CASES% --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 2/5  DUMP the name lists (this is what the model would see) ==="
call :run python -u c2e_llm.py dump %CORPUS% --cases %CASES% --out logs/names

call :say "=== 3/5  JINA ONLY - embed the report, embed the names, rank ==="
call :say "        No generative model. jina-code is a bi-encoder: there is no"
call :say "        prompt to give it, only text to compare."
call :run python -u c2e_llm.py embed %CORPUS% --cases %CASES% --out logs/names --model "%MODEL%" --keep 25

call :say "=== 4/5  BASELINE - no model ==="
call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5

call :say "=== 5/5  WITH the model's names re-weighted ==="
if exist logs\names.reply.json (
  call :run python -u c2e_web.py %CORPUS% --cases %CASES% --style vague --select --top 50 --run 8 --score --hop 0.5 --llm logs/names.reply.json
) else (
  call :note "   no logs\names.reply.json yet -- run step 3, or paste me names.log"
)

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #  and if ollama was absent:  logs\names.log
echo #
echo #  Compare PRESENT and PRINTED between steps 4 and 5. PRESENT must
echo #  not move -- the model only re-weights. PRINTED is the test.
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
