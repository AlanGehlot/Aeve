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

**id 224**
0**-oo produces 0, the documentation says it should produce zoo Using SymPy 1.5.1, evaluate `0**-oo` produces `0`. The documentation for the Pow class states that it should return `ComplexInfinity`, aka `zoo` | expr | value | reason | | :-- | :-- | :--| | `0**-oo` | `zoo` | This is not strictly true, as 0**oo may be oscillating between positive and negative values or rotating in the complex plane. It is convenient, however, when the base is positive.|

**id 225**
Inconsistent behavior for sympify/simplify with ceiling In sympy v1.5.1: ```python In [16]: sympy.sympify('4*ceiling(x/4 - 3/4)', evaluate=False).simplify() Out[16]: 4*ceiling(x/4 - 3/4) In [17]: sympy.sympify('4*ceiling(x/4 - 3/4)', evaluate=True).simplify() Out[17]: 4*ceiling(x/4 - 3/4) ``` In sympy v.1.6.2: ```python In [16]: sympy.sympify('4*ceiling(x/4 - 3/4)', evaluate=False).simplify() Out[16]: 4*ceiling(x/4) - 3 In [17]: sympy.sympify('4*ceiling(x/4 - 3/4)', evaluate=True).simplify() Out [17]: 4*ceiling(x/4 - 3/4) ``` Is there a way to ensure that the behavior is consistent, even though evaluate is equal to `False` when parsing?

**id 226**
convert_to seems to combine orthogonal units Tested in sympy 1.4, not presently in a position to install 1.5+. Simple example. Consider `J = kg*m**2/s**2 => J*s = kg*m**2/s`. The convert_to behavior is odd: ``` >>>convert_to(joule*second,joule) joule**(7/9) ``` I would expect the unchanged original expression back, an expression in terms of base units, or an error. It appears that convert_to can only readily handle conversions where the full unit expression is valid. Note that the following three related examples give sensible results: ``` >>>convert_to(joule*second,joule*second) joule*second ``` ``` >>>convert_to(J*s, kg*m**2/s) kg*m**2/s ``` ``` >>>convert_to(J*s,mins) J*mins/60 ```

