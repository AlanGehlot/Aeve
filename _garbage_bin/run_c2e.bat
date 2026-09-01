@echo off
REM ---------------------------------------------------------------------------
REM  code2english — localize a bug from an English symptom.
REM
REM  PIPELINE
REM     1. FTS5 file gate   drop every file that cannot contain the answer
REM     2. AST -> English   render only the survivors
REM     3. MiniLM           embed 12-line windows of those
REM     4. rank             lexical vs vector vs fused, side by side
REM
REM  Usage:
REM     run_c2e.bat                       the shuffle symptom below
REM     run_c2e.bat "other symptom"
REM     run_c2e.bat "symptom" D:\other_repo
REM ---------------------------------------------------------------------------
setlocal

set "AEVE=D:\Aeve"

set "REPO=%~2"
if "%REPO%"=="" set "REPO=D:\ha_core"

REM --- The FAKED HyDE query -------------------------------------------------
REM  NOT the user's words. The corpus is code rendered as English logic, so a
REM  raw symptom ("the button doesn't do anything") shares almost no vocabulary
REM  with it and the embedder is at its weakest on that mismatch. So this is
REM  hand-written to look like the CODE we expect to find — document-shape
REM  against document-shape. An LLM would generate this in one cheap call
REM  (HyDE); this is that step, faked, to see whether the retrieval half works
REM  before building the generator.
REM
REM  Original user symptom, for the record:
REM    "The shuffle button on my music player doesn't do anything. When I
REM     enable shuffle it acts like repeat is on instead."
REM --------------------------------------------------------------------------
set "QUERY=a function set shuffle taking self, shuffle: set attr shuffle to shuffle, call async write ha state. a function shuffle returning attr shuffle. a function set repeat taking repeat: set attr repeat to repeat. supported features shuffle set repeat set. media player shuffle repeat mode."

REM Anchors force the gate to keep the right neighbourhood even if the HyDE
REM text drifts. These are the identifiers the code would literally contain.
REM  The SYMPTOM (user's real words) drives the gate anchors. The HyDE QUERY
REM  above drives the embedding. Keeping them separate matters: the HyDE text is
REM  written to look like code, so deriving anchors from it contributed `self`,
REM  `call`, `function`, `attr`, `async` — terms in ~every Python file — and the
REM  gate dropped only 14%% of ha_core. Anchors are now also filtered by document
REM  frequency, so a term appearing in >15%% of files is discarded automatically.
set "SYMPTOM=The shuffle button on my music player doesn't do anything. When I enable shuffle it acts like repeat is on instead."
set "ANCHORS=--anchor shuffle --anchor media_player"

REM A symptom passed on the command line overrides both.
if "%~1" NEQ "" set "SYMPTOM=%~1"
if "%~1" NEQ "" set "QUERY=%~1"

set "MODEL=all-MiniLM-L6-v2"
set "TOP=15"
set "MAXFILES=400"
set "OUT=%AEVE%\logs\c2e-run.txt"

cd /d "%AEVE%" || (echo [error] cannot cd to %AEVE% & pause & exit /b 1)

if exist "%AEVE%\.venv\Scripts\activate.bat" (
    call "%AEVE%\.venv\Scripts\activate.bat"
) else (
    echo [warn] no .venv at %AEVE%\.venv - using system python
)
if not exist "%AEVE%\logs" mkdir "%AEVE%\logs"

echo.
echo ==========================================================================
echo  repo   : %REPO%
echo  model  : %MODEL%
echo  gate   : FTS5, ranked by anchor rarity, top %MAXFILES% files
echo ==========================================================================
echo.

REM  `> file` alone buffers everything until the process exits, so a long build
REM  looks like a hang with nothing on screen. Tee-Object streams to the console
REM  AND the file; `python -u` turns off Python's own block buffering, which
REM  would otherwise hold the progress lines back just the same.
REM  The query goes through the ENVIRONMENT, not the command line: a symptom
REM  containing an apostrophe ("doesn't do anything" — the original wording)
REM  would otherwise terminate PowerShell's quoting and mangle the command.
set "C2E_QUERY=%QUERY%"
set "C2E_SYMPTOM=%SYMPTOM%"
set "C2E_REPO=%REPO%"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "python -u code2english.py $env:C2E_REPO --model %MODEL% --top %TOP% --compare --max-files %MAXFILES% %ANCHORS% --symptom $env:C2E_SYMPTOM --query $env:C2E_QUERY 2>&1 | Tee-Object -FilePath '%OUT%'"
set "RC=%ERRORLEVEL%"

echo.
echo --------------------------------------------------------------------------
if not "%RC%"=="0" (echo  [FAILED] exit code %RC%) else (echo  saved to: %OUT%)
echo.
echo  Read the `gate:` line first — how much was dropped, and how fast.
echo  Then open the file:line of the top hits and read the REAL source.
echo.
echo  Measure what the gate costs:  add --no-gate and compare the ranking.
echo  Inspect one candidate:        python code2english.py "%REPO%" --show ^<fn^>
echo --------------------------------------------------------------------------

endlocal
pause
