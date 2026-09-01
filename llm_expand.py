"""
llm_expand — THE QUERY EXPANDER, HAND-RUN, AS A CEILING MEASUREMENT.

=============================================================================
  THIS IS A STAND-IN.  WIRE UP A REAL MODEL CALL BEFORE BELIEVING ANYTHING
  THIS ENABLES IN PRODUCTION.
=============================================================================

WHY IT EXISTS
    `code2english.query_plan_prompt()` asks a model for the two things
    retrieval cannot produce for itself:

        1. DEVELOPER VOCABULARY for what the user described in their own
           words ("never shows as enabled" -> `is_on`, `available`,
           `native_value`).
        2. A PRIOR over which files matter, from the directory listing.

    That plumbing has existed for days and has never once been fed, because
    nothing emits a plan. So every number measured so far prices a pipeline
    with the vocabulary stage MISSING, not a pipeline that has one and is bad
    at it. Those are different failures and only one of them is worth fixing.

    The tables below are what a model WOULD emit, written by hand for these 20
    symptoms. Running with them measures the CEILING: what the rest of the
    architecture is worth once the vocabulary gap is closed. If the ceiling is
    low, an expander is not the missing piece and no model call will save it.

WHAT IT IS NOT
    It is not a fallback, not a default, and not `make_plans.py`.
    `make_plans.py` is a deterministic rule engine that generalises badly but
    generalises. This file does not generalise AT ALL -- it is a lookup table
    for twenty exact sentences and produces nothing for a twenty-first. That
    is deliberate: a stand-in that silently half-works on new input is how a
    measurement fixture quietly becomes production behaviour.

HOW IT STAYS HONEST
    The expansions were written from the SYMPTOM TEXT plus a directory listing
    of `homeassistant/components/<named component>/` -- exactly the prompt a
    real expander would receive. The `file`, `qname` and `line` of each case
    were extracted into a separate file and not consulted.

    One leak worth recording, because it would invalidate a run done casually:
    after `plant_bugs.py --revert`, the planted file in each component is the
    ONLY file whose mtime differs from the rest of the checkout. A directory
    listing therefore hands you the answer in a column nobody thinks of as
    data. Do not sort by mtime, and do not give a real expander an listing
    that carries timestamps.

    python llm_expand.py cases.json --style user --out logs\\plans-user.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys

#: The effect vocabulary. Keyed by the phrase the USER writes, valued by what
#: a developer would have called it. This is the half of the plan that no
#: amount of indexing can produce, because the two vocabularies share no
#: tokens -- "returns immediately and looks like an object" and `await` have
#: nothing in common on the page.
#:
#: Deliberately NOT applied by substring search here. Each of the twenty
#: entries below spells out its own terms, so a wrong guess is visible in the
#: table rather than buried in a matcher.

#: symptom -> {"terms": [...], "prior": {path_fragment: weight}}
#:
#: `prior` weights are read by `code2english.prior_boost`, which floors at
#: 0.85 and takes the MOST SPECIFIC matching key. So 0.95 on a single file and
#: 0.9 on its folder means "this file, in this folder, and I am not ruling
#: anything else out". Nothing is ever pushed DOWN: an expander confident
#: enough to demote is an expander that loses cases outright, and the whole
#: point of the floor is that a wrong guess costs a few ranks, not the answer.
TABLE = {
 "My insteon services returns immediately and the value looks wrong, like an "
 "object instead of a real result.": {
    "terms": "await async coroutine service register schema call hass "
             "services setup insteon",
    "prior": {"components/insteon/": 0.9,
              "components/insteon/services.py": 0.95},
 },
 "My tplink omada config flow returns immediately and the value looks wrong, "
 "like an object instead of a real result.": {
    "terms": "await async coroutine validate input step user config entry "
             "data schema omada",
    "prior": {"components/tplink_omada/": 0.9,
              "components/tplink_omada/config_flow.py": 0.95},
 },
 "My season integration always reports off and never shows as enabled no "
 "matter what I do.": {
    "terms": "async setup entry config entry forward entry setups platforms "
             "native value sensor state available season equinox solstice",
    "prior": {"components/season/": 0.9,
              "components/season/__init__.py": 0.9,
              "components/season/sensor.py": 0.9},
 },
 "My klik aan klik uit klik aan klik uit switch behaves as if nothing is "
 "configured, even though it definitely is.": {
    "terms": "async added to hass restore state last state restore entity "
             "available config entry switch turn on turn off is on device",
    "prior": {"components/klikaanklikuit/": 0.9,
              "components/klikaanklikuit/switch.py": 0.95},
 },
 "My esphome esphome fan returns immediately and the value looks wrong, like "
 "an object instead of a real result.": {
    "terms": "await async coroutine set percentage percentage speed count "
             "preset mode fan entity command api client esphome",
    "prior": {"components/esphome/": 0.9,
              "components/esphome/fan.py": 0.95},
 },
 "My blackbird media player behaves as if nothing is configured, even though "
 "it definitely is.": {
    "terms": "setup platform config discovery info add entities platform "
             "schema media player source zone blackbird",
    "prior": {"components/blackbird/": 0.9,
              "components/blackbird/media_player.py": 0.95},
 },
 "My daikin integration behaves as if nothing is configured, even though it "
 "definitely is.": {
    "terms": "async setup entry config entry forward entry setups runtime "
             "data coordinator unload platforms device daikin",
    "prior": {"components/daikin/": 0.9,
              "components/daikin/__init__.py": 0.9,
              "components/daikin/coordinator.py": 0.87},
 },
 "My hardware integration always reports off and never shows as enabled no "
 "matter what I do.": {
    "terms": "async setup websocket api command system status hardware info "
             "board models subscribe connection",
    "prior": {"components/hardware/": 0.9,
              "components/hardware/__init__.py": 0.9,
              "components/hardware/websocket_api.py": 0.9},
 },
 "My tessie select is showing some other setting instead of the right one.": {
    "terms": "current option options select option entity description key "
             "translation key attribute value tessie",
    "prior": {"components/tessie/": 0.9,
              "components/tessie/select.py": 0.95},
 },
 "My enigma2 integration always reports off and never shows as enabled no "
 "matter what I do.": {
    "terms": "state available media player coordinator async setup entry "
             "update config entry device enigma2 box",
    "prior": {"components/enigma2/": 0.9,
              "components/enigma2/__init__.py": 0.9,
              "components/enigma2/media_player.py": 0.9,
              "components/enigma2/coordinator.py": 0.9},
 },
 "My ourgroceries our groceries data update coordinator is showing some "
 "other setting instead of the right one.": {
    "terms": "data update coordinator async update data refresh interval "
             "list items key notes groceries client",
    "prior": {"components/ourgroceries/": 0.9,
              "components/ourgroceries/coordinator.py": 0.95},
 },
 "My specialized turbo specialized turbo sensor is off by one - it includes "
 "one extra item, or skips the boundary one.": {
    "terms": "range index length count boundary slice offset native value "
             "sensor coordinator turbo",
    "prior": {"components/specialized_turbo/": 0.9,
              "components/specialized_turbo/sensor.py": 0.95},
 },
 "My shelly blu trv binary sensor is showing some other setting instead of "
 "the right one.": {
    "terms": "entity description key sub key binary sensor is on device "
             "class translation key init blu trv",
    "prior": {"components/shelly/": 0.9,
              "components/shelly/binary_sensor.py": 0.95},
 },
 "My helpers home assistant view http is off by one - it includes one extra "
 "item, or skips the boundary one.": {
    "terms": "home assistant view json response status code body headers "
             "content type dumps encoder slice index",
    "prior": {"homeassistant/helpers/": 0.9,
              "homeassistant/helpers/http.py": 0.95,
              "components/http/": 0.87},
 },
 "My fully kiosk entity crashes instead of handling the problem, I get an "
 "unhandled error in the log.": {
    "terms": "except exception try error handle raise device "
             "info entity coordinator",
    "prior": {"components/fully_kiosk/": 0.9,
              "components/fully_kiosk/entity.py": 0.95},
 },
 "My logbook logbook view rest api is out by one in the wrong direction.": {
    "terms": "timedelta offset delta period interval start time end time "
             "datetime utcnow get view logbook period",
    "prior": {"components/logbook/": 0.9,
              "components/logbook/rest_api.py": 0.95},
 },
 "My threshold integration is off by one - it includes one extra item, or "
 "skips the boundary one.": {
    "terms": "threshold upper lower hysteresis binary sensor is on greater "
             "less equal boundary range position",
    "prior": {"components/threshold/": 0.9,
              "components/threshold/binary_sensor.py": 0.95},
 },
 "My zha websocket api crashes instead of handling the problem, I get an "
 "unhandled error in the log.": {
    "terms": "except exception try error handle raise websocket api command "
             "schema validate",
    "prior": {"components/zha/": 0.9,
              "components/zha/websocket_api.py": 0.95},
 },
 "My blink blink camera crashes instead of handling the problem, I get an "
 "unhandled error in the log.": {
    "terms": "except exception try error handle raise camera image async "
             "camera image stream snapshot thumbnail blink",
    "prior": {"components/blink/": 0.9,
              "components/blink/camera.py": 0.95},
 },
 "My netatmo netatmo data handler coordinator is out by one in the wrong "
 "direction.": {
    "terms": "timedelta offset delta period interval schedule update "
             "datetime data handler netatmo",
    "prior": {"components/netatmo/": 0.9,
              "components/netatmo/coordinator.py": 0.95},
 },
}


def key_of(symptom: str) -> str:
    """Same keying as make_plans and c2e_eval: sha1 of the symptom text.

    Keying by the SENTENCE rather than by case index is what makes the plan
    file auditable -- it cannot be silently paired with the wrong case, and it
    carries no name for the thing it is planning for.
    """
    return hashlib.sha1(symptom.strip().encode("utf-8")).hexdigest()[:12]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("--style", default="user",
                    choices=("terse", "user", "dev", "vague"))
    ap.add_argument("--out", default="logs/plans-user.json")
    a = ap.parse_args()

    cases = json.load(open(a.cases, encoding="utf-8"))
    norm = {" ".join(k.split()): v for k, v in TABLE.items()}

    plans, miss = {}, []
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(a.style) or c.get("symptom") or ""
        if not sym:
            continue
        hit = norm.get(" ".join(sym.split()))
        if hit is None:
            # NO FALLBACK, ON PURPOSE. A stand-in that guesses for unknown
            # input stops being a measurement and becomes a bad feature.
            miss.append(sym)
            continue
        plans[key_of(sym)] = {"terms": hit["terms"].split(),
                              "prior": hit["prior"]}

    json.dump(plans, open(a.out, "w", encoding="utf-8"), indent=1)
    print(f"wrote {a.out}: {len(plans)} plan(s) of {len(cases)} case(s)")
    if miss:
        print(f"\n  {len(miss)} symptom(s) NOT in the table -- those cases run "
              f"with no plan at all, so the run is a MIXTURE and its recall "
              f"number means nothing. Re-plant changed the symptoms; either "
              f"add them here or re-use the cases.json this table was written "
              f"against.")
        for m in miss[:8]:
            print(f"    {m[:96]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