**id 227**
_print_SingularityFunction() got an unexpected keyword argument 'exp' On a Jupyter Notebook cell, type the following: ```python from sympy import * from sympy.physics.continuum_mechanics import Beam # Young's modulus E = symbols("E") # length of the beam L = symbols("L") # concentrated load at the end tip of the beam F = symbols("F") # square cross section B, H = symbols("B, H") I = B * H**3 / 12 # numerical values (material: steel) d = {B: 1e-02, H: 1e-02, E: 210e09, L: 0.2, F: 100} b2 = Beam(L, E, I) b2.apply_load(-F, L / 2, -1) b2.apply_support(0, "fixed") R0, M0 = symbols("R_0, M_0") b2.solve_for_reaction_loads(R0, M0) ``` Then: ``` b2.shear_force() ``` The following error appears: ``` --------------------------------------------------------------------------- TypeError Traceback (most recent call last) /usr/local/lib/python3.8/dist-packages/IPython/core/formatters.py in __call__(self, obj) 343 method = get_real_method(obj, self.print_method) 344 if method is not None: --> 345 return method() 346 return None 347 else: /usr/local/lib/python3.8/dist-packages/sympy/interactive/printing.py in _print_latex_png(o) 184 """ 185 if _can_print(o): --> 186 s = latex(o, mode=latex_mode, **settings) 187 if latex_mode == 'plain': 188 s = '$\\displaystyle %s$' % s /usr/local/lib/python3.8/dist-packages/sympy/printing/printer.py in __call__(self, *args, **kwargs) 371 372 def __call__(self, *args, **kwargs): --> 373 return self.__wrapped__(*args, **kwargs) 374 375 @property /usr/local/lib/python3.8/dist-packages/sympy/printing/latex.py in latex(expr, **settings) 2913 2914 """ -> 2915 return LatexPrinter(settings).doprint(expr) 2916 2917 /usr/local/lib/python3.8/dist-packages/sympy/printing/latex.py in doprint(self, expr) 252 253 def doprint(self, expr): --> 254 tex = Printer.doprint(self, expr) 255 256 if self._settings['mode'] == 'plain': /usr/local/lib/python3.8/dist-packages/sympy/printing/printer.py in doprint(self, expr) 289 def doprint(self, expr): 290 """Returns printer's representation for expr (as a string)""" --> 291 return self._str(self._print(expr)) 292 293 def _print(self, expr, **kwargs): /usr/local/lib/python3.8/dist-packages/sympy/printing/printer.py in _pri ... [truncated]

**id 228**
Unexpected `PolynomialError` when using simple `subs()` for particular expressions I am seeing weird behavior with `subs` for particular expressions with hyperbolic sinusoids with piecewise arguments. When applying `subs`, I obtain an unexpected `PolynomialError`. For context, I was umbrella-applying a casting from int to float of all int atoms for a bunch of random expressions before using a tensorflow lambdify to avoid potential tensorflow type errors. You can pretend the expression below has a `+ 1` at the end, but below is the MWE that I could produce. See the expression below, and the conditions in which the exception arises. Sympy version: 1.8.dev ```python from sympy import * from sympy.core.cache import clear_cache x, y, z = symbols('x y z') clear_cache() expr = exp(sinh(Piecewise((x, y > x), (y, True)) / z)) # This works fine expr.subs({1: 1.0}) clear_cache() x, y, z = symbols('x y z', real=True) expr = exp(sinh(Piecewise((x, y > x), (y, True)) / z)) # This fails with "PolynomialError: Piecewise generators do not make sense" expr.subs({1: 1.0}) # error # Now run it again (isympy...) w/o clearing cache and everything works as expected without error expr.subs({1: 1.0}) ``` I am not really sure where the issue is, but I think it has something to do with the order of assumptions in this specific type of expression. Here is what I found- - The error only (AFAIK) happens with `cosh` or `tanh` in place of `sinh`, otherwise it succeeds - The error goes away if removing the division by `z` - The error goes away if removing `exp` (but stays for most unary functions, `sin`, `log`, etc.) - The error only happens with real symbols for `x` and `y` (`z` does not have to be real) Not too sure how to debug this one.

**id 229**
Latex parsing of fractions yields wrong expression due to missing brackets Problematic latex expression: `"\\frac{\\frac{a^3+b}{c}}{\\frac{1}{c^2}}"` is parsed to: `((a**3 + b)/c)/1/(c**2)`. Expected is: `((a**3 + b)/c)/(1/(c**2))`. The missing brackets in the denominator result in a wrong expression. ## Tested on - 1.8 - 1.6.2 ## Reproduce: ``` root@d31ef1c26093:/# python3 Python 3.6.9 (default, Jan 26 2021, 15:33:00) [GCC 8.4.0] on linux Type "help", "copyright", "credits" or "license" for more information. >>> from sympy.parsing.latex import parse_latex >>> parse_latex("\\frac{\\frac{a^3+b}{c}}{\\frac{1}{c^2}}") ((a**3 + b)/c)/1/(c**2)

**id 230**
Bug: maximum recusion depth error when checking is_zero of cosh expression The following code causes a `RecursionError: maximum recursion depth exceeded while calling a Python object` error when checked if it is zero: ``` expr =sympify("cosh(acos(-i + acosh(-g + i)))") expr.is_zero ```

**id 231**
itermonomials returns incorrect monomials when using min_degrees argument `itermonomials` returns incorrect monomials when using optional `min_degrees` argument For example, the following code introduces three symbolic variables and generates monomials with max and min degree of 3: ``` import sympy as sp from sympy.polys.orderings import monomial_key x1, x2, x3 = sp.symbols('x1, x2, x3') states = [x1, x2, x3] max_degrees = 3 min_degrees = 3 monomials = sorted(sp.itermonomials(states, max_degrees, min_degrees=min_degrees), key=monomial_key('grlex', states)) print(monomials) ``` The code returns `[x3**3, x2**3, x1**3]`, when it _should_ also return monomials such as `x1*x2**2, x2*x3**2, etc...` that also have total degree of 3. This behaviour is inconsistent with the documentation that states that > A generator of all monomials `monom` is returned, such that either `min_degree <= total_degree(monom) <= max_degree`... The monomials are also missing when `max_degrees` is increased above `min_degrees`.

