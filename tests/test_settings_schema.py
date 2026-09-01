"""
Every documented setting is actually loaded.

`settings.example.json` shipped a `behaviour` block with eight keys and
`config.py` loaded three. `verify`, `verify_max_rounds`, `git_auto_commit`,
`checkpoints` and `plan_gate` had zero occurrences in config.py while core.py
read all of them via `getattr(config, key, default)` — which cannot distinguish
"the user set it" from "the loader never had that key", so every one silently
returned its default. The README promised `git_auto_commit: false` stops
auto-commit; a UI tooltip repeated it; it did not.

Separately, `SettingsUpdate` omitted `behaviour` entirely, so the settings UI
could POST an approval tier, get a 200, and have it discarded.

These are the tests that would have caught both.
"""
import json
import os

import pytest

import settings_schema as S
from config import ModelConfig


def test_every_setting_has_a_field_on_modelconfig():
    cfg = ModelConfig()
    missing = [s.path for s in S.SETTINGS if not hasattr(cfg, s.attr)]
    assert not missing, f"declared in the schema but no ModelConfig field: {missing}"


def test_defaults_agree_with_modelconfig():
    """A default in two places is a default that will disagree in one of them."""
    cfg = ModelConfig()
    drift = [(s.path, s.default, getattr(cfg, s.attr))
             for s in S.SETTINGS if getattr(cfg, s.attr) != s.default]
    assert not drift, f"schema default != ModelConfig default: {drift}"


def test_every_key_in_the_shipped_example_is_loaded():
    """The exact failure: eight keys shipped, three loaded."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(here, "settings.example.json")
    doc = json.load(open(path, encoding="utf-8"))

    known = {s.path for s in S.SETTINGS}
    unloaded = []
    for section, body in doc.items():
        if section in S.PASSTHROUGH_SECTIONS or not isinstance(body, dict):
            continue
        for key in body:
            if f"{section}.{key}" not in known:
                unloaded.append(f"{section}.{key}")
    assert not unloaded, (
        f"settings.example.json ships keys nothing loads: {unloaded}")


def test_round_trip_every_setting():
    """Set every setting to a non-default value and prove it lands."""
    doc = {}
    expected = {}
    for s in S.SETTINGS:
        if s.kind is S.BOOL:
            v = not s.default
        elif s.kind is S.INT:
            lo = s.lo if s.lo is not None else 0
            hi = s.hi if s.hi is not None else 10
            v = hi if s.default != hi else lo
        elif s.kind is S.CHOICE:
            v = next(c for c in s.choices if c != s.default)
        else:
            v = "round-trip-probe"
        doc.setdefault(s.section, {})[s.key] = v
        expected[s.attr] = v

    cfg = ModelConfig()
    applied = S.apply(cfg, doc)
    assert applied == len(S.SETTINGS)
    wrong = {a: (getattr(cfg, a), v) for a, v in expected.items()
             if getattr(cfg, a) != v}
    assert not wrong, f"set but not applied (got, wanted): {wrong}"


def test_invalid_values_are_rejected_not_coerced():
    cfg = ModelConfig()
    rejected = []
    S.apply(cfg, {"behaviour": {"auto_approve": "banana",
                                "rate_limit_rpm": "twelve",
                                "checkpoints": "yes"}},
            on_reject=lambda s, v: rejected.append(s.path))
    assert sorted(rejected) == ["behaviour.auto_approve",
                                "behaviour.checkpoints",
                                "behaviour.rate_limit_rpm"]
    assert cfg.auto_approve == "off"
    assert cfg.rate_limit_rpm == 0
    assert cfg.checkpoints is True


def test_int_settings_are_clamped_not_rejected():
    cfg = ModelConfig()
    S.apply(cfg, {"behaviour": {"rate_limit_rpm": 99999,
                                "verify_max_rounds": -4}})
    assert cfg.rate_limit_rpm == 600
    assert cfg.verify_max_rounds == 0


def test_settings_update_model_covers_every_section():
    """The HTTP layer must accept every section the loader understands."""
    from aeve_server import SettingsUpdate
    fields = set(SettingsUpdate.model_fields)
    need = set(S.SECTIONS) | set(S.PASSTHROUGH_SECTIONS)
    assert need <= fields, f"POST body would drop: {sorted(need - fields)}"


def test_behaviour_survives_the_http_model():
    """The specific regression: an approval tier POSTed and silently dropped."""
    from aeve_server import SettingsUpdate
    body = SettingsUpdate(behaviour={"auto_approve": "workspace"})
    dumped = {k: v for k, v in body.model_dump(exclude_none=True).items()}
    assert dumped.get("behaviour") == {"auto_approve": "workspace"}


def test_example_file_matches_the_schema_exactly():
    """settings.example.json is generated; drift means someone hand-edited it."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    on_disk = json.load(open(os.path.join(here, "settings.example.json"),
                             encoding="utf-8"))
    generated = S.example_document()
    for section, body in generated.items():
        if not isinstance(body, dict):
            continue
        assert on_disk.get(section) == body, (
            f"settings.example.json[{section}] is stale — regenerate it from "
            f"settings_schema.example_document()")
