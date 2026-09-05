"""Generate a large, MIXED-DOMAIN memory corpus.

The last two corpora were single-subject, so every record shared most of its
vocabulary and idf had nothing to separate. This one spans many domains on
purpose: a token's document frequency then means something, which is the
precondition for any lexical method to be tested at all.

Nothing here is written to make retrieval easy. In particular the QUERY
vocabulary is drawn from a different register than the RECORD vocabulary --
records say `truncation`, queries say `chopping` -- so a query cannot win by
sharing words with its own answer.
"""
import hashlib
import os
import random
import re

#: (domain, [subjects], [actions], [objects], [qualifiers])
DOMAINS = [
 ("infra", ["the deploy","the staging box","the build runner","the nightly job","the load balancer","the cache layer","the queue worker"],
  ["stalled","restarted itself","ran out of disk","dropped connections","fell behind","timed out","got throttled"],
  ["during the release window","on the european region","after the config change","under the friday load","on the replica set"],
  ["twice in one week","for about forty minutes","only under load","without any alert"]),
 ("code", ["the parser","the tokeniser","the migration script","the retry wrapper","the serialiser","the diff routine","the validator"],
  ["silently truncated","double-counted","mis-ordered","swallowed the error on","overwrote","normalised away","mangled"],
  ["the trailing segment","the unicode names","the nested records","the empty case","the timestamps","the header row"],
  ["only on windows paths","when the input was empty","in the batched path","after the refactor"]),
 ("money", ["the annual invoice","the storage bill","the contractor payment","the subscription","the refund","the tax filing"],
  ["came in higher than quoted","was billed twice","got prorated wrong","arrived late","was written off","went to the old account"],
  ["for the second quarter","under the old contract","on the shared plan","against the wrong cost centre"],
  ["by roughly a third","without a line item","after the plan change"]),
 ("people", ["priya","the new contractor","the design lead","marcus","the ops on-call","the reviewer"],
  ["pushed back on","took over","handed off","flagged a problem with","asked to postpone","volunteered for"],
  ["the migration plan","the naming scheme","the friday rotation","the vendor review","the onboarding doc"],
  ["before the offsite","without telling anyone","in the thursday sync"]),
 ("travel", ["the lisbon trip","the connecting flight","the rental car","the hotel booking","the visa appointment"],
  ["got moved","was cancelled","overlapped with","cost more than expected","needed a second document"],
  ["the conference week","the family weekend","the quarter close","the school holiday"],
  ["at two days notice","for the third time","because of the strike"]),
 ("home", ["the boiler","the upstairs window","the fence panel","the dishwasher","the parcel locker","the garden tap"],
  ["leaked","stopped draining","was replaced","needed a part ordered","froze over","kept tripping the breaker"],
  ["in the cold week","after the storm","during the renovation","while we were away"],
  ["for the second winter","and flooded the hallway","before the inspection"]),
 ("learning", ["the rust chapter","the linear algebra course","the typing drill","the reading list","the language app"],
  ["got dropped","finally clicked","turned out harder than expected","was restarted","overlapped with"],
  ["the ownership rules","the eigenvector section","the accented layout","the long-form essays"],
  ["after six weeks","only at the second attempt","and stuck this time"]),
 ("health", ["the running plan","the sleep schedule","the standing desk","the physio routine","the swim sessions"],
  ["slipped","was rebuilt around","got easier","conflicted with","was cut back to"],
  ["the early meetings","the travel weeks","the winter dark","the new commute"],
  ["down to twice a week","after the first month","and held"]),
 ("shopping", ["the standing lamp","the second monitor","the winter coat","the chef knife","the office chair","the espresso grinder"],
  ["arrived damaged","was the wrong size","went back","turned out to be the better one","was discontinued"],
  ["from the smaller seller","in the sale","against the review advice","as the cheaper option"],
  ["and the refund took a month","which was the right call","despite the rating"]),
 ("admin", ["the insurance renewal","the passport form","the parking permit","the council letter","the utility switch"],
  ["needed a countersignature","was rejected on a technicality","came through early","went to the wrong address","expired quietly"],
  ["for the second vehicle","under the joint account","at the old flat","in the same month"],
  ["and had to be redone","with no notice","just before the deadline"]),
]

