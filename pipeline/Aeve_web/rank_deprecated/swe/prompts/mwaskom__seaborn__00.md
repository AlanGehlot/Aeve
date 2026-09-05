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

# The directories of mwaskom/seaborn  (name, then how many Python files it holds)
  ci  (2)
  doc  (1)
  doc/sphinxext  (2)
  doc/tools  (4)
  examples  (49)
  seaborn  (21)
  seaborn/_core  (11)
  seaborn/_marks  (7)
  seaborn/_stats  (7)
  seaborn/colors  (3)
  seaborn/external  (6)

# The reports

**id 120**
pairplot fails with hue_order not containing all hue values in seaborn 0.11.1 In seaborn < 0.11, one could plot only a subset of the values in the hue column, by passing a hue_order list containing only the desired values. Points with hue values not in the list were simply not plotted. ```python iris = sns.load_dataset("iris")` # The hue column contains three different species; here we want to plot two sns.pairplot(iris, hue="species", hue_order=["setosa", "versicolor"]) ``` This no longer works in 0.11.1. Passing a hue_order list that does not contain some of the values in the hue column raises a long, ugly error traceback. The first exception arises in seaborn/_core.py: ``` TypeError: ufunc 'isnan' not supported for the input types, and the inputs could not be safely coerced to any supported types according to the casting rule ''safe'' ``` seaborn version: 0.11.1 matplotlib version: 3.3.2 matplotlib backends: MacOSX, Agg or jupyter notebook inline.

**id 121**
PolyFit is not robust to missing data ```python so.Plot([1, 2, 3, None, 4], [1, 2, 3, 4, 5]).add(so.Line(), so.PolyFit()) ``` <details><summary>Traceback</summary> ```python-traceback --------------------------------------------------------------------------- LinAlgError Traceback (most recent call last) File ~/miniconda3/envs/seaborn-py39-latest/lib/python3.9/site-packages/IPython/core/formatters.py:343, in BaseFormatter.__call__(self, obj) 341 method = get_real_method(obj, self.print_method) 342 if method is not None: --> 343 return method() 344 return None 345 else: File ~/code/seaborn/seaborn/_core/plot.py:265, in Plot._repr_png_(self) 263 def _repr_png_(self) -> tuple[bytes, dict[str, float]]: --> 265 return self.plot()._repr_png_() File ~/code/seaborn/seaborn/_core/plot.py:804, in Plot.plot(self, pyplot) 800 """ 801 Compile the plot spec and return the Plotter object. 802 """ 803 with theme_context(self._theme_with_defaults()): --> 804 return self._plot(pyplot) File ~/code/seaborn/seaborn/_core/plot.py:822, in Plot._plot(self, pyplot) 819 plotter._setup_scales(self, common, layers, coord_vars) 821 # Apply statistical transform(s) --> 822 plotter._compute_stats(self, layers) 824 # Process scale spec for semantic variables and coordinates computed by stat 825 plotter._setup_scales(self, common, layers) File ~/code/seaborn/seaborn/_core/plot.py:1110, in Plotter._compute_stats(self, spec, layers) 1108 grouper = grouping_vars 1109 groupby = GroupBy(grouper) -> 1110 res = stat(df, groupby, orient, scales) 1112 if pair_vars: 1113 data.frames[coord_vars] = res File ~/code/seaborn/seaborn/_stats/regression.py:41, in PolyFit.__call__(self, data, groupby, orient, scales) 39 def __call__(self, data, groupby, orient, scales): ---> 41 return groupby.apply(data, self._fit_predict) File ~/code/seaborn/seaborn/_core/groupby.py:109, in GroupBy.apply(self, data, func, *args, **kwargs) 106 grouper, groups = self._get_groups(data) 108 if not grouper: --> 109 return self._reorder_columns(func(data, *args, **kwargs), data) 111 parts = {} 112 for key, part_df in data.groupby(grouper, sort=False): File ~/code/seaborn/seaborn/_stats/regression.py:30, in PolyFit._fit_predict(self, d ... [truncated]

**id 122**
Color mapping fails with boolean data ```python so.Plot(["a", "b"], [1, 2], color=[True, False]).add(so.Bar()) ``` ```python-traceback --------------------------------------------------------------------------- TypeError Traceback (most recent call last) ... File ~/code/seaborn/seaborn/_core/plot.py:841, in Plot._plot(self, pyplot) 838 plotter._compute_stats(self, layers) 840 # Process scale spec for semantic variables and coordinates computed by stat --> 841 plotter._setup_scales(self, common, layers) 843 # TODO Remove these after updating other methods 844 # ---- Maybe have debug= param that attaches these when True? 845 plotter._data = common File ~/code/seaborn/seaborn/_core/plot.py:1252, in Plotter._setup_scales(self, p, common, layers, variables) 1250 self._scales[var] = Scale._identity() 1251 else: -> 1252 self._scales[var] = scale._setup(var_df[var], prop) 1254 # Everything below here applies only to coordinate variables 1255 # We additionally skip it when we're working with a value 1256 # that is derived from a coordinate we've already processed. 1257 # e.g., the Stat consumed y and added ymin/ymax. In that case, 1258 # we've already setup the y scale and ymin/max are in scale space. 1259 if axis is None or (var != coord and coord in p._variables): File ~/code/seaborn/seaborn/_core/scales.py:351, in ContinuousBase._setup(self, data, prop, axis) 349 vmin, vmax = axis.convert_units((vmin, vmax)) 350 a = forward(vmin) --> 351 b = forward(vmax) - forward(vmin) 353 def normalize(x): 354 return (x - a) / b TypeError: numpy boolean subtract, the `-` operator, is not supported, use the bitwise_xor, the `^` operator, or the logical_xor function instead. ```

