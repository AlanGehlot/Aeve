@echo off
REM ============================================================================
REM  organize_aeve.bat  -  tidy D:\Aeve into test\ , delete_do_no_touch__\ , legacy\
REM
REM  SAFETY: this NEVER moves any file the Aeve app imports or launches. Kept at
REM  root (verified from the import graph): config, bootstrap, ui_types, security,
REM  secretstore, gitops, checkpoints, core, auth, aeve_server, aeve_api, and the
REM  entrypoints/CLIs aeve_desktop, aeve_mcp, aeve_edit_cli, aeve_read_cli,
REM  aeve_rules, run_aeve  (aeve_edit_cli.py is shelled out BY NAME from
REM  thinking\executor.py, so moving it would break editing).
REM
REM  Nothing is deleted - I can't delete on your machine. "garbage" is quarantined
REM  in delete_do_no_touch__\ for YOU to delete after a look.
REM
REM  Review the lists below, then double-click. Re-running is safe (absent = skip).
REM ============================================================================
setlocal EnableExtensions
set "ROOT=D:\Aeve"
cd /d "%ROOT%" 2>nul || (echo [ABORT] cannot open %ROOT% & pause & exit /b 1)
if not exist "core.py"   (echo [ABORT] core.py not found - wrong folder? & pause & exit /b 1)
if not exist "config.py" (echo [ABORT] config.py not found - wrong folder? & pause & exit /b 1)

if not exist "test"                md "test"
if not exist "delete_do_no_touch__" md "delete_do_no_touch__"
if not exist "legacy"              md "legacy"