**id 232**
detection of infinite solution request ```python >>> solve_poly_system((x - 1,), x, y) Traceback (most recent call last): ... NotImplementedError: only zero-dimensional systems supported (finite number of solutions) >>> solve_poly_system((y - 1,), x, y) <--- this is not handled correctly [(1,)] ``` ```diff diff --git a/sympy/solvers/polysys.py b/sympy/solvers/polysys.py index b9809fd4e9..674322d4eb 100644 --- a/sympy/solvers/polysys.py +++ b/sympy/solvers/polysys.py @@ -240,7 +240,7 @@ def _solve_reduced_system(system, gens, entry=False): univariate = list(filter(_is_univariate, basis)) - if len(univariate) == 1: + if len(univariate) == 1 and len(gens) == 1: f = univariate.pop() else: raise NotImplementedError(filldedent(''' diff --git a/sympy/solvers/tests/test_polysys.py b/sympy/solvers/tests/test_polysys.py index 58419f8762..9e674a6fe6 100644 --- a/sympy/solvers/tests/test_polysys.py +++ b/sympy/solvers/tests/test_polysys.py @@ -48,6 +48,10 @@ def test_solve_poly_system(): raises(NotImplementedError, lambda: solve_poly_system( [z, -2*x*y**2 + x + y**2*z, y**2*(-z - 4) + 2])) raises(PolynomialError, lambda: solve_poly_system([1/x], x)) + raises(NotImplementedError, lambda: solve_poly_system( + Poly(x - 1, x, y), (x, y))) + raises(NotImplementedError, lambda: solve_poly_system( + Poly(y - 1, x, y), (x, y))) def test_solve_biquadratic(): ```

**id 233**
simpify gives `Imaginary coordinates are not permitted.` with evaluate(False) ## Issue `with evaluate(False)` crashes unexpectedly with `Point2D` ## Code ```python import sympy as sp with sp.evaluate(False): sp.S('Point2D(Integer(1),Integer(2))') ``` ## Error ``` Traceback (most recent call last): File "<stdin>", line 1, in <module> File "/home/avinash/.local/lib/python3.8/site-packages/sympy/core/sympify.py", line 472, in sympify expr = parse_expr(a, local_dict=locals, transformations=transformations, evaluate=evaluate) File "/home/avinash/.local/lib/python3.8/site-packages/sympy/parsing/sympy_parser.py", line 1026, in parse_expr raise e from ValueError(f"Error from parse_expr with transformed code: {code!r}") File "/home/avinash/.local/lib/python3.8/site-packages/sympy/parsing/sympy_parser.py", line 1017, in parse_expr rv = eval_expr(code, local_dict, global_dict) File "/home/avinash/.local/lib/python3.8/site-packages/sympy/parsing/sympy_parser.py", line 911, in eval_expr expr = eval( File "<string>", line 1, in <module> File "/home/avinash/.local/lib/python3.8/site-packages/sympy/geometry/point.py", line 912, in __new__ args = Point(*args, **kwargs) File "/home/avinash/.local/lib/python3.8/site-packages/sympy/geometry/point.py", line 153, in __new__ raise ValueError('Imaginary coordinates are not permitted.') ValueError: Imaginary coordinates are not permitted. ``` However, it works without `with evaluate(False)`. Both of following commands work ```python sp.S('Point2D(Integer(1),Integer(2))') sp.S('Point2D(Integer(1),Integer(2))', evaluate=False) ```