**id 123**
pairplot raises KeyError with MultiIndex DataFrame When trying to pairplot a MultiIndex DataFrame, `pairplot` raises a `KeyError`: MRE: ```python import numpy as np import pandas as pd import seaborn as sns data = { ("A", "1"): np.random.rand(100), ("A", "2"): np.random.rand(100), ("B", "1"): np.random.rand(100), ("B", "2"): np.random.rand(100), } df = pd.DataFrame(data) sns.pairplot(df) ``` Output: ``` [c:\Users\KLuu\anaconda3\lib\site-packages\seaborn\axisgrid.py](file:///C:/Users/KLuu/anaconda3/lib/site-packages/seaborn/axisgrid.py) in pairplot(data, hue, hue_order, palette, vars, x_vars, y_vars, kind, diag_kind, markers, height, aspect, corner, dropna, plot_kws, diag_kws, grid_kws, size) 2142 diag_kws.setdefault("legend", False) 2143 if diag_kind == "hist": -> 2144 grid.map_diag(histplot, **diag_kws) 2145 elif diag_kind == "kde": 2146 diag_kws.setdefault("fill", True) [c:\Users\KLuu\anaconda3\lib\site-packages\seaborn\axisgrid.py](file:///C:/Users/KLuu/anaconda3/lib/site-packages/seaborn/axisgrid.py) in map_diag(self, func, **kwargs) 1488 plt.sca(ax) 1489 -> 1490 vector = self.data[var] 1491 if self._hue_var is not None: 1492 hue = self.data[self._hue_var] [c:\Users\KLuu\anaconda3\lib\site-packages\pandas\core\frame.py](file:///C:/Users/KLuu/anaconda3/lib/site-packages/pandas/core/frame.py) in __getitem__(self, key) 3765 if is_iterator(key): 3766 key = list(key) -> 3767 indexer = self.columns._get_indexer_strict(key, "columns")[1] 3768 3769 # take() does not accept boolean indexers [c:\Users\KLuu\anaconda3\lib\site-packages\pandas\core\indexes\multi.py](file:///C:/Users/KLuu/anaconda3/lib/site-packages/pandas/core/indexes/multi.py) in _get_indexer_strict(self, key, axis_name) 2534 indexer = self._get_indexer_level_0(keyarr) 2535 -> 2536 self._raise_if_missing(key, indexer, axis_name) 2537 return self[indexer], indexer 2538 [c:\Users\KLuu\anaconda3\lib\site-packages\pandas\core\indexes\multi.py](file:///C:/Users/KLuu/anaconda3/lib/site-packages/pandas/core/indexes/multi.py) in _raise_if_missing(self, key, indexer, axis_name) 2552 cmask = check == -1 2553 if cmask.any(): -> 2554 raise KeyError(f"{keyarr[cmask]} not in index") 2555 # We get here when levels sti ... [truncated]


Return a JSON object with exactly 4 entries, for ids 120, 121, 122, 123. Nothing else.
