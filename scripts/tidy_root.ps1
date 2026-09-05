# tidy_root.ps1 -- move root-level scratch into _garbage_bin\<date>\ for review.
#
# NOTHING IS DELETED. Every file is MOVED, so a mistake is one Move-Item back.
# After moving, every surviving .py/.bat/.md is scanned for references to the
# moved names and anything still referenced is REPORTED -- so a file that
# turns out to be load-bearing announces itself instead of failing at runtime.
#
#   .\tidy_root.ps1            show what would move, change nothing
#   .\tidy_root.ps1 -Apply     actually move

param([switch]$Apply)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Bin  = Join-Path $Root ("_garbage_bin\" + (Get-Date -Format "yyyy-MM-dd"))

# --- what counts as scratch -------------------------------------------------
$Patterns = @(
  # merge / backup artifacts
  "*.orig", "*.rej", "*.bak", "decoded_patch.patch",
  # captured run output
  "*_out.txt", "*_output.txt", "*_output2.txt", "flow_*.txt", "check_enigma.txt",
  "cpg_out.txt", "dynamic_out.txt", "prune_results.log",
  # one-off scripts
  "check_*.py", "debug_*.py", "eval_*.py", "evaluate_*.py", "extract_*.py",
  "inject_*.py", "patch_*.py", "pipeline_*.py", "generate_l2d*.py",
  "generate_ln_*.py", "generate_batch.py", "dump_db*.py", "query_*.py",
  "clean_mem.py", "clean_prompts.py", "revert_*.py", "fix_json.py",
  "scratch_*.py", "script2.py", "count_candidates.py", "find_missed.py",
  "merge_intents.py", "gen_flow.py", "dfg_trace.py", "run_prune.py",
  "run_tools.py", "run_prebuilt_pipeline.py", "run_true_pipeline.py",
  "run_transformers.py", "run_test_find_bug.py", "gpu_probe.py", "gte_probe.py",
  "download_tags.py", "expand_find_symbol.py", "purge_scale_test_memories.py",
  "bypass_sandbox.py", "scm_polyglot_test.py", "web_locator_eval.py",
  "symbolic_overlapper.py", "bench_appliers.py", "bench_memory_eval.py",
  # scratch data
  "dummy.asm", "dummy.c", "npz", "features.npz", "cpython_ceval.c",
  "massive_file.py", "c2e_build.tar.gz", "aeve_engine_*.tar.gz",
  "bookstore_payload.json", "edit_payload.json", "find_cmd.json",
  "prune_cmd.json", "tool_args.json", "subagent_*.json"
)

# Never move these, whatever a pattern says.
$Keep = @(
  "tidy_root.ps1", "c2e_check.py", "c2e_doctor.py", "c2e_embed.py",
  "c2e_eval.py", "c2e_graph.py", "c2e_lexicon.py", "c2e_llm.py",
  "c2e_rustload.py", "c2e_scm.py", "c2e_summary.py", "c2e_tee.py",
  "c2e_web.py", "code2english.py", "vocab.py", "checkpoints.py",
  "settings_schema.py", "generate_lang_map.py"
)

$moved = @()
foreach ($p in $Patterns) {
  foreach ($f in Get-ChildItem -Path $Root -Filter $p -File -ErrorAction SilentlyContinue) {
    if ($Keep -contains $f.Name) { continue }
    $moved += $f
  }
}
$moved = $moved | Sort-Object FullName -Unique

if (-not $moved) { Write-Host "nothing to move."; exit }

$mb = [math]::Round((($moved | Measure-Object Length -Sum).Sum / 1MB), 2)
Write-Host ""
Write-Host ("{0} files, {1} MB" -f $moved.Count, $mb) -ForegroundColor Cyan
$moved | ForEach-Object { "  {0,10:N0}  {1}" -f $_.Length, $_.Name }

if (-not $Apply) {
  Write-Host ""
  Write-Host "dry run. re-run with -Apply to move them." -ForegroundColor Yellow
  exit
}

New-Item -ItemType Directory -Force -Path $Bin | Out-Null
foreach ($f in $moved) { Move-Item -LiteralPath $f.FullName -Destination $Bin -Force }
Write-Host ""
Write-Host ("moved to " + $Bin) -ForegroundColor Green

# --- did we move something that is still referenced? ------------------------
Write-Host ""
Write-Host "checking whether anything still references the moved files..." -ForegroundColor Cyan
$names = $moved | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_.Name) }
$live  = Get-ChildItem -Path $Root -Include *.py,*.bat,*.ps1 -File -Recurse -ErrorAction SilentlyContinue |
         Where-Object { $_.FullName -notlike "*\_garbage_bin\*" -and
                        $_.FullName -notlike "*\_backup\*" -and
                        $_.FullName -notlike "*\.venv\*" -and
                        $_.FullName -notlike "*\.git\*" }
$hits = @()
foreach ($n in $names) {
  $r = $live | Select-String -Pattern ("\b" + [regex]::Escape($n) + "\b") -SimpleMatch:$false -List -ErrorAction SilentlyContinue
  foreach ($m in $r) { $hits += [PSCustomObject]@{ Moved = $n; StillUsedBy = $m.Path.Substring($Root.Length + 1) } }
}
if ($hits) {
  Write-Host ""
  Write-Host "STILL REFERENCED -- check these before deleting:" -ForegroundColor Red
  $hits | Sort-Object Moved | Format-Table -AutoSize
} else {
  Write-Host "no surviving file references anything that moved." -ForegroundColor Green
}
Write-Host ""
Write-Host "review $Bin, then delete it and run: git add -A; git commit -m 'clean root'"