**id 234**
cse() has strange behaviour for MatrixSymbol indexing Example: ```python import sympy as sp from pprint import pprint def sub_in_matrixsymbols(exp, matrices): for matrix in matrices: for i in range(matrix.shape[0]): for j in range(matrix.shape[1]): name = "%s_%d_%d" % (matrix.name, i, j) sym = sp.symbols(name) exp = exp.subs(sym, matrix[i, j]) return exp def t44(name): return sp.Matrix(4, 4, lambda i, j: sp.symbols('%s_%d_%d' % (name, i, j))) # Construct matrices of symbols that work with our # expressions. (MatrixSymbols does not.) a = t44("a") b = t44("b") # Set up expression. This is a just a simple example. e = a * b # Put in matrixsymbols. (Gives array-input in codegen.) e2 = sub_in_matrixsymbols(e, [sp.MatrixSymbol("a", 4, 4), sp.MatrixSymbol("b", 4, 4)]) cse_subs, cse_reduced = sp.cse(e2) pprint((cse_subs, cse_reduced)) # Codegen, etc.. print "\nccode:" for sym, expr in cse_subs: constants, not_c, c_expr = sympy.printing.ccode( expr, human=False, assign_to=sympy.printing.ccode(sym), ) assert not constants, constants assert not not_c, not_c print "%s\n" % c_expr ``` This gives the following output: ``` ([(x0, a), (x1, x0[0, 0]), (x2, b), (x3, x2[0, 0]), (x4, x0[0, 1]), (x5, x2[1, 0]), (x6, x0[0, 2]), (x7, x2[2, 0]), (x8, x0[0, 3]), (x9, x2[3, 0]), (x10, x2[0, 1]), (x11, x2[1, 1]), (x12, x2[2, 1]), (x13, x2[3, 1]), (x14, x2[0, 2]), (x15, x2[1, 2]), (x16, x2[2, 2]), (x17, x2[3, 2]), (x18, x2[0, 3]), (x19, x2[1, 3]), (x20, x2[2, 3]), (x21, x2[3, 3]), (x22, x0[1, 0]), (x23, x0[1, 1]), (x24, x0[1, 2]), (x25, x0[1, 3]), (x26, x0[2, 0]), (x27, x0[2, 1]), (x28, x0[2, 2]), (x29, x0[2, 3]), (x30, x0[3, 0]), (x31, x0[3, 1]), (x32, x0[3, 2]), (x33, x0[3, 3])], [Matrix([ [ x1*x3 + x4*x5 + x6*x7 + x8*x9, x1*x10 + x11*x4 + x12*x6 + x13*x8, x1*x14 + x15*x4 + x16*x6 + x17*x8, x1*x18 + x19*x4 + x20*x6 + x21*x8], [x22*x3 + x23*x5 + x24*x7 + x25*x9, x10*x22 + x11*x23 + x12*x24 + x13*x25, x14*x22 + x15*x23 + x16*x24 + x17*x25, x18*x22 + x19*x23 + x20*x24 + x21*x25], [x26*x3 + x27*x5 + x28*x7 + x29*x9, x10*x26 + x11*x27 + x12*x28 + x13*x29, x14*x26 + x15*x27 + x16*x28 + x17*x29, x18*x26 + x19*x27 + x20*x28 + x21*x29], [x3*x30 + x31*x5 + x32*x7 + x33*x9, x10*x30 + x11*x31 + x12* ... [truncated]

**id 235**
display bug while using pretty_print with sympy.vector object in the terminal The following code jumbles some of the outputs in the terminal, essentially by inserting the unit vector in the middle - ```python from sympy import * from sympy.vector import CoordSys3D, Del init_printing() delop = Del() CC_ = CoordSys3D("C") x, y, z = CC_.x, CC_.y, CC_.z xhat, yhat, zhat = CC_.i, CC_.j, CC_.k t = symbols("t") ten = symbols("10", positive=True) eps, mu = 4*pi*ten**(-11), ten**(-5) Bx = 2 * ten**(-4) * cos(ten**5 * t) * sin(ten**(-3) * y) vecB = Bx * xhat vecE = (1/eps) * Integral(delop.cross(vecB/mu).doit(), t) pprint(vecB) print() pprint(vecE) print() pprint(vecE.doit()) ``` Output: ```python ⎛ ⎛y_C⎞ ⎛ 5 ⎞⎞ ⎜2⋅sin⎜───⎟ i_C⋅cos⎝10 ⋅t⎠⎟ ⎜ ⎜ 3⎟ ⎟ ⎜ ⎝10 ⎠ ⎟ ⎜─────────────────────⎟ ⎜ 4 ⎟ ⎝ 10 ⎠ ⎛ ⌠ ⎞ ⎜ ⎮ ⎛y_C⎞ ⎛ 5 ⎞ ⎟ k_C ⎜ ⎮ -2⋅cos⎜───⎟⋅cos⎝10 ⋅t⎠ ⎟ ⎜ ⎮ ⎜ 3⎟ ⎟ ⎜ 11 ⎮ ⎝10 ⎠ ⎟ ⎜10 ⋅⎮ ─────────────────────── dt⎟ ⎜ ⎮ 2 ⎟ ⎜ ⎮ 10 ⎟ ⎜ ⌡ ⎟ ⎜─────────────────────────────────⎟ ⎝ 4⋅π ⎠ ⎛ 4 ⎛ 5 ⎞ ⎛y_C⎞ ⎞ ⎜-10 ⋅sin⎝10 ⋅t⎠⋅cos⎜───⎟ k_C ⎟ ⎜ ⎜ 3⎟ ⎟ ⎜ ⎝10 ⎠ ⎟ ⎜─────────────────────────⎟ ⎝ 2⋅π ⎠ ```

**id 236**
Python code printer not respecting tuple with one element Hi, Thanks for the recent updates in SymPy! I'm trying to update my code to use SymPy 1.10 but ran into an issue with the Python code printer. MWE: ```python import inspect from sympy import lambdify inspect.getsource(lambdify([], tuple([1]))) ``` SymPy 1.9 and under outputs: ``` 'def _lambdifygenerated():\n return (1,)\n' ``` But SymPy 1.10 gives ``` 'def _lambdifygenerated():\n return (1)\n' ``` Note the missing comma after `1` that causes an integer to be returned instead of a tuple. For tuples with two or more elements, the generated code is correct: ```python inspect.getsource(lambdify([], tuple([1, 2]))) ``` In SymPy 1.10 and under, outputs: ``` 'def _lambdifygenerated():\n return (1, 2)\n' ``` This result is expected. Not sure if this is a regression. As this breaks my program which assumes the return type to always be a tuple, could you suggest a workaround from the code generation side? Thank you.

**id 237**
SI._collect_factor_and_dimension() cannot properly detect that exponent is dimensionless How to reproduce: ```python from sympy import exp from sympy.physics import units from sympy.physics.units.systems.si import SI expr = units.second / (units.ohm * units.farad) dim = SI._collect_factor_and_dimension(expr)[1] assert SI.get_dimension_system().is_dimensionless(dim) buggy_expr = 100 + exp(expr) SI._collect_factor_and_dimension(buggy_expr) # results in ValueError: Dimension of "exp(second/(farad*ohm))" is Dimension(time/(capacitance*impedance)), but it should be Dimension(1) ```

