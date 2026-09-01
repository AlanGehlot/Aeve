import subprocess, sys
def run(c):
    try:
        return subprocess.run(c, capture_output=True, text=True, shell=True,
                              encoding="utf-8", errors="replace", timeout=25).stdout
    except Exception as e:
        return f"(failed: {e})"
print("=== nvidia-smi ===");   print((run("nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv") or "").strip()[:500])
print("=== wmic gpu ===");     print((run("wmic path win32_VideoController get name,AdapterRAM") or "").strip()[:600])
try:
    import torch
    print("=== torch ===")
    print("version:", torch.__version__, "| cuda build:", torch.version.cuda)
    print("cuda available:", torch.cuda.is_available())
    if torch.cuda.is_available():
        print("device:", torch.cuda.get_device_name(0),
              round(torch.cuda.get_device_properties(0).total_memory/1e9,1), "GB")
except Exception as e:
    print("torch probe failed:", e)
