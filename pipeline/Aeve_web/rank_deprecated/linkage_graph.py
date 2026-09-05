import ast, os, sys, json
from collections import defaultdict, Counter

class Scope(ast.NodeVisitor):
    """Per-function: what it DEFINES and what it USES."""
    def __init__(self, rel):
        self.rel=rel; self.stack=[]; self.cls=[]
        self.defines=defaultdict(set)   # qkey -> names it binds
        self.uses=defaultdict(set)      # qkey -> names it reads
        self.attrs=defaultdict(set)     # qkey -> attribute names it touches
        self.calls=defaultdict(set)     # qkey -> called names
        self.methods=defaultdict(set)   # class name -> method keys
        self.owner={}                   # qkey -> class name or ''
    def key(self):
        return f"{self.rel}::{self.stack[-1]}" if self.stack else None
    def visit_ClassDef(self, n):
        #: A CLASS IS A NODE. `c2e_web` treats a class body as a candidate, so
        #: 152 of 799 pool entries were classes with no node in the graph at
        #: all -- and they are the HUBS: a report about "the generator" has to
        #: reach Generator's methods through Generator.
        self.cls.append(n.name)
        k=f"{self.rel}::{n.name}"
        self.defines[k].add(n.name)
        self.owner[k]=''
        for b in n.bases:
            if isinstance(b, ast.Name):
                self.uses[k].add(b.id); self.calls[k].add(b.id)
            elif isinstance(b, ast.Attribute):
                self.uses[k].add(b.attr)
        for d in n.decorator_list:
            if isinstance(d, ast.Name): self.uses[k].add(d.id)
        for st in n.body:                      # class-level assignments
            for t in getattr(st, "targets", []) or []:
                if isinstance(t, ast.Name): self.defines[k].add(t.id)
        self.methods[n.name].add(k)            # the class joins its own siblings
        self.generic_visit(n); self.cls.pop()
    def _fn(self, n):
        self.stack.append(n.name); k=self.key()
        self.owner[k]=self.cls[-1] if self.cls else ''
        if self.cls: self.methods[self.cls[-1]].add(k)
        self.defines[k].add(n.name)
        for a in list(n.args.args)+list(n.args.kwonlyargs):
            self.defines[k].add(a.arg)
        if n.args.vararg: self.defines[k].add(n.args.vararg.arg)
        if n.args.kwarg: self.defines[k].add(n.args.kwarg.arg)
        self.generic_visit(n); self.stack.pop()
    visit_FunctionDef=_fn; visit_AsyncFunctionDef=_fn
    def visit_Name(self, n):
        k=self.key()
        if k:
            (self.defines if isinstance(n.ctx,(ast.Store,ast.Del)) else self.uses)[k].add(n.id)
        self.generic_visit(n)
    def visit_Attribute(self, n):
        k=self.key()
        if k: self.attrs[k].add(n.attr)
        self.generic_visit(n)
    def visit_Call(self, n):
        k=self.key()
        if k:
            f=n.func
            if isinstance(f, ast.Name): self.calls[k].add(f.id)
            elif isinstance(f, ast.Attribute): self.calls[k].add(f.attr)
        self.generic_visit(n)

def build(root):
    D=defaultdict(set); U=defaultdict(set); A=defaultdict(set); C=defaultdict(set)
    M=defaultdict(set); OWN={}
    bad=0
    for dp,_dn,fn in os.walk(root):
        for f in fn:
            if not f.endswith('.py'): continue
            p=os.path.join(dp,f); rel=os.path.relpath(p,root).replace(os.sep,'/')
            try: t=ast.parse(open(p,encoding='utf-8',errors='replace').read())
            except Exception: bad+=1; continue
            s=Scope(rel); s.visit(t)
            for d,src in ((D,s.defines),(U,s.uses),(A,s.attrs),(C,s.calls)):
                for k,v in src.items(): d[k]|=v
            for k,v in s.methods.items(): M[k]|=v
            OWN.update(s.owner)
    return D,U,A,C,M,OWN,bad

if __name__=='__main__':
    root=sys.argv[1]
    D,U,A,C,M,OWN,bad=build(root)
    keys=set(D)|set(U)|set(C)
    # symbol -> the functions that BIND it (a def site)
    binder=defaultdict(set)
    for k,v in D.items():
        for n in v: binder[n].add(k)
    # function name -> its key (for calls) and attribute -> methods
    fname=defaultdict(set)
    for k in keys: fname[k.split('::')[-1]].add(k)
    edges=defaultdict(Counter)
    for k,v in C.items():                       # CALL
        for n in v:
            for t in fname.get(n,()):
                if t!=k: edges[k][t]+=3
    for k,v in A.items():                       # ATTRIBUTE use -> method of that name
        for n in v:
            for t in fname.get(n,()):
                if t!=k: edges[k][t]+=2
    for k,v in U.items():                       # NAME use -> wherever it is bound
        for n in v:
            b=binder.get(n) or ()
            if 1<=len(b)<=4:
                for t in b:
                    if t!=k: edges[k][t]+=1
    for cls,ms in M.items():                    # SIBLINGS in a class
        ms=list(ms)
        if len(ms)<=25:
            for x in ms:
                for y in ms:
                    if x!=y: edges[x][y]+=1
    n_e=sum(len(v) for v in edges.values())
    print(f"  parsed {len(keys):,} functions ({bad} files unparsed)")
    print(f"  linkage graph: {n_e:,} edges  ({n_e/max(1,len(keys)):.1f} per function)")
    print(f"    calls {sum(len(v) for v in C.values()):,} | attrs {sum(len(v) for v in A.values()):,} "
          f"| name-uses {sum(len(v) for v in U.values()):,} | classes {len(M):,}")
    json.dump({k:dict(v) for k,v in edges.items()}, open('/tmp/edges.json','w'))
