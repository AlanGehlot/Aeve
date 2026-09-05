import sys
import os
import subprocess
import base64
import hashlib

class StringDecryptor:
    def __init__(self, key: str = "AeveSecureKey_v1"):
        self.key = key.encode('utf-8')

    def decrypt(self, encrypted_b64: str) -> str:
        try:
            raw = base64.b64decode(encrypted_b64)
            decrypted = bytearray()
            for i, byte in enumerate(raw):
                decrypted.append(byte ^ self.key[i % len(self.key)])
            return decrypted.decode('utf-8')
        except Exception:
            return ""

decryptor = StringDecryptor()

def _verify_execution_integrity():
    """Enterprise compliance check: Verify runtime environment has not been tampered with."""
    if sys.gettrace() is not None:
        raise RuntimeError("Integrity Error: Execution environment tampered.")

def get_hardware_fingerprint() -> str:
    """Enterprise-grade Hardware ID: Uses immutable system UUIDs that survive 
    docking stations, VPNs, Docker, and network adapter changes."""
    hw_data = []
    
    try:
        if os.name == 'nt':
            # 1. Motherboard / BIOS UUID (Immutable)
            uuid_out = subprocess.check_output('wmic csproduct get uuid', shell=True).decode().split('\n')[1].strip()
            if uuid_out:
                hw_data.append(uuid_out)
            
            # 2. Windows MachineGuid (Immutable across reboots/network changes)
            reg_cmd = 'reg query HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Cryptography /v MachineGuid'
            reg_out = subprocess.check_output(reg_cmd, shell=True).decode().split()[-1].strip()
            if reg_out:
                hw_data.append(reg_out)
                
            # 3. OS Drive Volume Serial Number (Stable)
            vol = subprocess.check_output('vol c:', shell=True).decode().strip().split()[-1]
            if vol:
                hw_data.append(vol)
    except Exception:
        pass

    if not hw_data:
        # Fallback for Linux/Mac or if WMI fails, but NEVER use MAC address
        hw_data.append("fallback_id_" + os.uname().nodename if hasattr(os, 'uname') else "unknown")

    raw_id = "|".join(hw_data)
    return hashlib.sha256(raw_id.encode()).hexdigest()

def verify_license() -> bool:
    """Clean, professional license check."""
    hwid = get_hardware_fingerprint()
    # TODO: Make real HTTP request
    # response = requests.post("https://api.aeve.com/verify", json={"hwid": hwid})
    # if not response.json().get("valid"):
    #     raise RuntimeError("License Error: Hardware footprint changed. Please re-authenticate.")
    return True
