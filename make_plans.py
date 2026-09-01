"""
make_plans — stand in for the query-planning LLM, without being able to cheat.

WHAT THIS IS
    `query_plan_prompt` asks a model for two things a retriever cannot produce
    for itself: DEVELOPER VOCABULARY for what the user described, and a PRIOR
    over which files matter. Measured on the shelly case, those are worth rank
    30 -> 3 and 3 -> 1 respectively. Until something emits them, both are dead
    plumbing.

    This is a deterministic, auditable stand-in so the mechanism can be
    measured today. A real model would do better on the terms; nothing here
    needs a network call.

WHY IT CANNOT CHEAT -- this is the point, and it is structural, not a promise:

    * It reads ONLY `symptom` (or `symptoms[style]`) from each case. The
      `file`, `qname` and `line` fields are never touched. Run it with those
      keys deleted and the output is identical.
    * It keys its output by SHA1 OF THE SYMPTOM, so it never even needs a name
      for the thing it is planning for.
    * Its whole view of the codebase is a directory walk -- the same listing a
      model would be handed in the prompt.

    So the priors below are genuine predictions from a user's sentence, not a
    lookup of where the bugs were planted.

    python make_plans.py D:\\ha_core cases.json --out plans.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import code2english as c2e  # noqa: E402

#: What a Home Assistant developer calls the thing behind each platform. This
#: is prior knowledge about the framework -- the same thing a model brings --
#: not knowledge about where any bug is.
PLATFORM_TERMS = {
    "binary_sensor": "entity description device class is on binary sensor state",
    "sensor": "entity description native value state class unit of measurement",
    "select": "current option options select option entity description",
    "switch": "turn on turn off is on entity description",
    "climate": "hvac mode target temperature climate entity supported features",
    "fan": "percentage set percentage speed count preset mode",
    "cover": "current position open close tilt cover entity",
    "light": "brightness color mode turn on supported color modes",
    "number": "native value native min native max step entity description",
    "text": "native value pattern set value entity description",
    "update": "installed version latest version install",
    "valve": "current position open close valve entity",
    "event": "event types async handle event",
    "button": "async press button entity description",
    "camera": "camera image async camera image stream",
    "media_player": "media player state supported features play pause",
    "lock": "is locked lock unlock",
    "config_flow": "async step user validate input config entry data schema",
    "coordinator": "async update data data update coordinator refresh",
    "__init__": "async setup entry async unload entry config entry "
                "forward entry setups runtime data",
    "entity": "entity description attribute coordinator key sub key",
    "diagnostics": "diagnostics config entry redact",
    "services": "async register service service call schema",
    "utils": "helper get device info",
}

#: What the user's DESCRIPTION OF THE EFFECT implies about the code. Keyed by a
#: phrase that appears in the report, not by the bug kind -- the planner is not
#: told which kind it is.
EFFECT_TERMS = [
    ("nothing is configured", "restore state last state async added to hass "
                              "available coordinator config entry"),
    ("reports off", "is on state available return true false"),
    ("never shows as enabled", "is on state available return true false"),
    ("some other setting", "entity description key sub key translation key "
                           "device class attribute"),
    ("off by one", "range index length count boundary slice offset"),
    ("returns immediately", "await async coroutine client fetch"),
    ("object instead", "await async coroutine client fetch"),
    ("crashes instead", "except exception try error handle raise"),
    ("unhandled error", "except exception try error handle raise"),
    ("out by one", "timedelta offset delta period interval plus minus"),
    ("wrong direction", "timedelta offset delta period interval plus minus"),
]

GENERIC = "entity coordinator config entry hass device attribute state description"


def platforms_of(root: str) -> set:
    """Every file basename that appears under the tree -- the planner's whole
    view of what kinds of thing exist."""
    out = set()
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in c2e.SKIP_DIRS]
        for f in fns:
            if f.endswith(".py"):
                out.add(f[:-3])
    return out


def components_of(root: str) -> set:
    base = os.path.join(root, "homeassistant", "components")
    if not os.path.isdir(base):
        base = root
    return {d for d in os.listdir(base)
            if os.path.isdir(os.path.join(base, d))} if os.path.isdir(base) else set()


def plan_for(symptom: str, components: set, platforms: set) -> dict:
    """Predict terms and a file prior from ONE SENTENCE plus a directory list.

    Deliberately conservative on the prior. `prior_boost` floors at 0.85 so a
    wrong guess costs little, but a planner that confidently rules folders out
    is still the failure mode worth avoiding: unmentioned components are simply
    left absent (treated as 0.5), never pushed down.
    """
    low = " " + re.sub(r"[^a-z0-9]+", " ", symptom.lower()) + " "
    words = set(low.split())

    # which component is the user talking about? match multi-word names too
    comp = None
    for c in sorted(components, key=len, reverse=True):
        spaced = c.replace("_", " ")
        if f" {spaced} " in low or f" {c} " in low:
            comp = c
            break

    # which platform(s)? "binary sensor" -> binary_sensor
    hit_plats = []
    for p in sorted(platforms, key=len, reverse=True):
        spaced = p.replace("_", " ")
        if len(p) > 3 and (f" {spaced} " in low or f" {p} " in low):
            hit_plats.append(p)

    terms = [GENERIC]
    for p in hit_plats[:3]:
        if p in PLATFORM_TERMS:
            terms.append(PLATFORM_TERMS[p])
    for needle, extra in EFFECT_TERMS:
        if needle in low:
            terms.append(extra)
    if not hit_plats:
        # no platform named: the report is vague, so hedge across the ones a
        # user is most likely to be looking at rather than guessing one.
        terms.append(PLATFORM_TERMS["__init__"])
        terms.append(PLATFORM_TERMS["entity"])

    prior = {}
    if comp:
        prior[f"components/{comp}/"] = 0.9
        for p in hit_plats[:3]:
            prior[f"components/{comp}/{p}.py"] = 0.95
    seen, flat = set(), []
    for chunk in terms:
        for w in chunk.split():
            if w not in seen:
                seen.add(w)
                flat.append(w)
    return {"terms": flat, "prior": prior,
            "_guessed": {"component": comp, "platforms": hit_plats[:3]}}


def key_of(symptom: str) -> str:
    return hashlib.sha1(symptom.strip().encode("utf-8")).hexdigest()[:12]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("cases")
    ap.add_argument("--style", default="terse",
                    choices=("terse", "user", "dev", "vague"))
    ap.add_argument("--out", default="plans.json")
    a = ap.parse_args()

    cases = json.load(open(a.cases, encoding="utf-8"))
    comps, plats = components_of(a.root), platforms_of(a.root)
    print(f"planner sees {len(comps)} components and {len(plats)} file kinds; "
          f"it does NOT see the `file` or `qname` of any case\n")

    plans, named = {}, 0
    for c in cases:
        sym = (c.get("symptoms", {}).get(a.style) or c.get("symptom") or "")
        if not sym:
            continue
        p = plan_for(sym, comps, plats)
        named += bool(p["_guessed"]["component"])
        plans[key_of(sym)] = p
        g = p["_guessed"]
        print(f"  {sym[:64]:<66} -> {g['component'] or '?'}"
              f"{'/' + ','.join(g['platforms']) if g['platforms'] else ''}")
    json.dump(plans, open(a.out, "w", encoding="utf-8"), indent=1)
    print(f"\nwrote {a.out}: {len(plans)} plan(s), "
          f"{named} with an identified component")


if __name__ == "__main__":
    main()
