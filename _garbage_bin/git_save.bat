@echo off
REM ===========================================================================
REM  git_save.bat -- snapshot the working state so it can be restored.
REM
REM  Presence is 48/48 on ansible (held-out wording AND control), 20/20 on the
REM  stand-in, and the token classes now come from tree-sitter queries. That is
REM  a state worth being able to come back to before trying a new admission
REM  rule that could lose it.
REM
REM  Tags as c2e-48of48 so `git checkout c2e-48of48` restores exactly this.
REM ===========================================================================
setlocal
cd /d D:\Aeve
git add c2e_web.py c2e_scm.py holdout_symptoms.py mirror_repo.py run_holdout50.bat run_sweep.bat run_hop.bat run_improb.bat git_save.bat
git commit -m "c2e_web: 48/48 presence on ansible holdout; token classes read from tree-sitter queries" -m "presence 48/48 held-out wording and control, 20/20 stand-in. KEYWORD/PUNCT/SWAPPABLE/OMITTABLE/STRUCTURE read from highlights.scm; SWAP_FAMILY derived from context; string literals carry their content; scope from path_files with no cap."
git tag -f c2e-48of48
echo.
echo   tagged c2e-48of48
echo   restore with:  git checkout c2e-48of48 -- c2e_web.py c2e_scm.py
git --no-pager log --oneline -3
endlocal
pause
