"""
Local authentication for the Aeve desktop app.

A login gate with three methods — Google OAuth, email/password, and enterprise
SSO. Email/password is fully local and functional; Google and enterprise are
placeholders that return "not configured" until real credentials / an IdP are
wired in (see google_login / enterprise_login).

SECURITY
--------
* Passwords are NEVER stored. We keep a PBKDF2-HMAC-SHA256 hash with a random
  per-user salt and a high iteration count (verified in constant time).
* The user store and the saved session are ENCRYPTED AT REST with Fernet
  (AES-128-CBC + HMAC-SHA256) when the `cryptography` package is available; the
  key lives in ~/.aeve/auth.key with 0600 perms. Without cryptography we fall
  back to a plaintext-JSON store — which still holds only salts and hashes, no
  recoverable secrets — and log a recommendation to install it.
* The "database" is a placeholder: users live in one encrypted local file. To
  move to a real database, reimplement _UserStore.get / .put / .exists.

"Make it save": a successful login writes an encrypted session file with an
expiry, so the user stays logged in across restarts until it lapses or they log
out. Because Aeve is a single-user local app whose HTTP API is already gated by
the per-session AEVE_TOKEN, the persisted session is the source of truth; the
client does not have to hold a bearer token.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from memory.logger import get_logger

logger = get_logger(__name__)

# ---- storage location -------------------------------------------------------
# Path.home()/".aeve" mirrors bootstrap.get_app_dir(); duplicated to avoid an
# import cycle, exactly like memory/logger.py does.
_APP_DIR = Path.home() / ".aeve"
_KEY_FILE = _APP_DIR / "auth.key"
_USERS_FILE = _APP_DIR / "auth_users.dat"
_SESSION_FILE = _APP_DIR / "auth_session.dat"

_PBKDF2_ITERS = 240_000
_SESSION_TTL = 30 * 24 * 3600          # 30 days
_LOCK = threading.RLock()

# ---- encryption at rest -----------------------------------------------------
try:
    from cryptography.fernet import Fernet, InvalidToken
    _HAVE_CRYPTO = True
except Exception:                       # pragma: no cover - optional dependency
    Fernet = None
    InvalidToken = Exception
    _HAVE_CRYPTO = False
    logger.warning(
        "python 'cryptography' not installed — the auth store will not be "
        "encrypted at rest (it still holds only salted password hashes, never "
        "plaintext). Run `pip install cryptography` to enable encryption.")

_FERNET = None


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)           # no-op-ish on Windows, harmless
    except OSError:
        pass


def _fernet():
    """Load or create the Fernet key (0600). None when cryptography is absent."""
    global _FERNET
    if not _HAVE_CRYPTO:
        return None
    if _FERNET is not None:
        return _FERNET
    _APP_DIR.mkdir(parents=True, exist_ok=True)
    try:
        # On Windows the key file itself is DPAPI-wrapped (secretstore), so a
        # copied ~/.aeve directory is useless to another account. Elsewhere the
        # key stays raw-0600 — wrapping it with a Fernet key on the same disk
        # would add a failure mode without adding protection.
        def _wrap(raw: bytes) -> bytes:
            try:
                import secretstore
                if secretstore.backend() == "dpapi":
                    return secretstore.protect_bytes(raw)
            except Exception:
                pass
            return raw

        def _unwrap(blob: bytes) -> bytes:
            try:
                import secretstore
                out = secretstore.unprotect_bytes(blob)
                if out is None:
                    raise ValueError("auth key is DPAPI-wrapped for a "
                                     "different user/machine")
                return out
            except ImportError:
                return blob

        if _KEY_FILE.exists():
            stored = _KEY_FILE.read_bytes()
            key = _unwrap(stored).strip()
            # migrate a legacy RAW key file to wrapped storage on Windows.
            # (Only when the stored form is raw — DPAPI blobs are
            # non-deterministic, so re-wrapping an already-wrapped file
            # would rewrite it on every load.)
            already_wrapped = stored.strip().startswith(b"enc1:")
            wrapped = _wrap(key) if not already_wrapped else stored
            if not already_wrapped and wrapped != key:
                tmp = _KEY_FILE.with_suffix(".tmp")
                tmp.write_bytes(wrapped)
                _chmod_600(tmp)
                os.replace(tmp, _KEY_FILE)
                _chmod_600(_KEY_FILE)
        else:
            key = Fernet.generate_key()
            _KEY_FILE.write_bytes(_wrap(key))
            _chmod_600(_KEY_FILE)
        _FERNET = Fernet(key)
    except Exception as e:
        logger.error(f"could not initialise auth encryption key: {e}")
        _FERNET = None
    return _FERNET


def _write_secure(path: Path, obj: Any) -> None:
    """Serialize obj to JSON and write it, encrypted when possible, atomically."""
    _APP_DIR.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(obj).encode("utf-8")
    f = _fernet()
    blob = f.encrypt(raw) if f else raw
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(blob)
    _chmod_600(tmp)
    os.replace(tmp, path)               # atomic
    _chmod_600(path)


def _read_secure(path: Path) -> Optional[Any]:
    """Read + decrypt a file written by _write_secure. None if missing/corrupt."""
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    f = _fernet()
    try:
        raw = f.decrypt(blob) if f else blob
        return json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError, json.JSONDecodeError) as e:
        logger.warning(f"auth file {path.name} unreadable ({type(e).__name__}); ignoring")
        return None


# ---- password hashing -------------------------------------------------------
def hash_password(password: str) -> Dict[str, Any]:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERS)
    return {"algo": "pbkdf2_sha256", "iters": _PBKDF2_ITERS,
            "salt": salt.hex(), "hash": dk.hex()}


def verify_password(password: str, rec: Dict[str, Any]) -> bool:
    try:
        salt = bytes.fromhex(rec["salt"])
        iters = int(rec.get("iters", _PBKDF2_ITERS))
        expected = bytes.fromhex(rec["hash"])
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return hmac.compare_digest(dk, expected)      # constant-time
    except Exception:
        return False


# ---- placeholder user "database" -------------------------------------------
# Encrypted local file keyed by lowercased email. Swap these three methods for a
# real database and the rest of the module is unchanged.
class _UserStore:
    def _load(self) -> Dict[str, Any]:
        return _read_secure(_USERS_FILE) or {}

    def exists(self, email: str) -> bool:
        return email.lower() in self._load()

    def get(self, email: str) -> Optional[Dict[str, Any]]:
        return self._load().get(email.lower())

    def put(self, email: str, record: Dict[str, Any]) -> None:
        data = self._load()
        data[email.lower()] = record
        _write_secure(_USERS_FILE, data)


_users = _UserStore()

_EMAIL_RE_OK = lambda e: isinstance(e, str) and "@" in e and "." in e.split("@")[-1] and len(e) <= 254


def _public_user(email: str, method: str) -> Dict[str, Any]:
    name = email.split("@")[0].replace(".", " ").replace("_", " ").title()
    return {"email": email, "name": name, "method": method}


# ---- session ---------------------------------------------------------------
# "Remember this device" decides where the session lives:
#   remember=True  -> written to the ENCRYPTED session file, so it survives an
#                     app restart (same encryption/DPAPI-wrapping as everything
#                     else here).
#   remember=False -> kept only in this process's memory, and any on-disk
#                     session is removed, so the next launch asks to sign in
#                     again and nothing is left on disk.
_MEMORY_SESSION: Optional[Dict[str, Any]] = None


def _new_session(email: str, method: str, remember: bool = True) -> Dict[str, Any]:
    global _MEMORY_SESSION
    now = int(time.time())
    sess = {"email": email.lower(), "method": method, "created_at": now,
            "expires_at": now + _SESSION_TTL, "remember": bool(remember),
            # token_hash is here so the on-disk file never contains a usable
            # bearer token, only the (one-way) hash of one.
            "token_hash": hashlib.sha256(secrets.token_bytes(32)).hexdigest()}
    with _LOCK:
        if remember:
            _MEMORY_SESSION = None
            _write_secure(_SESSION_FILE, sess)      # encrypted, persists
        else:
            _MEMORY_SESSION = sess                   # this run only
            try:
                _SESSION_FILE.unlink()               # leave nothing on disk
            except OSError:
                pass
    return sess


def current_session() -> Optional[Dict[str, Any]]:
    with _LOCK:
        sess = _MEMORY_SESSION or _read_secure(_SESSION_FILE)
    if not sess:
        return None
    if int(sess.get("expires_at", 0)) < int(time.time()):
        clear_session()
        return None
    return sess


def clear_session() -> None:
    global _MEMORY_SESSION
    with _LOCK:
        _MEMORY_SESSION = None
        try:
            _SESSION_FILE.unlink()
        except OSError:
            pass


def session_user() -> Optional[Dict[str, Any]]:
    sess = current_session()
    if not sess:
        return None
    return _public_user(sess["email"], sess.get("method", "email"))


# ---- public auth API (used by the server endpoints) ------------------------
def email_signup(email: str, password: str, remember: bool = True) -> Dict[str, Any]:
    email = (email or "").strip().lower()      # emails are case-insensitive
    if not _EMAIL_RE_OK(email):
        return {"ok": False, "error": "Enter a valid email address."}
    if len(password or "") < 8:
        return {"ok": False, "error": "Password must be at least 8 characters."}
    with _LOCK:
        if _users.exists(email):
            return {"ok": False, "error": "An account with that email already exists."}
        _users.put(email, {"email": email.lower(),
                           "password": hash_password(password),
                           "created_at": int(time.time())})
    _new_session(email, "email", remember)
    logger.info(f"auth: created account for {email} (remember={bool(remember)})")
    return {"ok": True, "user": _public_user(email, "email")}


def email_login(email: str, password: str, remember: bool = True) -> Dict[str, Any]:
    email = (email or "").strip().lower()
    rec = _users.get(email) if email else None
    # Always run a hash to keep timing uniform whether or not the user exists.
    ok = verify_password(password or "", rec["password"]) if rec else \
        verify_password(password or "", hash_password("x"))
    if not rec or not ok:
        return {"ok": False, "error": "Incorrect email or password."}
    _new_session(email, "email", remember)
    logger.info(f"auth: login for {email} (remember={bool(remember)})")
    return {"ok": True, "user": _public_user(email, "email")}


def google_login(_credential: Optional[str] = None, remember: bool = True) -> Dict[str, Any]:
    """PLACEHOLDER. Wire a real Google OAuth flow here: verify the ID token /
    exchange the auth code, pull the verified email, then call
    _new_session(email, "google", remember)."""
    return {"ok": False, "error": "Google sign-in isn't configured yet.",
            "placeholder": True}


def enterprise_login(domain: Optional[str] = None, remember: bool = True) -> Dict[str, Any]:
    """PLACEHOLDER. Wire your SSO/SAML/OIDC provider here (redirect to the IdP,
    validate the assertion, then call _new_session(email, "sso", remember))."""
    return {"ok": False, "error": "Enterprise SSO isn't configured yet.",
            "placeholder": True, "domain": domain}


def logout() -> Dict[str, Any]:
    clear_session()
    return {"ok": True}


def status() -> Dict[str, Any]:
    """What the login screen polls on boot."""
    user = session_user()
    return {"authenticated": user is not None, "user": user,
            "encrypted_at_rest": _HAVE_CRYPTO,
            "has_users": bool(_users._load())}
