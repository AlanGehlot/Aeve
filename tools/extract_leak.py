import os
import sys
import json
import base64

MAGIC_MARKER = b"---AEVE_DRM_V1---"

def simple_decrypt(encrypted_b64: bytes, key: str) -> str:
    key_bytes = key.encode('utf-8')
    encrypted = base64.b64decode(encrypted_b64)
    decrypted = bytearray()
    for i, byte in enumerate(encrypted):
        decrypted.append(byte ^ key_bytes[i % len(key_bytes)])
    return decrypted.decode('utf-8')

def extract_watermark(leaked_binary_path: str, master_key: str):
    if not os.path.exists(leaked_binary_path):
        print(f"File not found: {leaked_binary_path}")
        return
        
    with open(leaked_binary_path, 'rb') as f:
        content = f.read()
        
    # Find the markers
    start_idx = content.rfind(MAGIC_MARKER)
    if start_idx == -1:
        print("[-] No DRM watermark found in this file.")
        return
        
    # The payload is between the last two markers
    first_idx = content.rfind(MAGIC_MARKER, 0, start_idx - 1)
    if first_idx == -1:
        print("[-] Corrupted DRM watermark structure.")
        return
        
    # Extract the payload bytes
    # format is: MAGIC_MARKER + \n + payload + \n + MAGIC_MARKER
    payload_start = first_idx + len(MAGIC_MARKER) + 1
    payload_end = start_idx - 1
    
    encrypted_payload = content[payload_start:payload_end]
    
    try:
        decrypted_json = simple_decrypt(encrypted_payload, master_key)
        fingerprint = json.loads(decrypted_json)
        print("[+] Successfully extracted and decrypted watermark!")
        print(json.dumps(fingerprint, indent=4))
    except Exception as e:
        print(f"[-] Failed to decrypt watermark. Wrong master key or corrupted payload: {e}")

if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python extract_leak.py <path_to_leaked_file> <master_key>")
        sys.exit(1)
        
    extract_watermark(sys.argv[1], sys.argv[2])
