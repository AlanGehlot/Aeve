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

**id 204**
lambdify does not work with certain MatrixSymbol names even with dummify=True `lambdify` is happy with curly braces in a symbol name and with `MatrixSymbol`s, but not with both at the same time, even if `dummify` is `True`. Here is some basic code that gives the error. ``` import sympy as sy curlyx = sy.symbols("{x}") v = sy.MatrixSymbol("v", 2, 1) curlyv = sy.MatrixSymbol("{v}", 2, 1) ``` The following two lines of code work: ``` curlyScalarId = sy.lambdify(curlyx, curlyx) vectorId = sy.lambdify(v,v) ``` The following two lines of code give a `SyntaxError`: ``` curlyVectorId = sy.lambdify(curlyv, curlyv) curlyVectorIdDummified = sy.lambdify(curlyv, curlyv, dummify=True) ```

**id 205**
can't simplify sin/cos with Rational? latest cloned sympy, python 3 on windows firstly, cos, sin with symbols can be simplified; rational number can be simplified ```python from sympy import * x, y = symbols('x, y', real=True) r = sin(x)*sin(y) + cos(x)*cos(y) print(r) print(r.simplify()) print() r = Rational(1, 50) - Rational(1, 25) print(r) print(r.simplify()) print() ``` says ```cmd sin(x)*sin(y) + cos(x)*cos(y) cos(x - y) -1/50 -1/50 ``` but ```python t1 = Matrix([sin(Rational(1, 50)), cos(Rational(1, 50)), 0]) t2 = Matrix([sin(Rational(1, 25)), cos(Rational(1, 25)), 0]) r = t1.dot(t2) print(r) print(r.simplify()) print() r = sin(Rational(1, 50))*sin(Rational(1, 25)) + cos(Rational(1, 50))*cos(Rational(1, 25)) print(r) print(r.simplify()) print() print(acos(r)) print(acos(r).simplify()) print() ``` says ```cmd sin(1/50)*sin(1/25) + cos(1/50)*cos(1/25) sin(1/50)*sin(1/25) + cos(1/50)*cos(1/25) sin(1/50)*sin(1/25) + cos(1/50)*cos(1/25) sin(1/50)*sin(1/25) + cos(1/50)*cos(1/25) acos(sin(1/50)*sin(1/25) + cos(1/50)*cos(1/25)) acos(sin(1/50)*sin(1/25) + cos(1/50)*cos(1/25)) ```

**id 206**
Indexed matrix-expression LaTeX printer is not compilable ```python i, j, k = symbols("i j k") M = MatrixSymbol("M", k, k) N = MatrixSymbol("N", k, k) latex((M*N)[i, j]) ``` The LaTeX string produced by the last command is: ``` \sum_{i_{1}=0}^{k - 1} M_{i, _i_1} N_{_i_1, j} ``` LaTeX complains about a double subscript `_`. This expression won't render in MathJax either.

**id 207**
Some issues with idiff idiff doesn't support Eq, and it also doesn't support f(x) instead of y. Both should be easy to correct. ``` >>> idiff(Eq(y*exp(y), x*exp(x)), y, x) Traceback (most recent call last): File "<stdin>", line 1, in <module> File "./sympy/geometry/util.py", line 582, in idiff yp = solve(eq.diff(x), dydx)[0].subs(derivs) IndexError: list index out of range >>> idiff(f(x)*exp(f(x)) - x*exp(x), f(x), x) Traceback (most recent call last): File "<stdin>", line 1, in <module> File "./sympy/geometry/util.py", line 574, in idiff raise ValueError("expecting x-dependent symbol(s) but got: %s" % y) ValueError: expecting x-dependent symbol(s) but got: f(x) >>> idiff(y*exp(y)- x*exp(x), y, x) (x + 1)*exp(x - y)/(y + 1) ```