#: Query register: everyday words for the record's precise ones. This is
#: WORLD KNOWLEDGE, the kind any model has without seeing the corpus -- it is
#: how the bridge is allowed to work. It never names a record.
VAGUE = {
 "truncated":"chopping","truncation":"chopping","tokeniser":"the word splitter",
 "parser":"the thing that reads the files","serialiser":"the thing that writes it out",
 "stalled":"got stuck","throttled":"slowed down on purpose","prorated":"split across the dates",
 "countersignature":"someone else had to sign it","discontinued":"they stopped making it",
 "eigenvector":"that matrix direction bit","physio":"the exercises for my back",
 "breaker":"the electrics","replica":"the copy of the database",
}


#: A memory that is not unique cannot be the answer to anything. The first
#: draft made 10,000 records from ~9,800 possible sentences and produced 5,971
#: duplicate summaries -- "find THE memory" is not a question you can ask of a
#: corpus like that. Each record therefore carries one specific anchor, the
#: way a real memory does: a place, an amount, a name, a date.
PLACES = ["by the north door","at the old flat","in the porto office","near the depot",
          "at the harbour site","on the sixth floor","behind the annexe","at the leeds unit",
          "in the back room","by the loading bay","at the riverside branch","on the top landing"]
WITH = ["with hannah","with the letting agent","with tomas","with the site manager",
        "with rafa","with the auditor","with nadia","with the duty engineer",
        "with the neighbour","with joon","with the assessor","with wren"]
WHEN = ["the week of the eclipse","over the bank holiday","the morning of the audit",
        "just before the frost","during the roadworks","the week the lift was out",
        "on the day of the parade","while the road was closed","the week of the flood warning",
        "on the last day of the quarter","during the power cuts","the week of the storm"]
AMT = ["about forty pounds","roughly two hundred","a hundred and ten","some eighty euros",
       "three hundred odd","around sixty","a little over five hundred","ninety-five"]


def build(out, n=10000, seed=7):
    rnd = random.Random(seed)
    os.makedirs(out, exist_ok=True)
    recs = []
    for i in range(1, n + 1):
        dom, subs, acts, objs, quals = rnd.choice(DOMAINS)
        s, a, o, q = (rnd.choice(subs), rnd.choice(acts),
                      rnd.choice(objs), rnd.choice(quals))
        anchor = (f"{rnd.choice(PLACES)} {rnd.choice(WITH)} {rnd.choice(WHEN)}"
                  if rnd.random() < 0.6 else
                  f"{rnd.choice(PLACES)} {rnd.choice(WHEN)}, {rnd.choice(AMT)}")
        summary = f"{s} {a} {o} {q}, {anchor}".strip()
        #: TAGS ARE WRITTEN FROM THE CONCEPT, not lifted from the body by
        #: frequency -- that was the free ride the last corpus gave BM25.
        tags = f"{dom} {s.split()[-1]} {a.split()[0]}"
        body = (f"Came up again {rnd.choice(['this week','last month','over the weekend','on tuesday'])}. "
                f"{summary.capitalize()}. "
                f"{rnd.choice(['Left it for now.','Worth remembering next time.','Fixed, but not properly.','Still open.','Nothing to do about it.'])}")
        rid = f"{i:05d}"
        recs.append((rid, dom, summary, tags, body))
        with open(os.path.join(out, f"{rid}.md"), "w") as f:
            f.write(f"# Memory {rid}\n\nSummary: {summary}\n\nTags: {tags}\n\n---\n\n{body}\n")
    return recs


if __name__ == "__main__":
    import sys
    r = build(sys.argv[1] if len(sys.argv) > 1 else "/home/claude/mem10k/corpus",
              int(sys.argv[2]) if len(sys.argv) > 2 else 10000)
    print(f"{len(r)} memories")
    import collections
    print(collections.Counter(x[1] for x in r))
    print("dup summaries:", len(r) - len({x[2] for x in r}))
