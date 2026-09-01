"""
At-rest encryption tests: the secret store itself, the settings.json API-key
migration, and the encrypted local API token.

These pin the security properties the login/secrets work claims to deliver:
values written to disk carry the enc1: envelope, plaintext legacy values are
migrated instead of rejected, and an undecryptable blob reads as UNSET —
never as ciphertext handed to a provider as if it were a key.

Everything runs on the Fernet backend (Linux CI has no DPAPI); each test
isolates the key file in tmp_path by repointing the module's app dir and
resetting its cache.
"""
import json
import os
from pathlib import Path

import pytest

import secretstore


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    """Point secretstore's key file into tmp and reset its cached Fernet."""
    monkeypatch.setattr(secretstore, "_app_dir", lambda: tmp_path)
    monkeypatch.setattr(secretstore, "_FERNET", None)
    monkeypatch.setattr(secretstore, "_FERNET_TRIED", False)
    yield tmp_path
    # do not leak the cached Fernet built from the tmp key into other tests
    secretstore._FERNET = None
    secretstore._FERNET_TRIED = False


# --------------------------------------------------------------------------- #
# The store itself
# --------------------------------------------------------------------------- #

def test_roundtrip_and_envelope(isolated_store):
    secret = "sk-or-v1-abc123DEF456"
    enc = secretstore.encrypt(secret)
    assert enc != secret
    assert enc.startswith("enc1:fernet:")
    assert secretstore.is_encrypted(enc)
    assert secret not in enc                      # no plaintext leaks through
    assert secretstore.decrypt(enc) == secret


def test_never_double_encrypts(isolated_store):
    enc = secretstore.encrypt("value")
    assert secretstore.encrypt(enc) == enc


def test_plaintext_passes_through_decrypt(isolated_store):
    # migration path: pre-encryption settings files keep working
    assert secretstore.decrypt("sk-plain-key") == "sk-plain-key"
    assert secretstore.decrypt("") == ""


def test_unknown_scheme_reads_as_unset(isolated_store):
    assert secretstore.decrypt("enc1:rot13:abcdef") == ""


def test_wrong_key_reads_as_unset(isolated_store):
    enc = secretstore.encrypt("secret-value")
    # simulate the key file being lost/regenerated
    (isolated_store / "secret.key").unlink()
    secretstore._FERNET = None
    secretstore._FERNET_TRIED = False
    assert secretstore.decrypt(enc) == ""         # unset, never ciphertext


def test_key_file_created_once_with_tight_perms(isolated_store):
    secretstore.encrypt("x")
    key_path = isolated_store / "secret.key"
    assert key_path.exists()
    if os.name == "posix":
        assert (key_path.stat().st_mode & 0o777) == 0o600
    first = key_path.read_bytes()
    secretstore.encrypt("y")
    assert key_path.read_bytes() == first         # stable across calls


def test_protect_bytes_roundtrip(isolated_store):
    raw = b"\x00\x01binary key material\xff"
    blob = secretstore.protect_bytes(raw)
    assert blob != raw
    assert blob.startswith(b"enc1:")
    assert secretstore.unprotect_bytes(blob) == raw
    # legacy raw bytes pass through
    assert secretstore.unprotect_bytes(raw) == raw


def test_backend_reports_fernet_here(isolated_store):
    assert secretstore.backend() == "fernet"
    assert secretstore.protects_at_rest()


# --------------------------------------------------------------------------- #
# settings.json migration (config._encrypt_api_keys_in_place)
# --------------------------------------------------------------------------- #

def test_settings_migration_encrypts_only_real_keys(isolated_store, tmp_path):
    import config
    sp = tmp_path / "settings.json"
    sp.write_text(json.dumps({
        "models": {"router_model": "m"},
        "api_keys": {
            "GEMINI_API_KEY": "AIza-real-key",
            "OPENAI_API_KEY": "",
            "TEMPLATE": "your_api_key_here",
        },
    }), encoding="utf-8")

    config._encrypt_api_keys_in_place(sp)

    data = json.loads(sp.read_text(encoding="utf-8"))
    keys = data["api_keys"]
    assert keys["GEMINI_API_KEY"].startswith("enc1:")
    assert "AIza-real-key" not in sp.read_text(encoding="utf-8")
    assert keys["OPENAI_API_KEY"] == ""                 # untouched
    assert keys["TEMPLATE"] == "your_api_key_here"      # untouched
    assert data["models"] == {"router_model": "m"}      # rest preserved
    assert secretstore.decrypt(keys["GEMINI_API_KEY"]) == "AIza-real-key"


