@echo off
REM ===========================================================================
REM  run_improb.bat -- DID THE LINE GET GENERATED AT ALL?
REM
REM  Not ranking. Presence. The select run answered this already and the
REM  answer was no: 17 of 20 target lines were "not a candidate", meaning
REM  compose() could never emit them at ANY --top, because the line contains
REM  no token the English landed on. `except IndexError:` and `return False`
REM  have nothing for a word-overlap rule to hold onto.
REM
REM  This run builds the candidate set differently. It scopes by the component
REM  the user named -- which works: 19 of 20 target files were inside the
REM  scope -- and then ranks every line in that scope by how much it disagrees
REM  with the codebase. It never reads the symptom's words at all, so a
REM  symptom whose words never appear in the code cannot defeat it, and a line
REM  with zero identifiers becomes a candidate for the first time.
REM
REM  Same corpus, same seed, same 20 symptoms as run_select.bat, so the
REM  CAUGHT count is directly comparable.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\improb.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  token web - IMPROBABILITY ONLY - log: %LOG%
echo ####################################################################

call :say "=== 1/3  restoring the corpus ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% checkout -- .

call :say "=== 2/3  planting 20 bugs (same seed as run_select) ==="
call :run python -u plant_bugs.py %CORPUS% --n 20 --out cases-select.json --seed 91 --phrasing varied --force
if errorlevel 1 goto :done

call :say "=== 3/3  IMPROBABILITY ONLY - scope from the name, no query words ==="
call :run python -u c2e_web.py %CORPUS% --cases cases-select.json --style vague --improb --top 50 --score

:done
call :say "=== putting the corpus back ==="
call :run python -u plant_bugs.py %CORPUS% --revert
call :run git -C %CORPUS% status --porcelain

echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%
echo #  The only number that matters is the CAUGHT n/20 at the bottom.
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
