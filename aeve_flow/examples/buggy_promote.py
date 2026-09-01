"""A deliberately buggy target file — the thing Aeve_Flow inspects.

Seeded to exercise every overlap verdict:

  * OK               : log_event(...) is present as the requirement asks.
  * VALUE_DIVERGENCE : a white pawn promotes on the FAR rank (row 0), but the
                       branch tests `row == 7`. Structurally perfect, value
                       wrong — the exact class a shape-only graph is blind to
                       and a (match, expect) overlap catches.
  * UNCHECKABLE      : whether choose_piece(...) actually defaults to a Queen is
                       a data-flow fact this v1 flat graph cannot resolve from
                       the call text -> honestly deferred to the runtime test.
  * MISSING          : the requirement says notify via send_email(...) after a
                       promotion; there is no such call anywhere.
"""


def promote(pawn, row):
    log_event("promotion")
    if row == 7:                       # BUG: white promotes at row 0, not 7
        pawn.kind = choose_piece(pawn)
    return pawn
    # note: send_email(...) is never called anywhere -> MISSING


def choose_piece(pawn):
    return "Q"


def log_event(name):
    pass
