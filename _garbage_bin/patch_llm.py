import pathlib
content = pathlib.Path(r'D:\Aeve\thinking\llm.py').read_text(encoding='utf-8')

old_func = '''def _get_inference_lock() -> asyncio.Semaphore:
    global _INFERENCE_SEMA
    if _INFERENCE_SEMA is None:
        try:
            import psutil
            # Basic heuristic: 1 concurrent model run per 8GB of free memory, min 1, max 4
            free_gb = psutil.virtual_memory().available / (1024 ** 3)
            concurrency = max(1, min(4, int(free_gb / 8)))
        except ImportError:
            concurrency = 1
        logger.info(f"Setting local LLM inference concurrency to {concurrency}")
        _INFERENCE_SEMA = asyncio.Semaphore(concurrency)
    return _INFERENCE_SEMA'''

new_func = '''_SEMA_LOOP = None

def _get_inference_lock() -> asyncio.Semaphore:
    global _INFERENCE_SEMA, _SEMA_LOOP
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    if _INFERENCE_SEMA is None or _SEMA_LOOP is not current_loop:
        try:
            import psutil
            # Basic heuristic: 1 concurrent model run per 8GB of free memory, min 1, max 4
            free_gb = psutil.virtual_memory().available / (1024 ** 3)
            concurrency = max(1, min(4, int(free_gb / 8)))
        except ImportError:
            concurrency = 1
        logger.info(f"Setting local LLM inference concurrency to {concurrency}")
        _INFERENCE_SEMA = asyncio.Semaphore(concurrency)
        _SEMA_LOOP = current_loop
    return _INFERENCE_SEMA'''

content = content.replace(old_func, new_func)
pathlib.Path(r'D:\Aeve\thinking\llm.py').write_text(content, encoding='utf-8')
print("Patched llm.py with safe asyncio Semaphore!")
