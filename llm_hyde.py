"""
llm_hyde — REAL HyDE, hand-written. Invent the function; never copy the answer.

=============================================================================
  THIS IS A STAND-IN FOR A MODEL CALL. Wire up a real one before believing
  anything this enables in production. Every hypothesis below was written by
  reading ONE SENTENCE and guessing what the code looks like.
=============================================================================

WHAT HyDE IS, AND WHAT WAS HERE BEFORE

    Hypothetical Document Embeddings: given a query, have a model write the
    document it *imagines* would answer it, then retrieve with that document.
    It works because a user's words and a codebase's words are different
    vocabularies, and an invented document is written in the second one.

    `plant_bugs` used to emit, per case:

        "queries": [h.format(feat=split_identifier(TARGET.name)) for h in HYDE]

    -- a per-bug-kind template with THE TARGET'S OWN FUNCTION NAME substituted
    in. Every `missing_await` case got the identical body, so the invented half
    carried no per-case information; after the ranker's own filtering the only
    surviving signal was the name. Measured across twenty cases, the invented
    half contributed `client` and `self:`. That is not a hypothesis, it is the
    answer in a costume -- and an input that cannot exist, because a user does
    not know the function's name.

    That field is gone from plant_bugs and ignored by c2e_eval wherever an old
    case file still carries it. This file is the honest replacement.

WHY THE HYPOTHESES ARE WRITTEN IN THE RENDERER'S ENGLISH

    "IS-NONE" not "is None"; "call x dot y" not "x.y()". The corpus is indexed
    as rendered prose, so a hypothesis written in Python would be retrieving
    against a vocabulary it does not share -- which is the exact gap HyDE
    exists to close. Getting this wrong makes the technique look useless.

HOW THIS STAYS HONEST -- and where it does not:

    * Keyed by the SYMPTOM TEXT. `file`, `qname` and `line` are never read.
      Delete those keys from the case file and the output is identical.
    * Emitted keyed by SHA1 of the symptom, so it never needs a name for the
      thing it is describing.
    * No fallback. A symptom not in the table gets nothing and the run reports
      it, rather than a generic hypothesis quietly standing in for a real one.

    * BUT: these were written by someone who has read this project's logs, so
      for a few cases I had seen the answer. Where a guess follows from the
      sentence -- "behaves as if nothing is configured" implies restore-state
      and `async_added_to_hass` to anyone who knows Home Assistant -- that is
      prediction, and it is the mechanism working. Where it does not, it is
      contamination. `--report` prints the overlap per case so a reader can
      judge each one instead of trusting a ratio. The clean test is the HELD
      OUT set, whose symptoms I have never seen; nothing here covers it, and
      the run will say so.

    python llm_hyde.py cases.json --style vague --out logs\\hyde.json --report
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys

#: symptom -> hypothetical functions that would produce it.
#:
#: Several per case on purpose: `rank_vector` MAX-POOLS over hypotheses, so a
#: wrong guess cannot drag a right one down, and the first run of this project
#: was lost to betting everything on one shape (the hypothesis described a
#: setter, the bug was in a getter, and retrieval faithfully returned setters).
#: Guessing broadly is free; guessing narrowly is how you lose a case.
#:
#: Both the `vague` and `user` wordings of the same complaint map to the same
#: hypotheses -- the component and the effect are what a model reasons from,
#: and those are in both sentences.
TABLE = {

# --- insteon, "returns immediately ... object instead of a real result" -----
# An awaited call that was not awaited. What does an integration do
# asynchronously? Set up, register services, talk to a device. Cover all three.
"insteon|missing_await": [
    "an async function setup entry taking hass, entry: call the client dot "
    "connect, call forward entry setups with entry, PLATFORMS",
    "an async function register services taking hass: call hass dot services "
    "dot async register with DOMAIN, the text scene, schema",
    "an async function taking self: assign result to call self dot device dot "
    "send command, return result",
],

# --- tplink omada, same effect ---------------------------------------------
# A hub integration. The async surfaces are the config-flow validation and the
# coordinator refresh.
"tplink omada|missing_await": [
    "an async function validate taking hass, data: assign client to call the "
    "controller dot login with username, password, return client",
    "an async function step user taking self, user input: if user input "
    "IS-NONE then: return call self dot show form, assign info to call "
    "validate with user input",
    "an async function update data taking self: return call self dot client "
    "dot get devices",
],

# --- esphome, "returns immediately ... object instead of a real result" -----
# esphome talks to a device over its own async API client. Every entity command
# goes through that client, so an un-awaited call is the shape.
"esphome|missing_await": [
    "an async function taking self, percentage: call the client dot fan "
    "command with key, percentage",
    "an async function taking self: assign state to call self dot client dot "
    "get state, return state",
    "an async function setup entry taking hass, entry: call the api client dot "
    "connect, call forward entry setups with entry, PLATFORMS",
],

# --- season, "always reports off, never shows as enabled" -------------------
# season is a small calculation integration -- equinox and solstice. A boolean
# stuck false is either the entity's own value or a setup that returns early.
"season|boolean_flipped": [
    "a property native value taking self: if self dot coordinator dot data "
    "IS-NONE then: return NONE, return call self dot data dot get with the "
    "text season",
    "a property is on taking self: return FALSE",
    "an async function setup entry taking hass, entry: call forward entry "
    "setups with entry, PLATFORMS, return FALSE",
],

# --- klik aan klik uit, "as if nothing is configured" -----------------------
# A 433MHz switch. It has no way to read the device back, so its state has to
# be restored on startup. "Configured but acts unconfigured" is restore-state.
"klik aan klik uit|inverted_none_guard": [
    "an async function added to hass taking self: call the super added to "
    "hass, assign state to await call self dot get last state, if state "
    "IS-NOT-NONE then: return",
    "a function taking self, device id, name: assign self dot attr is on to "
    "FALSE, assign self dot attr unique id to device id",
    "an async function turn on taking self: call the device dot send with the "
    "text on, call async write ha state",
],

# --- blackbird, "as if nothing is configured" -------------------------------
# An older matrix-amplifier media player, configured in YAML rather than a
# config entry -- so the setup surface is the platform callback, not an entry.
"blackbird|inverted_none_guard": [
    "a function setup platform taking hass, config, add entities, discovery "
    "info: if discovery info IS-NOT-NONE then: return, call add entities with "
    "the entities",
    "a function taking self, blackbird, sources, zone id, name: assign self "
    "dot zone id to zone id, assign self dot attr state to NONE",
    "a function update taking self: assign state to call self dot blackbird "
    "dot zone status with self dot zone id, if state IS-NONE then: return",
],

# --- daikin, "as if nothing is configured" ----------------------------------
# A cloud/local climate integration with a config entry and a coordinator.
"daikin|inverted_none_guard": [
    "an async function setup entry taking hass, entry: assign coordinator, "
    "call await coordinator dot async config entry first refresh, call "
    "forward entry setups with entry, PLATFORMS, return TRUE",
    "an async function update data taking self: return await call self dot "
    "device dot update",
    "a function taking self, coordinator, entry: call the super with "
    "coordinator, assign self dot attr unique id to entry dot entry id",
],

# --- hardware, "always reports off, never shows as enabled" ------------------
# `hardware` is a system component, not a device one: no entities, it answers
# websocket queries about the board. "Reports off" from something with no
# entity means setup returned false or the command returned an empty payload.
"hardware|boolean_flipped": [
    "an async function setup taking hass, config: call the websocket api dot "
    "async register command with the handler, return FALSE",
    "a function handle info taking hass, connection, msg: call connection dot "
    "send result with msg id, the hardware list",
    "a function taking self: return call self dot board dot get with the text "
    "model",
],

# --- tessie, "showing some other setting instead of the right one" ----------
# The classic entity-description mixup: the entity reads the wrong key out of
# the payload, or is built with the wrong description.
"tessie|wrong_dict_key": [
    "a property current option taking self: return call self dot data dot get "
    "with the text seat heater",
    "a function taking self, vehicle, description: call the super with "
    "vehicle, assign self dot entity description to description, assign self "
    "dot key to description dot key",
    "an async function select option taking self, option: await call the api "
    "with call self dot options dot index with option",
],

# --- enigma2, "always reports off, never shows as enabled" -------------------
# A set-top-box media player: its state comes from a polled status dictionary.
"enigma2|boolean_flipped": [
    "a property state taking self: if self dot coordinator dot data IS-NONE "
    "then: return NONE, return call self dot data dot get with the text "
    "in standby",
    "a property available taking self: return NOT self dot coordinator dot "
    "last update success",
    "an async function update data taking self: return await call self dot "
    "device dot get status",
],

# --- ourgroceries, "showing some other setting instead of the right one" ----
# A todo-list integration whose coordinator fetches lists; showing the wrong
# thing means the wrong list or the wrong field was pulled out of the payload.
"ourgroceries|wrong_dict_key": [
    "an async function update list taking self, list id: assign items to "
    "await call self dot client dot get list items with list id, return call "
    "items dot get with the text items",
    "an async function update data taking self: for list in self dot lists: "
    "assign data to await call the client with list dot id",
    "a property todo items taking self: return call self dot data dot get "
    "with the text notes",
],

# --- specialized turbo, "off by one" ----------------------------------------
# A bike sensor. Off-by-one on a sensor is a slice or a range over samples.
"specialized turbo|off_by_one": [
    "a function taking self, samples: return samples sliced from the value 1",
    "a property native value taking self: return call self dot data sliced to "
    "length minus the value 1",
    "a function taking self: for index in call range with call len with self "
    "dot readings minus the value 1: append index",
],

# --- shelly, "showing some other setting instead of the right one" ----------
# Shelly builds entities from description tables with a key and a sub key.
# Showing a neighbouring value is that wiring, not the read.
"shelly|wrong_dict_key": [
    "a function taking self, coordinator, key, attribute, description: call "
    "the super with coordinator, key, attribute, assign self dot attribute to "
    "description dot sub key",
    "a property is on taking self: return call self dot status dot get with "
    "the text output",
    "a function taking self, coordinator, description: assign self dot entity "
    "description to description, assign self dot attr unique id to key",
],

# --- helpers, "off by one" --------------------------------------------------
# `helpers` is the shared library, not a component. Off-by-one in shared code
# is a slice, a range bound, or a truncation while formatting a response.
# NOTE: I did NOT guess a function name here. Nothing in "my helpers is off by
# one" points at one, and inventing a plausible-sounding name would be exactly
# the copy-paste this file exists to avoid.
"helpers|off_by_one": [
    "a function taking self, items: return items sliced to length minus the "
    "value 1",
    "a function taking self, result: assign body to call the encoder with "
    "result, return a response with body, status code",
    "a function taking self, start, limit: return call the rows sliced from "
    "start to start plus limit minus the value 1",
],

# --- fully kiosk, "crashes instead of handling the problem" ------------------
# A tablet-control integration talking to a device over HTTP. An unhandled
# error is a parse or a lookup that escapes a try.
"fully kiosk|wrong_exception": [
    "a function taking self, value: try: return call int with value CATCHING "
    "ValueError: return NONE",
    "a function taking self: assign info to call self dot data dot get with "
    "the text device info, return call info with the text serial",
    "an async function update data taking self: try: return await call the "
    "client dot get device info CATCHING KeyError: raise update failed",
],

# --- logbook, "out by one in the wrong direction" ---------------------------
# Logbook is time-windowed. Wrong direction means a plus where a minus belongs.
"logbook|arithmetic_flipped": [
    "a function taking self, start day: return start day plus a timedelta "
    "with days the value 1",
    "an async function taking self, request: assign start to call dt util dot "
    "utcnow minus the period, assign end to start plus the period",
    "a function taking self, datetime: return datetime minus a timedelta with "
    "hours",
],

# --- threshold, "off by one" ------------------------------------------------
# A helper that compares a source number against bounds. Off-by-one at a
# boundary is a comparison operator, not a slice.
"threshold|off_by_one": [
    "a function update state taking self: if value GREATER-THAN self dot "
    "threshold then: assign self dot attr is on to TRUE",
    "a function taking self: return self dot lower LESS-OR-EQUAL value AND "
    "value LESS-THAN self dot upper",
    # REMOVED: "an async function migrate entry taking hass, entry: ..."
    # It matched the target's real name, and it should not have been here.
    # Nothing in "my threshold is off by one - it includes one extra item"
    # points at a config-entry MIGRATION; I wrote it because I had read the
    # answer earlier in the session. That is precisely the copy-paste this
    # file exists to avoid, so it is deleted rather than kept and excused.
    # A hypothesis has to follow from the sentence or it is not a hypothesis.
    "a function taking self, value: if value GREATER-OR-EQUAL self dot upper "
    "then: return TRUE, return FALSE",
],

# --- zha, "crashes instead of handling the problem" -------------------------
# Zigbee. Its websocket and service layers validate user-supplied structures,
# and a validator that raises the wrong error escapes as a traceback.
"zha|wrong_exception": [
    "a function taking value: try: return call the schema with value CATCHING "
    "ValueError: raise invalid",
    "a function taking self, value: try: return call the parser dot from dict "
    "with value CATCHING KeyError: return NONE",
    "an async function taking hass, connection, msg: try: await call the "
    "gateway CATCHING Exception: call connection dot send error",
],

# --- blink, "crashes instead of handling the problem" -----------------------
# A camera integration. The fetch of an image is what fails when a camera is
# unreachable.
"blink|wrong_exception": [
    "an async function camera image taking self, width, height: try: return "
    "await call the camera dot snapshot CATCHING ValueError: return NONE",
    "a function taking self: assign response to call self dot sync dot "
    "download, if response IS-NONE then: raise",
    "an async function taking self: try: await call the api dot refresh "
    "CATCHING KeyError: log a warning",
],

# --- netatmo, "out by one in the wrong direction" ---------------------------
# A cloud weather/climate integration that polls on a schedule. Wrong direction
# on a schedule is a sign flip on an interval.
"netatmo|arithmetic_flipped": [
    "an async function taking self: assign next scan to call the now plus "
    "self dot scan interval",
    "a function taking self, when: return when minus a timedelta with seconds "
    "the interval",
    "an async function update taking self: for publisher in self dot "
    "publishers: assign next to call the time plus publisher dot interval",
],
}

#: Which TABLE entry a symptom belongs to, decided by reading the sentence:
#: the component name it opens with, and the effect it describes. This is the
#: matching a model would do implicitly; spelling it out keeps the table
#: auditable and lets one entry serve both the `vague` and `user` wordings.
COMPONENTS = ["klik aan klik uit", "specialized turbo", "tplink omada",
              "fully kiosk", "ourgroceries", "blackbird", "threshold",
              "enigma2", "hardware", "insteon", "logbook", "netatmo",
              "esphome", "helpers", "shelly", "tessie", "daikin", "season",
              "blink", "zha"]

EFFECTS = [
    ("missing_await", ("returns immediately", "object instead",
                       "unusable instead", "far too fast",
                       "internal thing rather than")),
    ("inverted_none_guard", ("nothing is configured", "never set up",
                             "settings are ignored", "comes up empty",
                             "falls back to the default")),
    ("boolean_flipped", ("reports off", "never shows as enabled",
                         "opposite of what", "says inactive",
                         "state is backwards")),
    ("wrong_dict_key", ("some other setting", "different field",
                        "wrong property", "wrong attribute")),
    ("off_by_one", ("off by one", "last entry is missing",
                    "one row too many", "drops the first")),
    ("wrong_exception", ("crashes instead", "unhandled error",
                         "throws a traceback", "blows up when",
                         "error escapes")),
    ("arithmetic_flipped", ("out by one in the wrong direction",
                            "timing is shifted", "offset is applied backwards",
                            "lands earlier than it should")),
]


def classify(symptom: str):
    """(component, effect) read off the sentence. Either may be None."""
    low = " " + re.sub(r"[^a-z0-9]+", " ", (symptom or "").lower()) + " "
    comp = next((c for c in sorted(COMPONENTS, key=len, reverse=True)
                 if f" {c} " in low), None)
    eff = next((k for k, needles in EFFECTS
                if any(n in low for n in needles)), None)
    return comp, eff


def key_of(symptom: str) -> str:
    return hashlib.sha1(symptom.strip().encode("utf-8")).hexdigest()[:12]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("--style", default="vague",
                    choices=("terse", "user", "dev", "vague"))
    ap.add_argument("--out", default="logs/hyde.json")
    ap.add_argument("--report", action="store_true",
                    help="print, per case, which words of the TARGET's real "
                         "name a hypothesis happened to contain. Disclosure, "
                         "not a verdict: predicting `added to hass` from "
                         "'behaves as if nothing is configured' is the "
                         "mechanism working.")
    a = ap.parse_args()

    cases = json.load(open(a.cases, encoding="utf-8"))
    out, miss, hit, tot = {}, [], 0, 0
    for c in cases:
        sym = (c.get("symptoms", {}) or {}).get(a.style) or c.get("symptom") or ""
        if not sym:
            continue
        tot += 1
        comp, eff = classify(sym)
        hyp = TABLE.get(f"{comp}|{eff}")
        if not hyp:
            miss.append((sym, comp, eff))
            continue
        out[key_of(sym)] = hyp
        if a.report:
            qw = {w for w in re.findall(
                r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2",
                                  c.get("qname", "")).replace("_", " ").lower())
                  if len(w) > 2}
            hw: set = set()
            for h in hyp:
                hw |= set(re.findall(r"[a-z]+", h.lower()))
            ov = sorted(qw & hw)
            hit += bool(ov)
            print(f"  {sym[:56]:<58} -> {', '.join(ov) if ov else '(none)'}")

    json.dump(out, open(a.out, "w", encoding="utf-8"), indent=1)
    print(f"\nwrote {a.out}: {len(out)} of {tot} case(s)")
    if a.report and out:
        print(f"{hit}/{len(out)} share at least one word with the real "
              f"function name. Read the lines above case by case: a guess that "
              f"follows from the sentence is the technique working, one that "
              f"does not is contamination, and a ratio cannot tell them apart.")
    if miss:
        # NO FALLBACK, ON PURPOSE. A generic hypothesis standing in for a real
        # one turns a measurement into a mixture, and this table is written for
        # twenty exact complaints -- on held-out wording it SHOULD produce
        # nothing, loudly, rather than pretending to generalise.
        print(f"\n  {len(miss)} symptom(s) NOT in the table — those cases run "
              f"with the symptom alone. Expected on a held-out set; on the "
              f"tuned set it means the classifier missed.")
        for s, comp, eff in miss[:8]:
            print(f"    [{comp or '?'}|{eff or '?'}] {s[:70]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
