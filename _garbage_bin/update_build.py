import re
import pathlib

content = pathlib.Path(r'D:\Aeve\thinking\semantic_index.py').read_text(encoding='utf-8')

new_build_and_cache = '''def _build_and_cache(symbols, qnames, sig, cache_path):
    """Embed symbols incrementally, reusing cached vectors for unchanged files."""
    import numpy as np
    import hashlib
    try:
        from server_state import _server_emit
    except ImportError:
        _server_emit = lambda e, p: None

    try:
        # 1. Load old cache if available
        old_cache = {}
        if os.path.exists(cache_path):
            try:
                z = np.load(cache_path, allow_pickle=True)
                if "qnames" in z and "hashes" in z and "v" in z:
                    for q, h, v in zip(z["qnames"], z["hashes"], z["v"]):
                        old_cache[q] = (h, v)
            except Exception:
                pass

        def get_hash(text):
            return hashlib.md5(text.encode("utf-8")).hexdigest()

        # 2. Identify which symbols need encoding
        final_vecs = [None] * len(symbols)
        final_hashes = []
        to_encode_texts = []
        to_encode_indices = []

        for i, (q, t) in enumerate(symbols):
            h = get_hash(t)
            final_hashes.append(h)
            if q in old_cache and old_cache[q][0] == h:
                final_vecs[i] = old_cache[q][1]
            else:
                to_encode_texts.append(t)
                to_encode_indices.append(i)

        # 3. Encode only the new/changed files
        if to_encode_texts:
            model = _get_model()
            total = len(to_encode_texts)
            chunk_size = 500
            new_vecs_list = []
            
            for i in range(0, total, chunk_size):
                try:
                    import threading, time
                    if threading.current_thread().name == "project-prewarm":
                        from server_state import current_task
                        while current_task.running:
                            time.sleep(1)
                except Exception:
                    pass
                    
                chunk = to_encode_texts[i:i+chunk_size]
                v = model.encode(chunk, normalize_embeddings=True, show_progress_bar=False)
                new_vecs_list.append(v)
                pct = min(100, int((i + len(chunk)) / total * 100))
                _server_emit("PROJECT_PROGRESS", {
                    "status": f"Updating Semantic Index ({i+len(chunk)} / {total} changed files)",
                    "percent": pct
                })
                
            new_vecs = np.concatenate(new_vecs_list, axis=0) if new_vecs_list else np.array([])
            for idx, vec in zip(to_encode_indices, new_vecs):
                final_vecs[idx] = vec

        vecs = np.array(final_vecs)
        
        # 4. Save the updated cache
        try:
            directory = os.path.dirname(cache_path)
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=".semantic_", suffix=".npz")
            os.close(fd)
            try:
                np.savez_compressed(tmp, v=vecs, sig=sig, qnames=np.array(qnames), hashes=np.array(final_hashes))
                os.replace(tmp, cache_path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        except Exception:
            pass
        
        _server_emit("PROJECT_PROGRESS", {"status": "Complete", "percent": 100})
        _MEM[cache_path] = (sig, qnames, vecs)
        return qnames, vecs
    except Exception as e:
        logger.warning(f"semantic index build failed: {e}")
        return None'''

content = re.sub(
    r'def _build_and_cache\(symbols, qnames, sig, cache_path\):.*?logger\.warning\(f"semantic index build failed: \{e\}"\)\n        return None',
    new_build_and_cache,
    content,
    flags=re.DOTALL
)

pathlib.Path(r'D:\Aeve\thinking\semantic_index.py').write_text(content, encoding='utf-8')
print("Successfully updated _build_and_cache for incremental support!")
