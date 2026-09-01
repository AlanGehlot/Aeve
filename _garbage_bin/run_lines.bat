@echo off
REM ===========================================================================
REM  run_lines.bat -- RANK LINES, NOT NAMES. INT8 ON THE CPU.
REM
REM  The encoder used to see a list of bare identifiers. A bare identifier is
REM  1-3 tokens with no neighbours, so "off by one" had nothing to be similar
REM  to. It now sees the candidate LINE with its file and enclosing def --
REM  code, which is what a code encoder was trained on, and which makes two
REM  different `return False` lines distinguishable for the first time.
REM
REM  That is ~3x the sequences and ~15x the tokens, so three things pay for it:
REM  int8 dynamic quantisation, AVX2 kernels (MLAS picks them; the run prints
REM  which ISA it got), and length-sorted batching budgeted by PADDED TOKENS.
REM  On a realistic length spread the batching alone is 4.75x.
REM
REM  NOTHING IS GATED. The full candidate pool is ranked, so presence is
REM  untouched -- this only reorders.
REM
REM  TWO MODELS ARE HERE AND THEY ARE NOT INTERCHANGEABLE:
REM
REM    models\jina-code              the CODE model, safetensors only. No ONNX
REM                                  yet, so the FIRST run exports and
REM                                  quantises it into models\jina-code\onnx\.
REM                                  Done with torch.onnx.export -- optimum
REM                                  is used if present but is NOT required.
REM                                  jina v2 is a custom ALiBi BERT, so this
REM                                  trace is the step most likely to fail.
REM    models\jina-v2-base-en-int8   the ENGLISH model, already int8 ONNX.
REM                                  Runs immediately. Weaker on code, but it
REM                                  is the fallback if the export refuses.
REM
REM  NO --dims HERE. Matryoshka truncation is a v3 property; jina v2 was not
REM  trained for it, so slicing its vectors just loses information.
REM ===========================================================================
setlocal
cd /d D:\Aeve
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
if not exist logs mkdir logs
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LOG=%CD%\logs\lines.log"
set "TEEPY=%CD%\c2e_tee.py"
set "CORPUS=D:\ha_core"
set "CASES=cases-select.json"
set "MODEL=D:\Aeve\models\jina-code"
set "FALLBACK=D:\Aeve\models\jina-v2-base-en-int8"
if exist "%LOG%" del "%LOG%"

echo ####################################################################
echo #  LINE RANKING - int8 / AVX2 / length-sorted batching
echo #  log: %LOG%
echo ####################################################################

call :say "=== 1/4  dependencies ==="
call :run python -u -c "import onnxruntime,transformers,numpy;print('onnxruntime',onnxruntime.__version__);print('transformers',transformers.__version__)"
if errorlevel 1 (
  call :note "   [pip install onnxruntime transformers numpy]"
  goto :finish
)

call :say "=== 2/4  is there an int8 graph already, or must we export? ==="
if exist "%MODEL%\onnx\model_int8.onnx" (
  call :note "   models\jina-code\onnx\model_int8.onnx exists -- no export needed"
  goto :run_it
)
call :run python -u -c "import torch;print('torch',torch.__version__)"
if errorlevel 1 (
  call :note "   [no torch and no optimum -- nothing can export jina-code.]"
  call :note "   Falling back to %FALLBACK% for this run."
  set "MODEL=%FALLBACK%"
  goto :run_it
)
call :note "   jina-code will be traced to ONNX and quantised on this run."
call :note "   Optimum is NOT needed -- torch.onnx.export does it. Few minutes."

:run_it
call :say "=== 3/4  the model directory ==="
if not exist "%MODEL%" (
  call :note "   [%MODEL% does not exist]"
  goto :finish
)
call :note "   using %MODEL%"

call :say "=== 4/4  ranking LINES (full pool, nothing gated) ==="
call :run python -u c2e_llm.py embed %CORPUS% --cases %CASES% --style vague --model "%MODEL%" --unit lines --keep 25 --out logs/lines

:finish
echo.
echo ####################################################################
echo #  DONE.  Send me:  %LOG%  and  logs\lines.lines.json
echo #
echo #  lines.lines.json holds the top 25 LINES per case with score, file,
echo #  line number, enclosing def and the code itself -- so you can see
echo #  what it picked rather than inferring it from a name list.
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
