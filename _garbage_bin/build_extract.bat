@echo off
REM Build the Rust keyword extractor. Zero dependencies, so this needs only a
REM rustup toolchain -- no MSVC C libraries, no tree-sitter grammars.
setlocal
cd /d D:\Aeve\c2e_extract
cargo build --release
if errorlevel 1 (
  echo.
  echo Build failed. The Python path still works, just ~24x slower, and the
  echo function gate stays limited to the files the file gate picked.
  pause & exit /b 1
)
echo.
echo Built: D:\Aeve\c2e_extract\target\release\c2e_extract.exe
echo Smoke test:
target\release\c2e_extract.exe D:\ha_core --ext py > nul
endlocal
pause
