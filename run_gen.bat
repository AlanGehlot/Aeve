@echo off
setlocal
REM ===================================================================
REM  run_gen -- the project dictionary, run BACKWARDS.
REM
REM  Nothing here ranks anything. It makes the representation SPEAK, so
REM  you can read what it thinks and disagree with it. A ranking score
REM  is one number and one number cannot be argued with.
REM
REM  Edit ROOT if you are pointing at a different repo.
REM ===================================================================
set R=%~dp0Aeve_web\rank
set L=%R%\l2d
set ROOT=D:\L2D
set LOG=%~dp0logs\gen.log
if not exist "%~dp0logs" mkdir "%~dp0logs"
if exist "%LOG%" del "%LOG%"

echo.
echo === 1/4  DESCRIBE -- what does the space think one function means?
call :run python -u "%R%\sense_gen.py" --root "%ROOT%" --describe "ludo/dice.py::roll" --gloss

echo.
echo === 2/4  SAY -- speak a bug report back in the REPO's own words
call :run python -u "%R%\sense_gen.py" --root "%ROOT%" --say "the streak counter never resets after a penalty"

echo.
echo === 3/4  ROUNDTRIP -- can a function be found from its OWN description?
REM  THE ONE THAT MEANS SOMETHING. No human, no labels: the query is
REM  generated from the function's own bag. A perfect space ranks every
REM  function first. Whatever it misses, the REPRESENTATION lost -- and no
REM  ranking weight reaches a thing the representation never kept.
call :run python -u "%R%\sense_gen.py" --root "%ROOT%" --roundtrip --cases "%L%\cases.json" --out "%L%\roundtrip.json"

echo.
echo === 4/4  ROUNDTRIP over the WHOLE repo, no cases file needed
call :run python -u "%R%\sense_gen.py" --root "%ROOT%" --roundtrip --out "%L%\roundtrip_all.json"

echo.
echo ####################################################################
echo #  DONE.  Send me: %LOG%
echo #
echo #  HOW TO READ IT
echo #    step 1-2  read the words. Junk senses are visible here and
echo #              nowhere else -- if `pos` speaks as "polonium" or
echo #              "United States Post Office", that axis is noise in
echo #              every score it ever contributed to.
echo #    step 3-4  roundtrip near 100%% means the bag DESCRIBES the
echo #              function, so a low score against a real bug report is
echo #              the report/code vocabulary gap, not the space.
echo #              Roundtrip LOW means the space lost the function and
echo #              tuning weights is pointless until that is fixed.
echo ####################################################################
type "%LOG%"
endlocal
pause
exit /b 0

:run
echo. >> "%LOG%"
echo ---------------------------------------------------------------- >> "%LOG%"
echo %* >> "%LOG%"
echo ---------------------------------------------------------------- >> "%LOG%"
%* >> "%LOG%" 2>&1
if errorlevel 1 (
  echo   FAILED: %*
  echo   FAILED >> "%LOG%"
)
exit /b 0
