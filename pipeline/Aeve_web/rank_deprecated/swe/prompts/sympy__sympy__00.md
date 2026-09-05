You are a bug-triage model. You are shown one repository's DIRECTORY NAMES and
a set of real bug reports filed against it. You have never seen the code and
must not assume anything the names and the reports do not say.

For each report, return two things.

dirs -- the directories that could contain the bug.

  THIS IS A GATE, NOT A GUESS. Only the directories you name are searched. A
  directory you leave out can never be searched, so the bug can never be found
  there. Leaving out the right directory is the single worst thing you can do
  here; naming one extra directory only costs a little search time.

  So: when a report is ambiguous, or when two directories could equally well
  hold what it describes, NAME BOTH. Never return an empty list -- if the
  report tells you nothing, name the directories that hold the bulk of the
  project's logic.

  1 to 4 entries. Each MUST be copied exactly from the directory list below.
  Prefer the specific directory over its parent when the report points at one.

terms -- 8 to 16 lowercase single words likely to appear as IDENTIFIERS in the
  code where this bug lives: the names the report itself uses, plus the words a
  programmer would use for the same concept. Single words only, no underscores,
  no dotted paths, no phrases.

Reply with ONLY a JSON object, no prose and no code fences:

  {"<id>": {"dirs": ["...", "..."], "terms": ["...", "..."]}, ...}

one entry per id below, using the ids exactly as given.

# The directories of sympy/sympy  (name, then how many Python files it holds)
  bin  (10)
  doc  (1)
  doc/api  (1)
  doc/ext  (4)
  doc/src  (1)
  examples  (1)
  examples/advanced  (12)
  examples/beginner  (11)
  examples/intermediate  (10)
  release  (1)
  sympy  (5)
  sympy/algebras  (2)
  sympy/assumptions  (8)
  sympy/assumptions/handlers  (7)
  sympy/benchmarks  (4)
  sympy/calculus  (5)
  sympy/categories  (3)
  sympy/codegen  (14)
  sympy/combinatorics  (21)
  sympy/concrete  (8)
  sympy/core  (31)
  sympy/core/benchmarks  (7)
  sympy/crypto  (2)
  sympy/deprecated  (2)
  sympy/diffgeom  (3)
  sympy/discrete  (4)
  sympy/external  (2)
  sympy/functions  (1)
  sympy/functions/combinatorial  (3)
  sympy/functions/elementary  (8)
  sympy/functions/elementary/benchmarks  (2)
  sympy/functions/special  (15)
  sympy/functions/special/benchmarks  (2)
  sympy/geometry  (11)
  sympy/holonomic  (6)
  sympy/integrals  (16)
  sympy/integrals/benchmarks  (3)
  sympy/integrals/rubi  (5)
  sympy/integrals/rubi/parsetools  (4)
  sympy/integrals/rubi/rubi_tests  (1)
  sympy/integrals/rubi/rules  (19)
  sympy/interactive  (4)
  sympy/liealgebras  (13)
  sympy/logic  (3)
  sympy/logic/algorithms  (4)
  sympy/logic/utilities  (2)
  sympy/matrices  (11)
  sympy/matrices/benchmarks  (2)
  sympy/matrices/expressions  (21)
  sympy/multipledispatch  (5)
  sympy/ntheory  (11)
  sympy/parsing  (6)
  sympy/parsing/autolev  (3)
  sympy/parsing/autolev/_antlr  (4)
  sympy/parsing/autolev/test-examples  (13)
  sympy/parsing/autolev/test-examples/pydy-example-repo  (5)
  sympy/parsing/c  (2)
  sympy/parsing/fortran  (2)
  sympy/parsing/latex  (4)
  sympy/parsing/latex/_antlr  (3)
  sympy/physics  (10)
  sympy/physics/continuum_mechanics  (2)
  sympy/physics/hep  (2)
  sympy/physics/mechanics  (10)
  sympy/physics/optics  (6)
  sympy/physics/quantum  (35)
  sympy/physics/units  (6)
  sympy/physics/units/definitions  (3)
  sympy/physics/units/systems  (7)
  sympy/physics/vector  (8)
  sympy/plotting  (5)
  sympy/plotting/intervalmath  (4)
  sympy/plotting/pygletplot  (17)
  sympy/polys  (41)
  sympy/polys/agca  (5)
  sympy/polys/benchmarks  (4)
  sympy/polys/domains  (30)
  sympy/printing  (32)
  sympy/printing/pretty  (4)
  sympy/sandbox  (2)
  sympy/series  (15)
  sympy/series/benchmarks  (3)
  sympy/sets  (8)
  sympy/sets/handlers  (8)
  sympy/simplify  (16)
  sympy/solvers  (12)
  sympy/solvers/benchmarks  (2)
  sympy/stats  (17)
  sympy/strategies  (7)
  sympy/strategies/branch  (4)
  sympy/tensor  (6)
  sympy/tensor/array  (7)
  sympy/unify  (4)
  sympy/utilities  (21)
  sympy/utilities/_compilation  (5)
  sympy/utilities/mathml  (1)
  sympy/vector  (11)