def test_settings_migration_idempotent(isolated_store, tmp_path):
    import config
    sp = tmp_path / "settings.json"
    sp.write_text(json.dumps({"api_keys": {"K": "value"}}), encoding="utf-8")
    config._encrypt_api_keys_in_place(sp)
    once = json.loads(sp.read_text(encoding="utf-8"))["api_keys"]["K"]
    config._encrypt_api_keys_in_place(sp)               # second run: no-op
    twice = json.loads(sp.read_text(encoding="utf-8"))["api_keys"]["K"]
    assert once == twice
    assert secretstore.decrypt(twice) == "value"


# --------------------------------------------------------------------------- #
# update_settings encrypts new keys on the way in
# --------------------------------------------------------------------------- #

def test_update_settings_stores_new_keys_encrypted(isolated_store, tmp_path,
                                                   monkeypatch):
    import aeve_api
    # update_settings resolves settings.json from the module's __file__ at
    # call time — point it into tmp so the REAL method runs against a scratch
    # file, engine reload stubbed out.
    monkeypatch.setattr(aeve_api, "__file__", str(tmp_path / "aeve_api.py"))
    monkeypatch.setattr(aeve_api.AeveAPI, "_reload_agent",
                        lambda self: None)
    sp = tmp_path / "settings.json"
    sp.write_text(json.dumps({"api_keys": {"OLD": "enc1:fernet:keepme"}}),
                  encoding="utf-8")

    api = aeve_api.AeveAPI.__new__(aeve_api.AeveAPI)    # no engine boot
    api.update_settings({"api_keys": {
        "NEW_KEY": "sk-live-123",
        "OLD": aeve_api.AeveAPI.KEY_MASK,               # unchanged sentinel
    }})
    stored = json.loads(sp.read_text(encoding="utf-8"))["api_keys"]
    assert stored["NEW_KEY"].startswith("enc1:")
    assert secretstore.decrypt(stored["NEW_KEY"]) == "sk-live-123"
    assert "sk-live-123" not in sp.read_text(encoding="utf-8")
    assert stored["OLD"] == "enc1:fernet:keepme"        # mask kept stored value


# --------------------------------------------------------------------------- #
# API token file is encrypted at rest
# --------------------------------------------------------------------------- #

def test_api_token_file_encrypted(isolated_store, tmp_path, monkeypatch):
    import security
    monkeypatch.delenv(security.TOKEN_ENV, raising=False)
    tok = security.get_or_create_token(tmp_path / "appdir")
    assert tok and len(tok) > 20
    stored = (tmp_path / "appdir" / "api_token").read_text(encoding="utf-8")
    assert stored.startswith("enc1:")
    assert tok not in stored

    # a fresh process (env cleared) reads the same token back
    monkeypatch.delenv(security.TOKEN_ENV, raising=False)
    assert security.get_or_create_token(tmp_path / "appdir") == tok


def test_api_token_legacy_plaintext_migrates(isolated_store, tmp_path,
                                             monkeypatch):
    import security
    monkeypatch.delenv(security.TOKEN_ENV, raising=False)
    appdir = tmp_path / "appdir"
    appdir.mkdir(parents=True)
    (appdir / "api_token").write_text("legacy-plaintext-token",
                                      encoding="utf-8")
    tok = security.get_or_create_token(appdir)
    assert tok == "legacy-plaintext-token"              # token survives
    stored = (appdir / "api_token").read_text(encoding="utf-8")
    assert stored.startswith("enc1:")                   # file no longer plain
    assert secretstore.decrypt(stored) == tok


def test_api_token_undecryptable_mints_fresh(isolated_store, tmp_path,
                                             monkeypatch):
    import security
    monkeypatch.delenv(security.TOKEN_ENV, raising=False)
    appdir = tmp_path / "appdir"
    appdir.mkdir(parents=True)
    # a blob from "another machine": valid envelope, wrong key
    (appdir / "api_token").write_text(
        "enc1:fernet:gAAAAABnot-a-real-token", encoding="utf-8")
    tok = security.get_or_create_token(appdir)
    assert tok                                          # app still boots
    stored = (appdir / "api_token").read_text(encoding="utf-8")
    assert secretstore.decrypt(stored) == tok
