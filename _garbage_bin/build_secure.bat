@echo off
echo ========================================================
echo Aeve Secure Build Script (Nuitka)
echo ========================================================
echo.

:: 1. Ensure Nuitka is installed
python -m pip install nuitka zstandard

:: 2. Compile the server
:: This translates Python to C, strips source code, removes docstrings, and bundles dependencies.
:: The resulting binary is 'aeve_server.exe'.
echo Compiling aeve_server.py...
python -m nuitka --standalone --onefile --remove-output --assume-yes-for-downloads --plugin-enable=pydantic --show-progress --show-scons --lto=yes aeve_server.py

echo.
echo Build Complete! 
echo Your secure binary is 'aeve_server.exe'. 
echo To distribute Aeve, simply give users this executable and the static/ folder.
pause