**id 238**
Cannot parse Greek characters (and possibly others) in parse_mathematica The old Mathematica parser `mathematica` in the package `sympy.parsing.mathematica` was able to parse e.g. Greek characters. Hence the following example works fine: ``` from sympy.parsing.mathematica import mathematica mathematica('λ') Out[]: λ ``` As of SymPy v. 1.11, the `mathematica` function is deprecated, and is replaced by `parse_mathematica`. This function, however, seems unable to handle the simple example above: ``` from sympy.parsing.mathematica import parse_mathematica parse_mathematica('λ') Traceback (most recent call last): ... File "<string>", line unknown SyntaxError: unable to create a single AST for the expression ``` This appears to be due to a bug in `parse_mathematica`, which is why I have opened this issue. Thanks in advance! Cannot parse Greek characters (and possibly others) in parse_mathematica The old Mathematica parser `mathematica` in the package `sympy.parsing.mathematica` was able to parse e.g. Greek characters. Hence the following example works fine: ``` from sympy.parsing.mathematica import mathematica mathematica('λ') Out[]: λ ``` As of SymPy v. 1.11, the `mathematica` function is deprecated, and is replaced by `parse_mathematica`. This function, however, seems unable to handle the simple example above: ``` from sympy.parsing.mathematica import parse_mathematica parse_mathematica('λ') Traceback (most recent call last): ... File "<string>", line unknown SyntaxError: unable to create a single AST for the expression ``` This appears to be due to a bug in `parse_mathematica`, which is why I have opened this issue. Thanks in advance!

