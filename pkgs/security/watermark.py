import os
import sys
import json
import uuid
import socket
import base64

# Marker to easily find the payload at the end of the binary
MAGIC_MARKER = b"---AEVE_DRM_V1---"

def get_machine_fingerprint() -> dict:
    """Collects hardware and OS identifiers to fingerprint the machine."""
    return {
        "mac_address": ':'.join(['{:02x}'.format((uuid.getnode() >> ele) & 0xff) 
                                 for ele in range(0,8*6,8)][::-1]),
        "hostname": socket.gethostname(),
        "platform": sys.platform
    }

def simple_encrypt(data: str, key: str) -> bytes:
    """
    A basic XOR encryption for the watermark payload. 
    (In a strict production environment, replace this with cryptography.fernet or AES).
    """
    key_bytes = key.encode('utf-8')
    data_bytes = data.encode('utf-8')
    encrypted = bytearray()
    for i, byte in enumerate(data_bytes):
        encrypted.append(byte ^ key_bytes[i % len(key_bytes)])
    return base64.b64encode(encrypted)

def inject_watermark(target_binary_path: str, master_key: str):
    """
    Generates the machine fingerprint and appends it to the target executable.
    This is an EOF (End-of-File) overlay injection. It does not affect the
    executable's ability to run, but stays attached if the file is copied.
    """
    if not os.path.exists(target_binary_path):
        raise FileNotFoundError(f"Target binary not found: {target_binary_path}")
        
    fingerprint = get_machine_fingerprint()
    payload = json.dumps(fingerprint)
    encrypted_payload = simple_encrypt(payload, master_key)
    
    # Append to the binary
    with open(target_binary_path, 'ab') as f:
        f.write(b"\n" + MAGIC_MARKER + b"\n")
        f.write(encrypted_payload)
        f.write(b"\n" + MAGIC_MARKER + b"\n")
        
    print(f"[+] Watermark successfully injected into {target_binary_path}")

if __name__ == "__main__":
    # Example usage
    if len(sys.argv) == 3:
        inject_watermark(sys.argv[1], sys.argv[2])
    else:
        print("Usage: python watermark.py <target_file> <master_key>")
