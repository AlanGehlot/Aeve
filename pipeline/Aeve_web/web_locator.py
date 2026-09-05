"""Aeve_web/web_locator.py -- NOT A COPY. The one implementation lives in
`thinking/web_locator.py`; this makes `import web_locator` return that exact
module object.

WHY A SHIM RATHER THAN A SECOND FILE

There were two byte-identical copies. Byte-identical is a state, not a
property: the moment one is edited the agent and the ranking pipeline are
running different code, and the difference shows up as a model regression
rather than as a diff. Nothing warns you, because both imports keep working.

`sys.modules[__name__] = _impl` is stronger than re-exporting the names. The
two import paths become THE SAME MODULE OBJECT, so:

  * `import web_locator` and `import thinking.web_locator` cannot diverge,
    because there is only one module to diverge from;
  * `web_locator.__file__` points at `thinking/web_locator.py`, so anything
    printing the path tells the truth about what ran;
  * `_WEB_CACHE` is shared. Under the old copies, a process that imported both
    built and held the corpus TWICE -- ha_core is ~200s and tens of MB per
    build.

Existing callers need no change: `from web_locator import candidate_functions,
_web` resolves through `sys.modules` and reaches the real definitions.
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import thinking.web_locator as _impl                          # noqa: E402

# Rebind the name BEFORE anyone imports from it. `from web_locator import X`
# looks X up on sys.modules["web_locator"], which is now the implementation.
sys.modules[__name__] = _impl
