import argparse
import sys
from aeve_anchor.context_bundler import ContextBundler

def count_tokens(text: str) -> int:
    # A standard heuristic: 1 token ~= 4 chars for code
    return len(text) // 4

def main():
    parser = argparse.ArgumentParser(description="Aeve Context Reader CLI")
    parser.add_argument("--file", required=True)
    parser.add_argument("--lang", required=True)
    parser.add_argument("--marker", required=True)
    args = parser.parse_args()
    
    try:
        with open(args.file, "r", encoding="utf-8") as f:
            source = f.read()
            
        try:
            bundler = ContextBundler(source, args.lang)
            context_payload = bundler.build_context([args.marker])
        except ValueError:
            context_payload = f"=== FULL FILE ({args.file}) ===\n{source}\n=== END FULL FILE ===\n\n[NOTICE] Language '{args.lang}' lacks an AST parser. Falling back to full file transmission."
            
        # Also compare what the token count WOULD be if we sent the full file
        full_file_tokens = count_tokens(source)
        payload_tokens = count_tokens(context_payload)
        
        print("=== CONTEXT PAYLOAD START ===")
        print(context_payload)
        print("=== CONTEXT PAYLOAD END ===")
        print(f"\n[TOKEN METRICS]")
        print(f"Full File Tokens (Legacy): {full_file_tokens}")
        print(f"Context Bundler Tokens: {payload_tokens}")
        print(f"Token Savings: {100 - (payload_tokens / max(1, full_file_tokens) * 100):.1f}%")
        
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