# The reports

**id 184**
simplifying exponential -> trig identities ``` f = 1 / 2 * (-I*exp(I*k) + I*exp(-I*k)) trigsimp(f) ``` Ideally, this would yield `sin(k)`. Is there a way to do this? As a corollary, it would be awesome if ``` f = 1 / 2 / k* (-I*exp(I*k) + I*exp(-I*k)) trigsimp(f) ``` could yield `sinc(k)`. Thank you for your consideration!

**id 185**
LaTeX printer inconsistent with pretty printer The LaTeX printer should always give the same output as the pretty printer, unless better output is possible from LaTeX. In some cases it is inconsistent. For instance: ``` py In [9]: var('x', positive=True) Out[9]: x In [10]: latex(exp(-x)*log(x)) Out[10]: '\\frac{1}{e^{x}} \\log{\\left (x \\right )}' In [11]: pprint(exp(-x)*log(x)) -x ℯ ⋅log(x) ``` (I also don't think the assumptions should affect printing). ``` py In [14]: var('x y') Out[14]: (x, y) In [15]: latex(1/(x + y)/2) Out[15]: '\\frac{1}{2 x + 2 y}' In [16]: pprint(1/(x + y)/2) 1 ───────── 2⋅(x + y) ```

**id 186**
Wrong result with apart ``` Python 3.6.0 |Continuum Analytics, Inc.| (default, Dec 23 2016, 12:22:00) Type "copyright", "credits" or "license" for more information. IPython 5.1.0 -- An enhanced Interactive Python. ? -> Introduction and overview of IPython's features. %quickref -> Quick reference. help -> Python's own help system. object? -> Details about 'object', use 'object??' for extra details. In [1]: from sympy import symbols In [2]: a = symbols('a', real=True) In [3]: t = symbols('t', real=True, negative=False) In [4]: bug = a * (-t + (-t + 1) * (2 * t - 1)) / (2 * t - 1) In [5]: bug.subs(a, 1) Out[5]: (-t + (-t + 1)*(2*t - 1))/(2*t - 1) In [6]: bug.subs(a, 1).apart() Out[6]: -t + 1/2 - 1/(2*(2*t - 1)) In [7]: bug.subs(a, 1).apart(t) Out[7]: -t + 1/2 - 1/(2*(2*t - 1)) In [8]: bug.apart(t) Out[8]: -a*t In [9]: import sympy; sympy.__version__ Out[9]: '1.0' ``` Wrong result with apart ``` Python 3.6.0 |Continuum Analytics, Inc.| (default, Dec 23 2016, 12:22:00) Type "copyright", "credits" or "license" for more information. IPython 5.1.0 -- An enhanced Interactive Python. ? -> Introduction and overview of IPython's features. %quickref -> Quick reference. help -> Python's own help system. object? -> Details about 'object', use 'object??' for extra details. In [1]: from sympy import symbols In [2]: a = symbols('a', real=True) In [3]: t = symbols('t', real=True, negative=False) In [4]: bug = a * (-t + (-t + 1) * (2 * t - 1)) / (2 * t - 1) In [5]: bug.subs(a, 1) Out[5]: (-t + (-t + 1)*(2*t - 1))/(2*t - 1) In [6]: bug.subs(a, 1).apart() Out[6]: -t + 1/2 - 1/(2*(2*t - 1)) In [7]: bug.subs(a, 1).apart(t) Out[7]: -t + 1/2 - 1/(2*(2*t - 1)) In [8]: bug.apart(t) Out[8]: -a*t In [9]: import sympy; sympy.__version__ Out[9]: '1.0' ```

**id 187**
`Permutation` constructor fails with non-disjoint cycles Calling `Permutation([[0,1],[0,1]])` raises a `ValueError` instead of constructing the identity permutation. If the cycles passed in are non-disjoint, they should be applied in left-to-right order and the resulting permutation should be returned. This should be easy to compute. I don't see a reason why non-disjoint cycles should be forbidden.

**id 188**
decompose() function in intpoly returns a list of arbitrary order The decompose() function, with separate=True, returns `list(poly_dict.values())`, which is ordered arbitrarily. What is this used for? It should be sorted somehow, or returning a set (in which case, why not just use the returned dictionary and have the caller take the values). This is causing test failures for me after some changes to the core. CC @ArifAhmed1995 @certik

**id 189**
Exponent doesn't fully simplify Say I have code like this: ``` import sympy from sympy import * x=Symbol('x') expr1 = S(1)/2*x**2.5 expr2 = S(1)*x**(S(5)/2)/2 res = expr1-expr2 res= simplify(res.evalf(5)) print res ``` The output is `-0.5*x**2.5 + 0.5*x**2.5` How do I simplify it to 0?

**id 190**
Mod(x**2, x) is not (always) 0 When the base is not an integer, `x**2 % x` is not 0. The base is not tested to be an integer in Mod's eval logic: ``` if (p == q or p == -q or p.is_Pow and p.exp.is_Integer and p.base == q or p.is_integer and q == 1): return S.Zero ``` so ``` >>> Mod(x**2, x) 0 ``` but ``` >>> x = S(1.5) >>> Mod(x**2, x) 0.75 ```

**id 191**
bell(n).limit(n, oo) should be oo rather than bell(oo) `bell(n).limit(n,oo)` should take the value infinity, but the current output is `bell(oo)`. As the Bell numbers represent the number of partitions of a set, it seems natural that `bell(oo)` should be able to be evaluated rather than be returned unevaluated. This issue is also in line with the recent fixes to the corresponding limit for the Fibonacci numbers and Lucas numbers. ``` from sympy import * n = symbols('n') bell(n).limit(n,oo) Output: bell(oo) ``` I'm new to Sympy, so I'd appreciate the opportunity to fix this bug myself if that's alright.

**id 192**
Python 2->3 pickle fails with float-containing expressions Dumping a pickled sympy expression containing a float in Python 2, then loading it in Python 3 generates an error. Here is a minimum working example, verified with sympy git commit 3546ac7 (master at time of writing), Python 2.7 and Python 3.6: ```python python2 -c 'import pickle; import sympy; x = sympy.symbols("x"); print pickle.dumps(x + 1.0, 2)' | python3 -c 'import pickle; import sys; print(pickle.loads(sys.stdin.buffer.read()))' ``` and the result: ``` Traceback (most recent call last): File "<string>", line 1, in <module> File "/Users/alex/git/VU/sympy/sympy/core/numbers.py", line 1045, in __new__ num[1] = long(num[1], 16) ValueError: invalid literal for int() with base 16: '1L' ```

**id 193**
.subs on coth(log(tan(x))) errors for certain integral values >>> from sympy import * >>> x = Symbol('x') >>> e = coth(log(tan(x))) >>> print(e.subs(x, 2)) ... File "C:\Users\E\Desktop\sympy-master\sympy\functions\elementary\hyperbolic.py", line 590, in eval if cotm is S.ComplexInfinity: NameError: name 'cotm' is not defined Fails for 2, 3, 5, 6, 8, 9, 11, 12, 13, 15, 18, ... etc.

**id 194**
Matrix.col_insert() no longer seems to work correctly. Example: ``` In [28]: import sympy as sm In [29]: M = sm.eye(6) In [30]: M Out[30]: ⎡1 0 0 0 0 0⎤ ⎢ ⎥ ⎢0 1 0 0 0 0⎥ ⎢ ⎥ ⎢0 0 1 0 0 0⎥ ⎢ ⎥ ⎢0 0 0 1 0 0⎥ ⎢ ⎥ ⎢0 0 0 0 1 0⎥ ⎢ ⎥ ⎣0 0 0 0 0 1⎦ In [31]: V = 2 * sm.ones(6, 2) In [32]: V Out[32]: ⎡2 2⎤ ⎢ ⎥ ⎢2 2⎥ ⎢ ⎥ ⎢2 2⎥ ⎢ ⎥ ⎢2 2⎥ ⎢ ⎥ ⎢2 2⎥ ⎢ ⎥ ⎣2 2⎦ In [33]: M.col_insert(3, V) Out[33]: ⎡1 0 0 2 2 1 0 0⎤ ⎢ ⎥ ⎢0 1 0 2 2 0 1 0⎥ ⎢ ⎥ ⎢0 0 1 2 2 0 0 1⎥ ⎢ ⎥ ⎢0 0 0 2 2 0 0 0⎥ ⎢ ⎥ ⎢0 0 0 2 2 0 0 0⎥ ⎢ ⎥ ⎣0 0 0 2 2 0 0 0⎦ In [34]: sm.__version__ Out[34]: '1.1.1' ``` The 3 x 3 identify matrix to the right of the columns of twos is shifted from the bottom three rows to the top three rows. @siefkenj Do you think this has to do with your matrix refactor?

**id 195**
(-x/4 - S(1)/12)**x - 1 simplifies to an inequivalent expression >>> from sympy import * >>> x = Symbol('x') >>> e = (-x/4 - S(1)/12)**x - 1 >>> e (-x/4 - 1/12)**x - 1 >>> f = simplify(e) >>> f 12**(-x)*(-12**x + (-3*x - 1)**x) >>> a = S(9)/5 >>> simplify(e.subs(x,a)) -1 - 32*15**(1/5)*2**(2/5)/225 >>> simplify(f.subs(x,a)) -1 - 32*(-1)**(4/5)*60**(1/5)/225 >>> N(e.subs(x,a)) -1.32255049319339 >>> N(f.subs(x,a)) -0.739051169462523 - 0.189590423018741*I

**id 196**
Issue with a substitution that leads to an undefined expression ``` Python 3.6.4 |Anaconda custom (64-bit)| (default, Dec 21 2017, 15:39:08) Type 'copyright', 'credits' or 'license' for more information IPython 6.2.1 -- An enhanced Interactive Python. Type '?' for help. In [1]: from sympy import * In [2]: a,b = symbols('a,b') In [3]: r = (1/(a+b) + 1/(a-b))/(1/(a+b) - 1/(a-b)) In [4]: r.subs(b,a) Out[4]: 1 In [6]: import sympy In [7]: sympy.__version__ Out[7]: '1.1.1' ``` If b is substituted by a, r is undefined. It is possible to calculate the limit `r.limit(b,a) # -1` But whenever a subexpression of r is undefined, r itself is undefined.

**id 197**
Display of SeqFormula() ``` import sympy as sp k, m, n = sp.symbols('k m n', integer=True) sp.init_printing() sp.SeqFormula(n**2, (n,0,sp.oo)) ``` The Jupyter rendering of this command backslash-escapes the brackets producing: `\left\[0, 1, 4, 9, \ldots\right\]` Copying this output to a markdown cell this does not render properly. Whereas: `[0, 1, 4, 9, \ldots ]` does render just fine. So - sequence output should not backslash-escape square brackets, or, `\]` should instead render?

**id 198**
Inconsistency when simplifying (-a)**x * a**(-x), a a positive integer Compare: ``` >>> a = Symbol('a', integer=True, positive=True) >>> e = (-a)**x * a**(-x) >>> f = simplify(e) >>> print(e) a**(-x)*(-a)**x >>> print(f) (-1)**x >>> t = -S(10)/3 >>> n1 = e.subs(x,t) >>> n2 = f.subs(x,t) >>> print(N(n1)) -0.5 + 0.866025403784439*I >>> print(N(n2)) -0.5 + 0.866025403784439*I ``` vs ``` >>> a = S(2) >>> e = (-a)**x * a**(-x) >>> f = simplify(e) >>> print(e) (-2)**x*2**(-x) >>> print(f) (-1)**x >>> t = -S(10)/3 >>> n1 = e.subs(x,t) >>> n2 = f.subs(x,t) >>> print(N(n1)) 0.5 - 0.866025403784439*I >>> print(N(n2)) -0.5 + 0.866025403784439*I ```

**id 199**
vectors break pretty printing ```py In [1]: from sympy.vector import * In [2]: e = CoordSysCartesian('e') In [3]: (x/y)**t*e.j Out[3]: ⎛ t⎞ e_j ⎜⎛x⎞ e_j ⎟ ⎜⎜─⎟ ⎟ ⎝⎝y⎠ ⎠ ``` Also, when it does print correctly, the baseline is wrong (it should be centered).

**id 200**
LaTeX printer does not use the same order of monomials as pretty and str When printing a Poly, the str and pretty printers use the logical order of monomials, from highest to lowest degrees. But latex printer does not. ``` >>> var('a b c x') >>> p = Poly([a, 1, b, 2, c, 3], x) >>> p Poly(a*x**5 + x**4 + b*x**3 + 2*x**2 + c*x + 3, x, domain='ZZ[a,b,c]') >>> pretty(p) "Poly(a*x**5 + x**4 + b*x**3 + 2*x**2 + c*x + 3, x, domain='ZZ[a,b,c]')" >>> latex(p) '\\operatorname{Poly}{\\left( a x^{5} + b x^{3} + c x + x^{4} + 2 x^{2} + 3, x, domain=\\mathbb{Z}\\left[a, b, c\\right] \\right)}' ```

**id 201**
Poly(domain='RR[y,z]') doesn't work ``` py In [14]: Poly(1.2*x*y*z, x) Out[14]: Poly(1.2*y*z*x, x, domain='RR[y,z]') In [15]: Poly(1.2*x*y*z, x, domain='RR[y,z]') --------------------------------------------------------------------------- OptionError Traceback (most recent call last) <ipython-input-15-d83389519ae1> in <module>() ----> 1 Poly(1.2*x*y*z, x, domain='RR[y,z]') /Users/aaronmeurer/Documents/Python/sympy/sympy-scratch/sympy/polys/polytools.py in __new__(cls, rep, *gens, **args) 69 def __new__(cls, rep, *gens, **args): 70 """Create a new polynomial instance out of something useful. """ ---> 71 opt = options.build_options(gens, args) 72 73 if 'order' in opt: /Users/aaronmeurer/Documents/Python/sympy/sympy-scratch/sympy/polys/polyoptions.py in build_options(gens, args) 718 719 if len(args) != 1 or 'opt' not in args or gens: --> 720 return Options(gens, args) 721 else: 722 return args['opt'] /Users/aaronmeurer/Documents/Python/sympy/sympy-scratch/sympy/polys/polyoptions.py in __init__(self, gens, args, flags, strict) 151 self[option] = cls.preprocess(value) 152 --> 153 preprocess_options(args) 154 155 for key, value in dict(defaults).items(): /Users/aaronmeurer/Documents/Python/sympy/sympy-scratch/sympy/polys/polyoptions.py in preprocess_options(args) 149 150 if value is not None: --> 151 self[option] = cls.preprocess(value) 152 153 preprocess_options(args) /Users/aaronmeurer/Documents/Python/sympy/sympy-scratch/sympy/polys/polyoptions.py in preprocess(cls, domain) 480 return sympy.polys.domains.QQ.algebraic_field(*gens) 481 --> 482 raise OptionError('expected a valid domain specification, got %s' % domain) 483 484 @classmethod OptionError: expected a valid domain specification, got RR[y,z] ``` Also, the wording of error message could be improved

**id 202**
Latex printer does not support full inverse trig function names for acsc and asec For example `latex(asin(x), inv_trig_style="full")` works as expected returning `'\\arcsin{\\left (x \\right )}'` But `latex(acsc(x), inv_trig_style="full")` gives `'\\operatorname{acsc}{\\left (x \\right )}'` instead of `'\\operatorname{arccsc}{\\left (x \\right )}'` A fix seems to be to change line 743 of sympy/printing/latex.py from `inv_trig_table = ["asin", "acos", "atan", "acot"]` to `inv_trig_table = ["asin", "acos", "atan", "acsc", "asec", "acot"]`

**id 203**
Error pretty printing MatAdd ```py >>> pprint(MatrixSymbol('x', n, n) + MatrixSymbol('y*', n, n)) Traceback (most recent call last): File "./sympy/core/sympify.py", line 368, in sympify expr = parse_expr(a, local_dict=locals, transformations=transformations, evaluate=evaluate) File "./sympy/parsing/sympy_parser.py", line 950, in parse_expr return eval_expr(code, local_dict, global_dict) File "./sympy/parsing/sympy_parser.py", line 863, in eval_expr code, global_dict, local_dict) # take local objects in preference File "<string>", line 1 Symbol ('y' )* ^ SyntaxError: unexpected EOF while parsing During handling of the above exception, another exception occurred: Traceback (most recent call last): File "<stdin>", line 1, in <module> File "./sympy/printing/pretty/pretty.py", line 2371, in pretty_print use_unicode_sqrt_char=use_unicode_sqrt_char)) File "./sympy/printing/pretty/pretty.py", line 2331, in pretty return pp.doprint(expr) File "./sympy/printing/pretty/pretty.py", line 62, in doprint return self._print(expr).render(**self._settings) File "./sympy/printing/printer.py", line 274, in _print return getattr(self, printmethod)(expr, *args, **kwargs) File "./sympy/printing/pretty/pretty.py", line 828, in _print_MatAdd if S(item.args[0]).is_negative: File "./sympy/core/sympify.py", line 370, in sympify raise SympifyError('could not parse %r' % a, exc) sympy.core.sympify.SympifyError: Sympify of expression 'could not parse 'y*'' failed, because of exception being raised: SyntaxError: unexpected EOF while parsing (<string>, line 1) ``` The code shouldn't be using sympify to handle string arguments from MatrixSymbol. I don't even understand what the code is doing. Why does it omit the `+` when the first argument is negative? This seems to assume that the arguments of MatAdd have a certain form, and that they will always print a certain way if they are negative.


Return a JSON object with exactly 20 entries, for ids 184, 185, 186, 187, 188, 189, 190, 191, 192, 193, 194, 195, 196, 197, 198, 199, 200, 201, 202, 203. Nothing else.
