@echo off
REM ---------------------------------------------------------------------------
REM  Where does the ACTUAL buggy function rank?
REM
REM  Ground truth for this run:
REM     volumio/media_player.py :: Volumio.shuffle
REM     return self._state.get("repeat", False)      <- should be "random"
REM
REM  Its English rendering is:
REM     a function shuffle taking self:
REM       its purpose: Boolean if shuffle is enabled.
REM       return call self dot state dot get with the text "repeat", FALSE
REM
REM  So the HyDE below is rewritten to match THAT shape — a getter doing a
REM  state-dict lookup — instead of the setter-heavy text used in the first
REM  run, which described `async_set_shuffle` and matched setters.
REM
REM  This re-run is nearly free: the per-chunk vector cache already holds every
REM  chunk from the last run, so only the one query embed is recomputed.
REM ---------------------------------------------------------------------------
setlocal

set "AEVE=D:\Aeve"
set "REPO=D:\ha_core"
set "MODEL=all-MiniLM-L6-v2"
set "OUT=%AEVE%\logs\c2e-find.txt"

set "SYMPTOM=The shuffle button on my music player doesn't do anything. When I enable shuffle it acts like repeat is on instead."

set "QUERY=a function shuffle taking self: its purpose: Boolean if shuffle is enabled. return call self dot state dot get with the text random, FALSE. a function repeat taking self: return call self dot state dot get with the text repeat, FALSE. media player shuffle property reads the wrong state key."

cd /d "%AEVE%"
if exist "%AEVE%\.venv\Scripts\activate.bat" call "%AEVE%\.venv\Scripts\activate.bat"

set "C2E_QUERY=%QUERY%"
set "C2E_SYMPTOM=%SYMPTOM%"
set "C2E_REPO=%REPO%"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "python -u code2english.py $env:C2E_REPO --model %MODEL% --top 15 --compare --max-files 400 --anchor shuffle --anchor media_player --find shuffle --symptom $env:C2E_SYMPTOM --query $env:C2E_QUERY 2>&1 | Tee-Object -FilePath '%OUT%'"

echo.
echo  saved to %OUT%
echo.
echo  The line that matters is the "rank of 'shuffle'" block: if Volumio.shuffle
echo  shows ABSENT, the GATE dropped it and no ranking could have found it.
echo  If it shows a number, that number is the actual recall result.
endlocal
pause