echo(
echo === -^> test\  (tests, benchmarks, eval/dev scripts, results, fixtures) ===
REM --- unit/integration tests ---
call :mv "test_active_set.py" "test"
call :mv "test_artifacts.py" "test"
call :mv "test_artifacts_render.mjs" "test"
call :mv "test_context.py" "test"
call :mv "test_diff.mjs" "test"
call :mv "test_mcp_defer.py" "test"
call :mv "test_run_completion.py" "test"
call :mv "test_strptime.py" "test"
call :mv "test.py" "test"
call :mv "test.js" "test"
call :mv "dummy_test.py" "test"
call :mv "read_test.py" "test"
call :mv "read_test2.py" "test"
call :mv "test_memory_verify.db" "test"
REM --- benchmarks ---
call :mv "bench_appliers.py" "test"
call :mv "bench_drift_guard.py" "test"
call :mv "bench_drift_repo.py" "test"
call :mv "bench_find.py" "test"
call :mv "bench_journal.py" "test"
call :mv "bench_memory.py" "test"
call :mv "bench_memory_eval.py" "test"
call :mv "bench_memory_hard.py" "test"
call :mv "benchmark_parse.py" "test"
REM --- stress tests ---
call :mv "stress_concurrent.py" "test"
call :mv "stress_identical.py" "test"
call :mv "stress_same_function.py" "test"
call :mv "stress_target.py" "test"
REM --- semantic search tests (this session) ---
call :mv "semantic_bench.py" "test"
call :mv "semantic_repl.py" "test"
call :mv "semantic_search.py" "test"
call :mv "memory_semantic_test.py" "test"
REM --- eval / runner / dev tooling ---
call :mv "run_exercism_133.py" "test"
call :mv "run_swebench_agent.py" "test"
call :mv "run_repomap.py" "test"
call :mv "gen_queries.py" "test"
call :mv "validate_queries.py" "test"
call :mv "eval_resolver.py" "test"
call :mv "compare_tokens.py" "test"
call :mv "verify_session.py" "test"
call :mv "cleanup_repo.py" "test"
REM --- results / logs ---
call :mv "BENCHMARK_133_RESULTS.md" "test"
call :mv "BENCHMARK_RESULTS.md" "test"
call :mv "stress_test_log.md" "test"
REM --- fixtures the tests read (kept WITH the tests so nothing breaks). If no
REM     bench reads a given one, move it on to delete_do_no_touch__ yourself. ---
call :mv "identical_target.py" "test"
call :mv "massive_file.py" "test"
call :mv "massive_identical_target.py" "test"
call :mv "connectionpool.py" "test"
call :mv "frame.py" "test"
call :mv "new_http.py" "test"
call :mv "parse_http_date.txt" "test"
call :mv "ceval.c" "test"
call :mv "cpython_ceval.c" "test"
call :mv "cpython_main_ceval.c" "test"

echo(
echo === -^> delete_do_no_touch__\  (scratch / one-offs / regenerable / big junk) ===
REM --- scratch python one-offs ---
call :mv "temp.py" "delete_do_no_touch__"
call :mv "prof.py" "delete_do_no_touch__"
call :mv "patch.py" "delete_do_no_touch__"
call :mv "patch_script.py" "delete_do_no_touch__"
call :mv "find_uuid.py" "delete_do_no_touch__"
call :mv "fix_http.py" "delete_do_no_touch__"
call :mv "reproduce.py" "delete_do_no_touch__"
call :mv "run_direct.py" "delete_do_no_touch__"
call :mv "run_edit.py" "delete_do_no_touch__"
call :mv "run_read.py" "delete_do_no_touch__"
call :mv "run_wrapper.py" "delete_do_no_touch__"
call :mv "run.py" "delete_do_no_touch__"
call :mv "complex_pipeline.py" "delete_do_no_touch__"
call :mv "crossover.py" "delete_do_no_touch__"
call :mv "tool_cli.py" "delete_do_no_touch__"
call :mv "stress_target_BACKUP.py" "delete_do_no_touch__"
REM --- scratch payloads / prompts / output txt ---
call :mv "payload.json" "delete_do_no_touch__"
call :mv "payload_edit.json" "delete_do_no_touch__"
call :mv "payload_read.json" "delete_do_no_touch__"
call :mv "payload_stupid.json" "delete_do_no_touch__"
call :mv "patch.txt" "delete_do_no_touch__"
call :mv "new_code.txt" "delete_do_no_touch__"
call :mv "new_code_test.txt" "delete_do_no_touch__"
call :mv "temp_prompt.txt" "delete_do_no_touch__"
call :mv "last_known.txt" "delete_do_no_touch__"
call :mv "benchmark_container.txt" "delete_do_no_touch__"
call :mv "benchmark_done.txt" "delete_do_no_touch__"
call :mv "benchmark_task.txt" "delete_do_no_touch__"
REM --- regenerable / large junk ---
call :mv "collins-english-dictionary-0002000512_compress.pdf" "delete_do_no_touch__"
call :mv "tetris.exe" "delete_do_no_touch__"
call :mv "emb_cache_2ea55d3d.npy" "delete_do_no_touch__"
call :mv "repomap.txt" "delete_do_no_touch__"
REM --- game demos Aeve generated (not part of Aeve) ---
call :mv "mario.cpp" "delete_do_no_touch__"
call :mv "mario_simple.cpp" "delete_do_no_touch__"
call :mv "tetris.cpp" "delete_do_no_touch__"
call :mv "README_TETRIS.md" "delete_do_no_touch__"

echo(
echo === -^> legacy\  (dead code) ===
echo   (nothing moved automatically - see note about drift_guard.py below)
REM  drift_guard.py (19 KB) is imported by NOTHING in the app, but it still has
REM  live-looking benchmarks (bench_drift_guard / bench_drift_repo) with recent
REM  timestamps, so it may be work-in-progress rather than dead. I won't guess.
REM  If it IS dead, remove the word REM from the next line and re-run:
REM  call :mv "drift_guard.py" "legacy"

echo(
echo Done. Nothing was deleted; review delete_do_no_touch__\ and remove it yourself.
echo NOTE: scripts moved into test\ that import the app (bench_*, stress_*, some
echo test_*) must now be run from the repo root as a module, e.g.:  python -m test.bench_memory
pause
exit /b 0

:mv
if exist "%~1" (
  move /Y "%~1" "%~2" >nul
  if errorlevel 1 ( echo   FAILED : %~1 ) else ( echo   [%~2] %~1 )
) else (
  echo   skip   : %~1  ^(absent^)
)
exit /b 0
