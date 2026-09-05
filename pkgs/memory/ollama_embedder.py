import httpx
import numpy as np

class OllamaEmbedder:
    def __init__(self, model_name: str, host: str = "http://localhost:11434"):
        # Strip the "ollama/" prefix if it exists
        self.model_name = model_name.replace("ollama/", "")
        self.host = host.rstrip("/")
        
        try:
            import psutil
            ram_gb = psutil.virtual_memory().total / (1024**3)
            if ram_gb <= 8:
                self.default_batch = 16
            elif ram_gb <= 16:
                self.default_batch = 32
            elif ram_gb <= 32:
                self.default_batch = 64
            elif ram_gb <= 64:
                self.default_batch = 128
            else:
                self.default_batch = 256
        except Exception:
            self.default_batch = 32

    def encode(self, sentences, show_progress_bar=False, batch_size=None, **kwargs):
        """Duck-types the SentenceTransformer.encode() method with dynamic batch auto-tuning."""
        batch_size = batch_size or self.default_batch
        if isinstance(sentences, str):
            sentences = [sentences]
            
        import logging
        logger = logging.getLogger(__name__)
        embeddings = []
        i = 0
        current_batch = batch_size
        
        while i < len(sentences):
            batch = sentences[i:i + current_batch]
            payload = {
                "model": self.model_name,
                "input": batch
            }
            
            try:
                # 60 second timeout. If CPU is too slow or GPU is OOM, it will fail here.
                response = httpx.post(f"{self.host}/api/embed", json=payload, timeout=60.0)
                response.raise_for_status()
                data = response.json()
                if "embeddings" in data:
                    embeddings.extend(data["embeddings"])
                    i += len(batch)  # Success, move forward!
                else:
                    raise RuntimeError("No 'embeddings' array in response")
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    logger.error(f"Ollama model '{self.model_name}' not found. Please run 'ollama pull {self.model_name}'.")
                    raise RuntimeError(f"Ollama model '{self.model_name}' not found.") from e
                
                # 500 Server Error usually means Ollama crashed/OOM'd on a batch this large.
                if current_batch > 1:
                    logger.warning(f"Ollama 500 error on batch size {current_batch}, halving and retrying...")
                    current_batch = max(1, current_batch // 2)
                    continue
                raise RuntimeError(f"Ollama embedding request failed at batch size 1: {e}") from e
                
            except httpx.TimeoutException as e:
                # Slow CPU laptop or overloaded server -> Timeout! Halve and retry.
                if current_batch > 1:
                    logger.warning(f"Ollama timed out on batch size {current_batch}, halving and retrying...")
                    current_batch = max(1, current_batch // 2)
                    continue
                raise RuntimeError(f"Ollama embedding timed out at batch size 1: {e}") from e
                
            except httpx.RequestError as e:
                # Connection refused, or dropped due to massive batch OOMing the server
                if current_batch > 1:
                    logger.warning(f"Ollama connection dropped on batch size {current_batch}, halving and retrying...")
                    current_batch = max(1, current_batch // 2)
                    import time
                    time.sleep(2) # Give Ollama a second to recover
                    continue
                logger.error(f"Ollama connection error: {e}")
                raise RuntimeError(f"Ollama embedding connection failed: {e}") from e
                
            except Exception as e:
                logger.error(f"Ollama embedding failed for model {self.model_name}: {e}")
                raise RuntimeError(f"Ollama embedding failed for {self.model_name}: {e}") from e
                
        return np.array(embeddings, dtype=np.float32)

def is_ollama(model_name: str) -> bool:
    return str(model_name).startswith("ollama/")



