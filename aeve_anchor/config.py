import os
import json

class Config:
    _instance = None
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(Config, cls).__new__(cls)
            cls._instance._load()
        return cls._instance
        
    def _load(self):
        config_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "settings.json")
        if os.path.exists(config_path):
            with open(config_path, "r") as f:
                self._data = json.load(f)
        else:
            self._data = {
                "models": {
                    "router_model": "gemini/gemini-3.5-flash",
                    "flagship_model": "gemini/gemini-3.1-pro"
                },
                "context": {
                    "max_nested_functions": 25
                }
            }
            
    @property
    def fast_llm(self) -> str:
        return self._data.get("models", {}).get("router_model", "gemini/gemini-3.5-flash")
        
    @property
    def main_llm(self) -> str:
        return self._data.get("models", {}).get("flagship_model", "gemini/gemini-3.1-pro")
        
    @property
    def max_nested_functions(self) -> int:
        # 25, not 10: with relevance ranking the extra slots are nearly free in tokens
        # (measured) and stop a function's real dependencies being truncated out.
        return self._data.get("context", {}).get("max_nested_functions", 25)
