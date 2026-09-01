@echo off
REM ---------------------------------------------------------------------------
REM  Install and prepare the fast embedding paths. Run once.
REM
REM  Every step reports OK or FAILED and none of them abort the rest: the two
REM  speedups are independent, so a broken ONNX export should not cost you the
REM  static router as well.
REM ---------------------------------------------------------------------------
setlocal EnableDelayedExpansion
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"

set "HAVE_ROUTER=no"
set "HAVE_ONNX=no"

echo ==========================================================================
echo  1/3  Is there a real GPU?
echo ==========================================================================
python -u gpu_probe.py

echo.
echo ==========================================================================
echo  2/3  Static stage-1 model (model2vec)
echo ==========================================================================
pip install model2vec -q
python -c "from model2vec import StaticModel; StaticModel.from_pretrained('minishlab/potion-base-8M'); print('OK: potion-base-8M ready')"
if errorlevel 1 (echo FAILED: model2vec unavailable - the run will use a full pass) else (set "HAVE_ROUTER=yes")

echo.
echo ==========================================================================
echo  3/3  ONNX INT8 export of MiniLM
echo ==========================================================================
REM `onnx` is a SEPARATE package from `onnxruntime`, and the quantizer imports
REM it. Installing only onnxruntime gets you all the way to "quantizing..."
REM before failing on ModuleNotFoundError: No module named 'onnx'.
pip install onnx onnxruntime -q
if exist models\minilm-int8\model_quantized.onnx (
    set "HAVE_ONNX=yes"
    echo OK: models\minilm-int8 already exported
) else (
    python -m memory.onnx_embedder export sentence-transformers/all-MiniLM-L6-v2 D:\Aeve\models\minilm-int8
    if exist models\minilm-int8\model_quantized.onnx (
        set "HAVE_ONNX=yes"
        echo OK: exported to models\minilm-int8
    ) else (
        echo FAILED: no INT8 model - plain MiniLM will be used, 2-4x slower
    )
)

echo.
echo ==========================================================================
echo  Result:  static router = !HAVE_ROUTER!    ONNX INT8 = !HAVE_ONNX!
echo ==========================================================================
echo.
echo Fastest CPU configuration for this machine (no dedicated GPU found):
echo.
if "!HAVE_ONNX!"=="yes" (set "M=--model onnx/D:\Aeve\models\minilm-int8") else (set "M=--model all-MiniLM-L6-v2")
if "!HAVE_ROUTER!"=="yes" (set "R=--router minishlab/potion-base-8M --stage2 300") else (set "R=--stage2 0")
echo   python c2e_eval.py D:\ha_core cases.json !M! !R! --max-files 400 --skip-tests --repo-index --func-keep 1500 --out logs\eval-fast.json
echo.
echo Then run the SAME thing with --stage2 0 and no --router, and compare the
echo two recall tables. If they match, the speedup cost you nothing.
endlocal
pause
