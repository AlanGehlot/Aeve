# middleware.py — another noise file
class RateLimiter:
    def __init__(self, max_requests=100, window=60):
        self.max_requests = max_requests
        self.window = window
        self._counts = {}

    def check(self, ip):
        count = self._counts.get(ip, 0)
        if count >= self.max_requests:
            return False
        self._counts[ip] = count + 1
        return True

    def reset(self):
        self._counts.clear()

class CSRFProtection:
    def __init__(self, secret):
        self.secret = secret

    def generate_token(self, session_id):
        import hashlib
        return hashlib.sha256(f"{self.secret}:{session_id}".encode()).hexdigest()

    def validate_token(self, session_id, token):
        return self.generate_token(session_id) == token

class RequestLogger:
    def __init__(self):
        self.logs = []

    def log(self, method, path, status):
        self.logs.append({"method": method, "path": path, "status": status})

    def get_recent(self, n=10):
        return self.logs[-n:]
