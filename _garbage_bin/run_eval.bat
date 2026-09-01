@echo off
REM ---------------------------------------------------------------------------
REM  Plant 20 known bugs, measure recall@k, put the repo back.
REM
REM  PIPELINE
REM    1. file gate      FTS5 over identifier tokens   18,468 -> ~400 files
REM    2. function gate  FTS5 over per-function keywords  ~14,000 -> ~1,500 fns
REM    3. embed          full detail, complete functions, cached per chunk
REM    4. rank           lexical / vector / fused
REM
REM  Stage 2 is the new one. It ELIMINATES, it does not rank: a function is
REM  dropped only when it shares no vocabulary with the symptom even after
REM  synonym expansion. Stage 3 still sees whole functions, so nothing is
REM  summarised away -- there are simply far fewer of them.
REM
REM  The two RUN B / RUN C blocks exist to keep both gates honest. If dropping
REM  95% of functions costs recall, RUN B says so. Do not trust a filter whose
REM  recall cost you have not measured.
REM ---------------------------------------------------------------------------
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs

echo === building the Rust binaries ===
REM ALWAYS build. The old `if not exist ... cargo build` guard is why a whole
REM 20-case run was wasted: a c2e_render.exe built BEFORE `--files -` existed
REM was still sitting there, so the guard skipped the rebuild, the binary
REM ignored the file list and rendered all 18,468 files on every case. The file
REM gate was a no-op and every case reported the same 116,002 units.
REM cargo is already incremental -- an up-to-date build costs well under a
REM second, which is not a price worth a silent 100x regression.
pushd c2e_extract & cargo build --release & popd
pushd c2e_render  & cargo build --release & popd

echo === proving the Rust renderer matches Python byte-for-byte ===
REM If this says DIVERGENT, STOP. A drifting renderer silently re-embeds the
REM whole repo (chunk text is the cache key) and can hand you a wrong file:line.
python -u c2e_check.py D:\ha_core\homeassistant\components --limit 500
if errorlevel 1 (
    echo.
    echo   Renderer mismatch — the Python renderer will be used instead.
    echo   Fix c2e_render before relying on it.
)

echo === planting 20 bugs into D:\ha_core ===
python -u plant_bugs.py D:\ha_core --n 20 --out cases.json --force
if errorlevel 1 goto :done

echo.
echo ==========================================================================
echo  RUN A - function gate ON (the fast path)
echo ==========================================================================
REM --device auto uses a real GPU when one is present and cpu otherwise; it is
REM detected, never assumed (a cpu-only torch wheel reports no cuda even with a
REM card installed, and forcing it raises after the model has already loaded).
python -u c2e_eval.py D:\ha_core cases.json --model all-MiniLM-L6-v2 ^
    --device auto --max-files 400 --skip-tests --stage2 0 --func-keep 1500 ^
    --repo-index --out logs\eval-funcgate.json

echo.
echo ==========================================================================
echo  RUN B - function gate OFF (what the gate costs in recall)
echo  Slow. Run it once, then compare the recall tables from A and B.
echo  Same recall = the filter is free. Lower in A = that is its price.
echo ==========================================================================
REM python -u c2e_eval.py D:\ha_core cases.json --model all-MiniLM-L6-v2 ^
REM     --max-files 400 --skip-tests --stage2 0 --no-func-gate ^
REM     --out logs\eval-nofuncgate.json

echo.
echo ==========================================================================
echo  RUN C - other comparisons, one at a time
echo ==========================================================================
echo    --router minishlab/potion-base-8M --stage2 300
echo        static stage-1 over the SAME text, ~500x cheaper; real model reranks
echo    --model onnx/D:\Aeve\models\minilm-int8    INT8, 2-4x, no quality trade
echo    --model BAAI/bge-small-en-v1.5   512-token window, asymmetric training
echo    --model onnx/D:\Aeve\models\minilm-int8    2-4x faster
echo    --no-gate                        what the FILE gate costs
echo    --func-keep 400                  tighter function gate
echo.

:done
echo === putting ha_core back ===
python -u plant_bugs.py D:\ha_core --revert
endlocal
pause
