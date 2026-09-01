import time
import os
from aeve_anchor.markers import _get_parser
from aeve_anchor.symbol_table import SymbolTable

TARGET_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stress_target.py")

def main():
    with open(TARGET_FILE, 'r', encoding='utf-8') as f:
        source = f.read()
    source_bytes = source.encode('utf-8')
    
    parser = _get_parser('python')
    
    # Warm up
    parser.parse(source_bytes)
    
    # 1. Profile raw parser.parse
    start = time.perf_counter()
    iters = 100
    for _ in range(iters):
        parser.parse(source_bytes)
    end = time.perf_counter()
    
    avg_parse_ms = ((end - start) / iters) * 1000
    print(f"Raw parser.parse() avg time: {avg_parse_ms:.3f} ms")
    
    # 2. Profile full SymbolTable build (parse + tree walk)
    start = time.perf_counter()
    for _ in range(iters):
        table = SymbolTable(source, 'python')
    end = time.perf_counter()
    
    avg_symbol_ms = ((end - start) / iters) * 1000
    print(f"Full SymbolTable build avg time: {avg_symbol_ms:.3f} ms")

if __name__ == "__main__":
    main()
