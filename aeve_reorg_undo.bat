@echo off
setlocal
REM  Reverses aeve_reorg.bat. Only works before aeve_purge.bat.
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "DEP=%ROOT%\old_depreciated"
echo === repo root: %ROOT%
if not exist "%ROOT%\rust\" mkdir "%ROOT%\rust"
for %%C in (c2e_build c2e_index) do (
  if exist "%ROOT%\engine\%%C\" if not exist "%ROOT%\rust\%%C\" (
    move "%ROOT%\engine\%%C" "%ROOT%\rust\%%C" >nul && echo   moved engine\%%C -^> rust\%%C
  )
)
for %%C in (c2e_render c2e_extract) do (
  if exist "%DEP%\%%C\" if not exist "%ROOT%\rust\%%C\" (
    move "%DEP%\%%C" "%ROOT%\rust\%%C" >nul && echo   restored rust\%%C
  )
)
if exist "%DEP%\engine\" for %%F in ("%DEP%\engine\*") do (
  if not exist "%ROOT%\engine\%%~nxF" ( move /Y "%%F" "%ROOT%\engine\" >nul && echo   restored engine\%%~nxF )
)
if exist "%DEP%\thinking\" for %%F in ("%DEP%\thinking\*") do (
  if not exist "%ROOT%\pkgs\thinking\%%~nxF" ( move /Y "%%F" "%ROOT%\pkgs\thinking\" >nul && echo   restored %%~nxF )
)
for %%D in ("%DEP%\engine" "%DEP%\thinking" "%DEP%") do (
  if exist "%%~D\" ( dir /b "%%~D" 2>nul | findstr "." >nul || rmdir "%%~D" )
)
echo Done.
endlocal
