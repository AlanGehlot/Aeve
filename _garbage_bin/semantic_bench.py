"""
50 HARD cases, three methods head-to-head: plain lexical vs thesaurus vs jina embedder.

HARD = a function whose docstring describes it in words that do NOT appear in its name,
so lexical search cannot find it; only meaning can. The docstring's first line becomes a
low-context "stupid prompt". Runs on your machine (needs the jina model already cached).

    python semantic_bench.py D:\\Aeve\\thinking     # corpus = a folder of your code (fast)
    python semantic_bench.py                          # corpus = installed pip packages (more cases, slower)
"""
import sys, os, re, glob, ast, random
random.seed(11)
import numpy as np
from sentence_transformers import SentenceTransformer

MODEL = "jinaai/jina-embeddings-v2-base-code"
N = 50

STOP = set(("the a an of to and for this that with from into given return returns value object "
    "will when used use using based if its it on in is are as or by be not any all can may via each "
    "such then than out up we you your our their his her which what where whether must should would "
    "could also only just so no do does done get set new").split())

THESAURUS = {
 "integrity":["checksum","hash","digest","verify","validate","sign","hmac","crc"],
 "signature":["sign","signature","checksum","hmac","token","hash"],
 "hash":["hash","digest","checksum","sha","md5","fingerprint"],
 "authenticate":["auth","login","sign","token","verify","session","credential","password"],
 "encrypt":["encrypt","cipher","aes","seal","encode"], "decrypt":["decrypt","decipher","unseal","decode"],
 "save":["save","store","persist","put","write","dump","commit","flush","insert"],
 "load":["load","read","restore","get","fetch","open","parse","retrieve"],
 "restore":["restore","load","recover","get","read","revert"],
 "encode":["encode","serialize","marshal","dump","pack","stringify","tobytes"],
 "decode":["decode","deserialize","unmarshal","load","parse","unpack"],
 "serialize":["serialize","encode","marshal","dump","tojson","asdict"],
 "parse":["parse","decode","load","read","tokenize","lex"],
 "delete":["delete","remove","drop","destroy","purge","clear","unlink","evict"],
 "create":["create","new","make","build","init","alloc","construct","spawn"],
 "update":["update","set","modify","patch","edit","change","mutate"],
 "send":["send","post","emit","dispatch","publish","write","push"],
 "receive":["receive","recv","read","consume","handle","subscribe","poll"],
 "request":["request","call","fetch","get","post","send","http"],
 "connect":["connect","open","dial","attach","bind","session"],
 "retry":["retry","backoff","reattempt","resend"], "throttle":["throttle","ratelimit","limit","debounce","acquire"],
 "cache":["cache","memo","store","buffer","lru"],
 "validate":["validate","verify","check","assert","sanitize","ensure","isvalid"],
 "log":["log","record","trace","audit","debug","warn"], "error":["error","exception","fail","raise","throw"],
 "session":["session","token","cookie","login","auth","context"],
 "convert":["convert","cast","transform","coerce"], "compare":["compare","diff","equal","match","cmp"],
 "merge":["merge","combine","join","union","concat","extend"], "split":["split","partition","chunk","slice"],
 "compute":["compute","calc","calculate","eval","derive"], "search":["search","find","lookup","query","match","locate"],
 "render":["render","draw","paint","display","show","format"], "resolve":["resolve","lookup","find","match"],
 "compress":["compress","zip","deflate","pack","gzip"], "schedule":["schedule","cron","timer","defer","delay","queue"],
 "lock":["lock","mutex","acquire","synchronize","guard"],
}
def expand(q, mx=14):
    q=q.lower().strip(); out=[]; seen=set()
    for w in [q]+q.split():
        for t in THESAURUS.get(w, []):
            if t not in seen and t!=q:
                seen.add(t); out.append(t)
                if len(out)>=mx: return out
    return out

def files(arg):
    if arg: return glob.glob(os.path.join(arg,"**","*.py"), recursive=True)
    out=[]
    for name in ("rich","requests","flask","click","httpx","jinja2","markupsafe"):
        try:
            m=__import__(name); out+=glob.glob(os.path.join(os.path.dirname(m.__file__),"**","*.py"),recursive=True)
        except Exception: pass
    return out

symbols=[]; cases=[]
for path in files(sys.argv[1] if len(sys.argv)>1 else None):
    try: src=open(path,encoding="utf-8",errors="ignore").read(); tree=ast.parse(src)
    except Exception: continue
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p): c._parent=p
    for node in ast.walk(tree):
        if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)): continue
        p=getattr(node,"_parent",None); cls=p.name if isinstance(p,ast.ClassDef) else ""
        qname=f"{cls}.{node.name}" if cls else node.name
        seg=ast.get_source_segment(src,node) or node.name
        symbols.append((qname,(qname+" def "+node.name).lower(),f"{qname}\n{seg[:1500]}"))
        doc=ast.get_docstring(node)
        if not doc: continue
        words=[w for w in re.findall(r"[a-z][a-z]{3,}", doc.strip().split(chr(10))[0].split(".")[0].lower()) if w not in STOP]
        if len(words)<2: continue
        nm=node.name.lower().strip("_")
        if any(w in nm or nm in w for w in words): continue     # HARD only
        cases.append((" ".join(words[:6]), qname))

random.shuffle(cases); cases=cases[:N]
print(f"symbols indexed: {len(symbols)} | HARD cases: {len(cases)}")
qn=[s[0] for s in symbols]

def lex_rank(query, thes):
    terms=[w for w in query.split() if len(w)>2]
    if thes: terms=terms+expand(query)
    ordered,seen=[],set()
    for t in terms:
        for s in sorted([x for x in symbols if t in x[1]], key=lambda x:len(x[0])):
            if s[0] not in seen: seen.add(s[0]); ordered.append(s[0])
    return ordered

print(f"embedding {len(symbols)} symbols with jina (one-time, a few min on CPU)...")
model=SentenceTransformer(MODEL, trust_remote_code=True)
S=model.encode([s[2] for s in symbols], normalize_embeddings=True, show_progress_bar=True)
Q=model.encode([q for q,_ in cases], normalize_embeddings=True, show_progress_bar=True)

res={"plain lexical":[0,0,0], "+ thesaurus":[0,0,0], "jina embedder":[0,0,0]}
for i,(q,target) in enumerate(cases):
    ranks={
      "plain lexical": lex_rank(q,False),
      "+ thesaurus":   lex_rank(q,True),
      "jina embedder": [qn[j] for j in np.argsort(-(S@Q[i]))],
    }
    for m,ranked in ranks.items():
        pos=ranked.index(target)+1 if target in ranked else 99
        for k,thr in enumerate((1,3,5)):
            if pos<=thr: res[m][k]+=1

n=len(cases)
print(f"\n{'method':<16}{'recall@1':>10}{'recall@3':>10}{'recall@5':>10}")
for m,(a,b,c) in res.items():
    print(f"{m:<16}{a}/{n:<7}{b}/{n:<7}{c}/{n}")
