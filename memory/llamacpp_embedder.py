import os
import time
import numpy as np
from memory.logger import get_logger

logger = get_logger(__name__)

class LlamaCppEmbedder:
    def __init__(self, model_id: str):
        # Format expected: "llamacpp/repo_owner/repo_name/filename.gguf"
        # Example: "llamacpp/nomic-ai/nomic-embed-text-v1.5-GGUF/nomic-embed-text-v1.5.Q4_K_M.gguf"
        try:
            from llama_cpp import Llama
            from huggingface_hub import hf_hub_download
        except ImportError:
            raise ImportError(
                "llama-cpp-python and huggingface_hub are required for GGUF embedders. "
                "Install with: pip install llama-cpp-python huggingface-hub"
            )
            
        parts = model_id.replace("llamacpp/", "").split("/")
        if len(parts) >= 3:
            repo_id = f"{parts[0]}/{parts[1]}"
            filename = parts[2]
        else:
            # Fallback to standard nomic-embed
            repo_id = "nomic-ai/nomic-embed-text-v1.5-GGUF"
            filename = "nomic-embed-text-v1.5.Q4_K_M.gguf"

        logger.info(f"Downloading/verifying GGUF model {filename} from {repo_id}...")
        
        # hf_hub_download handles caching automatically - it won't re-download if it exists in ~/.cache/huggingface
        model_path = hf_hub_download(repo_id=repo_id, filename=filename)
        
        # Initialize llama.cpp in embedding mode, CPU only (0 gpu layers) for 0-RAM footprint optimization
        logger.info(f"Loading GGUF into llama.cpp (CPU mode): {model_path}")
        
        # Force llama.cpp to use exactly 1 thread so it doesn't starve the local LLM!
        # Background indexing can take as long as it needs, but the user's chat must be fast.
        threads = 1
        
        self.llm = Llama(
            model_path=model_path,
            embedding=True,
            n_gpu_layers=0,
            n_threads=threads,
            n_batch=512,
            n_ctx=2048,
            verbose=False
        )

    def encode(self, sentences, show_progress_bar=False, batch_size=16, **kwargs):
        """Duck-types the SentenceTransformer.encode() method."""
        if isinstance(sentences, str):
            sentences = [sentences]
            
        embeddings = []
        desktop_log = os.path.expanduser("~/Desktop/llamacpp_bg.log")
        
        # Log start
        with open(desktop_log, "a", encoding="utf-8") as f:
            f.write(f"\n[{time.strftime('%H:%M:%S')}] Starting batch encode of {len(sentences)} symbols...\n")
            
        import threading
        if not hasattr(self, '_lock'):
            self._lock = threading.Lock()
            
        # Process in batches to unlock C++ level parallelization instead of slow Python loops
        for i in range(0, len(sentences), batch_size):
            # Manually truncate to ~4000 chars (approx 1000 tokens) to prevent 
            # llama.cpp C++ level aborts/segfaults when a symbol is larger than n_ctx (2048)
            batch = [text[:4000] for text in sentences[i:i + batch_size]]
            try:
                # MUST acquire lock because llama_cpp is NOT thread-safe when called from multiple python threads!
                with self._lock:
                    res = self.llm.create_embedding(batch)
                # create_embedding returns a list of results in res['data']
                for item in res['data']:
                    embeddings.append(item['embedding'])
                with open(desktop_log, "a", encoding="utf-8") as f:
                    f.write(f"[{time.strftime('%H:%M:%S')}] Success: batch {i} to {i+len(batch)}\n")
            except Exception as e:
                logger.error(f"Llama cpp embedding failed: {e}")
                with open(desktop_log, "a", encoding="utf-8") as f:
                    f.write(f"[{time.strftime('%H:%M:%S')}] ERROR on batch {i}: {e}\n")
                for _ in batch:
                    embeddings.append([0.0] * 768)  # Nomic is 768d
            
            # Let the CPU breathe between batches so local LLMs can generate text
            time.sleep(0.5)
                
        with open(desktop_log, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] Finished {len(sentences)} symbols.\n")
            
        return np.array(embeddings, dtype=np.float32)