**id 208**
Product pretty print could be improved This is what the pretty printing for `Product` looks like: ``` >>> pprint(Product(1, (n, 1, oo))) ∞ ┬───┬ │ │ 1 │ │ n = 1 >>> pprint(Product(1/n, (n, 1, oo))) ∞ ┬──────┬ │ │ 1 │ │ ─ │ │ n │ │ n = 1 >>> pprint(Product(1/n**2, (n, 1, oo))) ∞ ┬────────┬ │ │ 1 │ │ ── │ │ 2 │ │ n │ │ n = 1 >>> pprint(Product(1, (n, 1, oo)), use_unicode=False) oo _____ | | 1 | | n = 1 >>> pprint(Product(1/n, (n, 1, oo)), use_unicode=False) oo ________ | | 1 | | - | | n | | n = 1 >>> pprint(Product(1/n**2, (n, 1, oo)), use_unicode=False) oo __________ | | 1 | | -- | | 2 | | n | | n = 1 ``` (if those don't look good in your browser copy paste them into the terminal) This could be improved: - Why is there always an empty line at the bottom of the ∏? Keeping everything below the horizontal line is good, but the bottom looks asymmetric, and it makes the ∏ bigger than it needs to be. - The ∏ is too fat IMO. - It might look better if we extended the top bar. I'm unsure about this. Compare this ``` ∞ ─┬─────┬─ │ │ 1 │ │ ── │ │ 2 │ │ n n = 1 ``` That's still almost twice as wide as the equivalent Sum, but if you make it much skinnier it starts to look bad. ``` ∞ ____ ╲ ╲ 1 ╲ ── ╱ 2 ╱ n ╱ ‾‾‾‾ n = 1 ```

**id 209**
autowrap with cython backend fails when array arguments do not appear in wrapped expr When using the cython backend for autowrap, it appears that the code is not correctly generated when the function in question has array arguments that do not appear in the final expression. A minimal counterexample is: ```python from sympy.utilities.autowrap import autowrap from sympy import MatrixSymbol import numpy as np x = MatrixSymbol('x', 2, 1) expr = 1.0 f = autowrap(expr, args=(x,), backend='cython') f(np.array([[1.0, 2.0]])) ``` This should of course return `1.0` but instead fails with: ```python TypeError: only size-1 arrays can be converted to Python scalars ``` A little inspection reveals that this is because the corresponding C function is generated with an incorrect signature: ```C double autofunc(double x) { double autofunc_result; autofunc_result = 1.0; return autofunc_result; } ``` (`x` should be `double *`, not `double` in this case) I've found that this error won't occur so long as `expr` depends at least in part on each argument. For example this slight modification of the above counterexample works perfectly: ```python from sympy.utilities.autowrap import autowrap from sympy import MatrixSymbol import numpy as np x = MatrixSymbol('x', 2, 1) # now output depends on x expr = x[0,0] f = autowrap(expr, args=(x,), backend='cython') # returns 1.0 as expected, without failure f(np.array([[1.0, 2.0]])) ``` This may seem like a silly issue ("why even have `x` as an argument if it doesn't appear in the expression you're trying to evaluate?"). But of course in interfacing with external libraries (e.g. for numerical integration), one often needs functions to have a pre-defined signature regardless of whether a given argument contributes to the output. I think I've identified the problem in `codegen` and will suggest a PR shortly.

**id 210**
Intersection should remove duplicates ```python >>> Intersection({1},{1},{x}) EmptySet() >>> Intersection({1},{x}) {1} ``` The answer should be `Piecewise(({1}, Eq(x, 1)), (S.EmptySet, True))` or remain unevaluated. The routine should give the same answer if duplicates are present; my initial guess is that duplicates should just be removed at the outset of instantiation. Ordering them will produce canonical processing.

**id 211**
simplify(cos(x)**I): Invalid comparison of complex I (fu.py) ``` >>> from sympy import * >>> x = Symbol('x') >>> print(simplify(cos(x)**I)) Traceback (most recent call last): File "<stdin>", line 1, in <module> File "/home/e/se/sympy/simplify/simplify.py", line 587, in simplify expr = trigsimp(expr, deep=True) File "/home/e/se/sympy/simplify/trigsimp.py", line 508, in trigsimp return trigsimpfunc(expr) File "/home/e/se/sympy/simplify/trigsimp.py", line 501, in <lambda> 'matching': (lambda x: futrig(x)), File "/home/e/se/sympy/simplify/trigsimp.py", line 1101, in futrig e = bottom_up(e, lambda x: _futrig(x, **kwargs)) File "/home/e/se/sympy/simplify/simplify.py", line 1081, in bottom_up rv = F(rv) File "/home/e/se/sympy/simplify/trigsimp.py", line 1101, in <lambda> e = bottom_up(e, lambda x: _futrig(x, **kwargs)) File "/home/e/se/sympy/simplify/trigsimp.py", line 1169, in _futrig e = greedy(tree, objective=Lops)(e) File "/home/e/se/sympy/strategies/core.py", line 115, in minrule return min([rule(expr) for rule in rules], key=objective) File "/home/e/se/sympy/strategies/core.py", line 115, in <listcomp> return min([rule(expr) for rule in rules], key=objective) File "/home/e/se/sympy/strategies/core.py", line 44, in chain_rl expr = rule(expr) File "/home/e/se/sympy/simplify/fu.py", line 566, in TR6 return _TR56(rv, cos, sin, lambda x: 1 - x, max=max, pow=pow) File "/home/e/se/sympy/simplify/fu.py", line 524, in _TR56 return bottom_up(rv, _f) File "/home/e/se/sympy/simplify/simplify.py", line 1081, in bottom_up rv = F(rv) File "/home/e/se/sympy/simplify/fu.py", line 504, in _f if (rv.exp < 0) == True: File "/home/e/se/sympy/core/expr.py", line 406, in __lt__ raise TypeError("Invalid comparison of complex %s" % me) TypeError: Invalid comparison of complex I ```

**id 212**
Exception when multiplying BlockMatrix containing ZeroMatrix blocks When a block matrix with zero blocks is defined ``` >>> from sympy import * >>> a = MatrixSymbol("a", 2, 2) >>> z = ZeroMatrix(2, 2) >>> b = BlockMatrix([[a, z], [z, z]]) ``` then block-multiplying it once seems to work fine: ``` >>> block_collapse(b * b) Matrix([ [a**2, 0], [0, 0]]) >>> b._blockmul(b) Matrix([ [a**2, 0], [0, 0]]) ``` but block-multiplying twice throws an exception: ``` >>> block_collapse(b * b * b) Traceback (most recent call last): File "<stdin>", line 1, in <module> File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/matrices/expressions/blockmatrix.py", line 297, in block_collapse result = rule(expr) File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/strategies/core.py", line 11, in exhaustive_rl new, old = rule(expr), expr File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/strategies/core.py", line 44, in chain_rl expr = rule(expr) File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/strategies/core.py", line 11, in exhaustive_rl new, old = rule(expr), expr File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/strategies/core.py", line 33, in conditioned_rl return rule(expr) File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/strategies/core.py", line 95, in switch_rl return rl(expr) File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/matrices/expressions/blockmatrix.py", line 361, in bc_matmul matrices[i] = A._blockmul(B) File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/matrices/expressions/blockmatrix.py", line 91, in _blockmul self.colblocksizes == other.rowblocksizes): File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/matrices/expressions/blockmatrix.py", line 80, in colblocksizes return [self.blocks[0, i].cols for i in range(self.blockshape[1])] File "/home/jan/.pyenv/versions/3.7.4/lib/python3.7/site-packages/sympy/matrices/expressions/blockmatrix.py", line 80, in <listcomp> return [self.blocks[0, i].cols for i in range(self.blockshape[1])] AttributeError: 'Zero' object has no attribute  ... [truncated]

**id 213**
Sympy incorrectly attempts to eval reprs in its __eq__ method Passing strings produced by unknown objects into eval is **very bad**. It is especially surprising for an equality check to trigger that kind of behavior. This should be fixed ASAP. Repro code: ``` import sympy class C: def __repr__(self): return 'x.y' _ = sympy.Symbol('x') == C() ``` Results in: ``` E AttributeError: 'Symbol' object has no attribute 'y' ``` On the line: ``` expr = eval( code, global_dict, local_dict) # take local objects in preference ``` Where code is: ``` Symbol ('x' ).y ``` Full trace: ``` FAILED [100%] class C: def __repr__(self): return 'x.y' > _ = sympy.Symbol('x') == C() _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ sympy/core/expr.py:124: in __eq__ other = sympify(other) sympy/core/sympify.py:385: in sympify expr = parse_expr(a, local_dict=locals, transformations=transformations, evaluate=evaluate) sympy/parsing/sympy_parser.py:1011: in parse_expr return eval_expr(code, local_dict, global_dict) sympy/parsing/sympy_parser.py:906: in eval_expr code, global_dict, local_dict) # take local objects in preference _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ > ??? E AttributeError: 'Symbol' object has no attribute 'y' <string>:1: AttributeError ``` Related issue: an unknown object whose repr is `x` will incorrectly compare as equal to a sympy symbol x: ``` class C: def __repr__(self): return 'x' assert sympy.Symbol('x') != C() # fails ```

**id 214**
diophantine: incomplete results depending on syms order with permute=True ``` In [10]: diophantine(n**4 + m**4 - 2**4 - 3**4, syms=(m,n), permute=True) Out[10]: {(-3, -2), (-3, 2), (-2, -3), (-2, 3), (2, -3), (2, 3), (3, -2), (3, 2)} In [11]: diophantine(n**4 + m**4 - 2**4 - 3**4, syms=(n,m), permute=True) Out[11]: {(3, 2)} ``` diophantine: incomplete results depending on syms order with permute=True ``` In [10]: diophantine(n**4 + m**4 - 2**4 - 3**4, syms=(m,n), permute=True) Out[10]: {(-3, -2), (-3, 2), (-2, -3), (-2, 3), (2, -3), (2, 3), (3, -2), (3, 2)} In [11]: diophantine(n**4 + m**4 - 2**4 - 3**4, syms=(n,m), permute=True) Out[11]: {(3, 2)} ```

**id 215**
nthroot_mod function misses one root of x = 0 mod p. When in the equation x**n = a mod p , when a % p == 0. Then x = 0 mod p is also a root of this equation. But right now `nthroot_mod` does not check for this condition. `nthroot_mod(17*17, 5 , 17)` has a root `0 mod 17`. But it does not return it.

**id 216**
expr.atoms() should return objects with no args instead of subclasses of Atom `expr.atoms()` with no arguments returns subclasses of `Atom` in `expr`. But the correct definition of a leaf node should be that it has no `.args`. This should be easy to fix, but one needs to check that this doesn't affect the performance.

**id 217**
BlockDiagMatrix with one element cannot be converted to regular Matrix Creating a BlockDiagMatrix with one Matrix element will raise if trying to convert it back to a regular Matrix: ```python M = sympy.Matrix([[1, 2], [3, 4]]) D = sympy.BlockDiagMatrix(M) B = sympy.Matrix(D) ``` ``` Traceback (most recent call last): File "<ipython-input-37-5b65c1f8f23e>", line 3, in <module> B = sympy.Matrix(D) File "/home/rikard/.local/lib/python3.7/site-packages/sympy/matrices/dense.py", line 430, in __new__ return cls._new(*args, **kwargs) File "/home/rikard/.local/lib/python3.7/site-packages/sympy/matrices/dense.py", line 442, in _new rows, cols, flat_list = cls._handle_creation_inputs(*args, **kwargs) File "/home/rikard/.local/lib/python3.7/site-packages/sympy/matrices/matrices.py", line 2528, in _handle_creation_inputs return args[0].rows, args[0].cols, args[0].as_explicit()._mat File "/home/rikard/.local/lib/python3.7/site-packages/sympy/matrices/expressions/matexpr.py", line 340, in as_explicit for i in range(self.rows)]) File "/home/rikard/.local/lib/python3.7/site-packages/sympy/matrices/expressions/matexpr.py", line 340, in <listcomp> for i in range(self.rows)]) File "/home/rikard/.local/lib/python3.7/site-packages/sympy/matrices/expressions/matexpr.py", line 339, in <listcomp> for j in range(self.cols)] File "/home/rikard/.local/lib/python3.7/site-packages/sympy/matrices/expressions/matexpr.py", line 289, in __getitem__ return self._entry(i, j) File "/home/rikard/.local/lib/python3.7/site-packages/sympy/matrices/expressions/blockmatrix.py", line 248, in _entry return self.blocks[row_block, col_block][i, j] TypeError: 'One' object is not subscriptable ``` Instead having two elements will work as expected: ```python M = sympy.Matrix([[1, 2], [3, 4]]) D = sympy.BlockDiagMatrix(M, M) B = sympy.Matrix(D) ``` ``` Matrix([ [1, 2, 0, 0], [3, 4, 0, 0], [0, 0, 1, 2], [0, 0, 3, 4]]) ``` This issue exists for sympy 1.5.1 but not for sympy 1.4

**id 218**
sqf and sqf_list output is not consistant The example below is wrong in the sense that we should have (x*_2 - 5_x + 6, 3) and not 2 factors of multiplicity 3. ``` > sqf_list( (x**2 + 1) * (x - 1)**2 * (x - 2)**3 * (x - 3)**3 ) > (1, [(x**2 + 1, 1), (x - 1, 2), (x - 3, 3), (x - 2, 3)]) ``` whereas below is correct --- one factor of multiplicity 2 ``` > sqf_list( x**5 - 2*x**4 - 2*x**3 + 4*x**2 + x - 2 ) > (1, [(x - 2, 1), (x**2 - 1, 2)]) ```

**id 219**
uniq modifies list argument When you iterate over a dictionary or set and try to modify it while doing so you get an error from Python: ```python >>> multiset('THISTLE') {'T': 2, 'H': 1, 'I': 1, 'S': 1, 'L': 1, 'E': 1} >>> for i in _: ... _.pop(i) ... 2 Traceback (most recent call last): File "<stdin>", line 1, in <module> RuntimeError: dictionary changed size during iteration ``` It would be good to do the same thing from within `uniq` because the output will silently be wrong if you modify a passed list: ```python >>> f=list('THISTLE') >>> for i in uniq(f): ... f.remove(i) ... i ... 'T' 'I' 'L' ``` I think this would entail recording the size at the start and then checking the size and raising a similar RuntimeError if the size changes.

**id 220**
Wrong matrix element fetched from BlockMatrix Given this code: ``` from sympy import * n, i = symbols('n, i', integer=True) A = MatrixSymbol('A', 1, 1) B = MatrixSymbol('B', n, 1) C = BlockMatrix([[A], [B]]) print('C is') pprint(C) print('C[i, 0] is') pprint(C[i, 0]) ``` I get this output: ``` C is ⎡A⎤ ⎢ ⎥ ⎣B⎦ C[i, 0] is (A)[i, 0] ``` `(A)[i, 0]` is the wrong here. `C[i, 0]` should not be simplified as that element may come from either `A` or `B`.

**id 221**
sympy.polys.factortools.dmp_zz_mignotte_bound improvement The method `dup_zz_mignotte_bound(f, K)` can be significantly improved by using the **Knuth-Cohen bound** instead. After our research with Prof. Ag.Akritas we have implemented the Knuth-Cohen bound among others, and compare them among dozens of polynomials with different degree, density and coefficients range. Considering the results and the feedback from Mr.Kalevi Suominen, our proposal is that the mignotte_bound should be replaced by the knuth-cohen bound. Also, `dmp_zz_mignotte_bound(f, u, K)` for mutli-variants polynomials should be replaced appropriately.

**id 222**
Point.vel() should calculate the velocity if possible If you specify the orientation of two reference frames and then ask for the angular velocity between the two reference frames the angular velocity will be calculated. But if you try to do the same thing with velocities, this doesn't work. See below: ``` In [1]: import sympy as sm In [2]: import sympy.physics.mechanics as me In [3]: A = me.ReferenceFrame('A') In [5]: q = me.dynamicsymbols('q') In [6]: B = A.orientnew('B', 'Axis', (q, A.x)) In [7]: B.ang_vel_in(A) Out[7]: q'*A.x In [9]: P = me.Point('P') In [10]: Q = me.Point('Q') In [11]: r = q*A.x + 2*q*A.y In [12]: Q.set_pos(P, r) In [13]: Q.vel(A) --------------------------------------------------------------------------- ValueError Traceback (most recent call last) <ipython-input-13-0fc8041904cc> in <module> ----> 1 Q.vel(A) ~/miniconda3/lib/python3.6/site-packages/sympy/physics/vector/point.py in vel(self, frame) 453 if not (frame in self._vel_dict): 454 raise ValueError('Velocity of point ' + self.name + ' has not been' --> 455 ' defined in ReferenceFrame ' + frame.name) 456 return self._vel_dict[frame] 457 ValueError: Velocity of point Q has not been defined in ReferenceFrame A ``` The expected result of the `Q.vel(A)` should be: ``` In [14]: r.dt(A) Out[14]: q'*A.x + 2*q'*A.y ``` I think that this is possible. Maybe there is a reason it isn't implemented. But we should try to implement it because it is confusing why this works for orientations and not positions.

**id 223**
partitions() reusing the output dictionaries The partitions() iterator in sympy.utilities.iterables reuses the output dictionaries. There is a caveat about it in the docstring. I'm wondering if it's really that important for it to do this. It shouldn't be that much of a performance loss to copy the dictionary before yielding it. This behavior is very confusing. It means that something as simple as list(partitions()) will give an apparently wrong result. And it can lead to much more subtle bugs if the partitions are used in a nontrivial way.


Return a JSON object with exactly 20 entries, for ids 204, 205, 206, 207, 208, 209, 210, 211, 212, 213, 214, 215, 216, 217, 218, 219, 220, 221, 222, 223. Nothing else.