**id 239**
Bug in expand of TensorProduct + Workaround + Fix ### Error description The expansion of a TensorProduct object stops incomplete if summands in the tensor product factors have (scalar) factors, e.g. ``` from sympy import * from sympy.physics.quantum import * U = Operator('U') V = Operator('V') P = TensorProduct(2*U - V, U + V) print(P) # (2*U - V)x(U + V) print(P.expand(tensorproduct=True)) #result: 2*Ux(U + V) - Vx(U + V) #expansion has missed 2nd tensor factor and is incomplete ``` This is clearly not the expected behaviour. It also effects other functions that rely on .expand(tensorproduct=True), as e.g. qapply() . ### Work around Repeat .expand(tensorproduct=True) as may times as there are tensor factors, resp. until the expanded term does no longer change. This is however only reasonable in interactive session and not in algorithms. ### Code Fix .expand relies on the method TensorProduct._eval_expand_tensorproduct(). The issue arises from an inprecise check in TensorProduct._eval_expand_tensorproduct() whether a recursive call is required; it fails when the creation of a TensorProduct object returns commutative (scalar) factors up front: in that case the constructor returns a Mul(c_factors, TensorProduct(..)). I thus propose the following code fix in TensorProduct._eval_expand_tensorproduct() in quantum/tensorproduct.py. I have marked the four lines to be added / modified: ``` def _eval_expand_tensorproduct(self, **hints): ... for aa in args[i].args: tp = TensorProduct(*args[:i] + (aa,) + args[i + 1:]) c_part, nc_part = tp.args_cnc() #added if len(nc_part)==1 and isinstance(nc_part[0], TensorProduct): #modified nc_part = (nc_part[0]._eval_expand_tensorproduct(), ) #modified add_args.append(Mul(*c_part)*Mul(*nc_part)) #modified break ... ``` The fix splits of commutative (scalar) factors from the tp returned. The TensorProduct object will be the one nc factor in nc_part (see TensorProduct.__new__ constructor), if any. Note that the constructor will return 0 if a tensor factor is 0, so there is no guarantee that tp contains a TensorProduct object (e.g. TensorProduct(U-U, U+V).

**id 240**
collect_factor_and_dimension does not detect equivalent dimensions in addition Code to reproduce: ```python from sympy.physics import units from sympy.physics.units.systems.si import SI v1 = units.Quantity('v1') SI.set_quantity_dimension(v1, units.velocity) SI.set_quantity_scale_factor(v1, 2 * units.meter / units.second) a1 = units.Quantity('a1') SI.set_quantity_dimension(a1, units.acceleration) SI.set_quantity_scale_factor(a1, -9.8 * units.meter / units.second**2) t1 = units.Quantity('t1') SI.set_quantity_dimension(t1, units.time) SI.set_quantity_scale_factor(t1, 5 * units.second) expr1 = a1*t1 + v1 SI._collect_factor_and_dimension(expr1) ``` Results in: ``` Traceback (most recent call last): File "<stdin>", line 1, in <module> File "C:\Python\Python310\lib\site-packages\sympy\physics\units\unitsystem.py", line 179, in _collect_factor_and_dimension raise ValueError( ValueError: Dimension of "v1" is Dimension(velocity), but it should be Dimension(acceleration*time) ```


Return a JSON object with exactly 17 entries, for ids 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240. Nothing else.
