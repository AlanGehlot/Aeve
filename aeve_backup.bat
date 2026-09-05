@echo off
setlocal
REM ===================================================================
REM  Aeve -- back the whole repo up to GitHub.
REM
REM  WHY ONLY SEVEN FILES WENT UP. Nothing ignored engine\, pkgs\ or
REM  pipeline\ -- they were simply never staged. .git\index is 919 bytes,
REM  which is an index of seven entries, so the commit contained seven
REM  entries and the push was faithful to it. `git add -A` is the whole
REM  fix; everything else here is about not pushing 263 MB of build output
REM  along with it.
REM
REM  This SHOWS you what it is about to commit, and how big, before it
REM  commits anything. Nothing is pushed until you confirm.
REM ===================================================================

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
cd /d "%ROOT%" || exit /b 1
if not exist "%ROOT%\.git" (
  echo ERROR: no .git in "%ROOT%".
  exit /b 1
)

echo.
echo === staging everything that is not ignored
git add -A
if errorlevel 1 (echo   ** git add failed & exit /b 1)

echo.
echo === how many files, and how big
git diff --cached --name-only > "%TEMP%\aeve_staged.txt"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$f = Get-Content '%TEMP%\aeve_staged.txt';" ^
  "Write-Host ('  ' + $f.Count + ' files staged');" ^
  "$i = $f | ForEach-Object { Get-Item -LiteralPath $_ -ErrorAction SilentlyContinue };" ^
  "$mb = ($i | Measure-Object Length -Sum).Sum / 1MB;" ^
  "Write-Host ('  {0:N1} MB total' -f $mb);" ^
  "Write-Host '';" ^
  "Write-Host '  largest ten:';" ^
  "$i | Sort-Object Length -Descending | Select-Object -First 10 |" ^
  "  ForEach-Object { Write-Host ('   {0,8:N1} MB  {1}' -f ($_.Length/1MB), (Resolve-Path -Relative $_.FullName)) };" ^
  "Write-Host '';" ^
  "$over = @($i | Where-Object { $_.Length -gt 100MB });" ^
  "if ($over) { Write-Host '  !! GitHub REFUSES files over 100 MB:' -ForegroundColor Red;" ^
  "            $over | ForEach-Object { Write-Host ('     ' + $_.FullName) } }" ^
  "$warn = @($i | Where-Object { $_.Length -gt 50MB -and $_.Length -le 100MB });" ^
  "if ($warn) { Write-Host '  !  over 50 MB (GitHub warns):';" ^
  "            $warn | ForEach-Object { Write-Host ('     ' + $_.FullName) } }"

echo.
echo === top-level directories going up
git diff --cached --name-only > "%TEMP%\aeve_staged.txt"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-Content '%TEMP%\aeve_staged.txt' |" ^
  "  ForEach-Object { ($_ -split '/')[0] } | Group-Object | Sort-Object Count -Descending |" ^
  "  ForEach-Object { Write-Host ('   {0,6}  {1}' -f $_.Count, $_.Name) }"

echo.
echo ===================================================================
echo  Look at the list above. If a directory is missing that should be
echo  there, it is matched by a pattern in .gitignore -- find out which
echo  with:   git check-ignore -v ^<path^>
echo ===================================================================
echo.
choice /c YN /m "Commit and push this"
if errorlevel 2 (
  echo.
  echo   Nothing committed. The files stay staged; `git reset` unstages them.
  exit /b 0
)

echo.
git commit -m "full backup: engine, pkgs, pipeline and the rest" -m "Everything but the seven top-level files was untracked -- .git/index held seven entries, so nine commits of history described almost none of the project."
if errorlevel 1 (echo   ** nothing to commit, or commit failed & exit /b 1)
git push
if errorlevel 1 (
  echo.
  echo   ** push failed. If it complains about a file over 100 MB, add that
  echo      path to .gitignore, then:  git rm -r --cached ^<path^>
  echo      and commit again. A push that already contains the blob needs the
  echo      commit rewritten, not just the file removed.
  exit /b 1
)
echo.
echo Done.
endlocal
