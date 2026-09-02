"""ConceptNet only. No model in the loop at all.

The LLM vocabulary step is REMOVED here, not weighted down -- `llm_w` is absent,
so `rig` never reads `llm_expansions.json` and no model touches the run. The
bridge is morphology -> WordNet -> ConceptNet, which is the chain the design
always specified.
"""
NB = dict(drop_w=(0.25, 0.3, 0.1), odd_reduce="rate", odd_k=3.0)
BEST = dict(seam_under=True, seam_stem=True, name_w=2.0, prose_w=4.0,
            cn_w=0.9, ctx_w=2.0, ctx_hops=1, gate_defs=True, **NB)
