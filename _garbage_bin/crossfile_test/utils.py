# utils.py — totally irrelevant noise file
import hashlib
import time

def hash_string(s):
    return hashlib.sha256(s.encode()).hexdigest()

def timestamp():
    return int(time.time())

def format_date(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))

def clamp(value, lo, hi):
    return max(lo, min(hi, value))

def retry(func, attempts=3):
    for i in range(attempts):
        try:
            return func()
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(0.1 * (i + 1))
