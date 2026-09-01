import re

path = 'd:/Aeve/thinking/web_locator.py'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

# Replace _expand_terms
old_expand = '''def _expand_terms(words, web, extra=None, cap: int = 32):
    """Widen the symptom's words using the PROJECT'S OWN swapper.

    	hinking/synonyms.expand is already here and already does the right
    thing: thesaurus + WordNet fragments, filtered by epo_vocab so only
    fragments that occur as identifiers in THIS repo survive. That sense filter
    is what makes it safe -- an unfiltered WordNet expansion was measured on
    this corpus and the noise matched the targets.

    hints and rea from the tool call are folded in here too. They are the
    user pointing at something, and a locator that ignores them is throwing
    away the only free evidence it gets.
    """
    seed = list(dict.fromkeys(list(words) + [str(x).lower()
                                             for x in (extra or []) if x]))
    try:
        from thinking import synonyms
        vocab = set(web.vocab)
        more = synonyms.expand(seed, repo_vocab=vocab, max_terms=cap)
    except Exception as ex:                                   # noqa: BLE001
        # NOT debug. A swallowed ImportError here means the expansion silently
        # stops running and every later result is measured on a pipeline that
        # is not the one anyone thinks is running -- which is exactly what a
        # missing sys.path entry produced once already.
        logger.warning("web_locator: synonym expansion UNAVAILABLE (%s) -- "
                       "running on the symptom's own words only", ex)
        return words, None
    return words, more'''

new_expand = '''def _expand_terms(words, web, extra=None, cap: int = 32):
    """Filter LLM-generated search terms against the project's own vocabulary."""
    seed = list(dict.fromkeys(list(words) + [str(x).lower() for x in (extra or []) if x]))
    try:
        vocab = set(web.vocab)
        more = set()
        for x in seed:
            if x in vocab and len(x) >= 3:
                more.add(x)
        return words, list(more)[:cap]
    except Exception as ex:
        logger.warning("web_locator: vocabulary filtering UNAVAILABLE (%s)", ex)
        return words, None'''

if old_expand in content:
    content = content.replace(old_expand, new_expand)
    print("Replaced _expand_terms")
else:
    print("Could not find _expand_terms")

# Replace locate
old_locate = '''async def locate(root: str, symptom: str, shortlist_model: str,
                 keep: int = 5, hop: float = 0.5, max_lines: int = 160,
                 extra_terms=None, expand: bool = True,
                 with_source: bool = True) -> Dict:
    """Symptom in; the few functions that can contain the bug, with their source.

    ONE model call, on the FAST tier. The strong model that writes the fix is
    the orchestrator, and it already has this result in its context -- calling
    a second strong model here would pay for the same reasoning twice.
    """
    funcs, named, nfiles, timing = await asyncio.to_thread(
        candidate_functions, root, symptom, hop, _MAX_FUNCS,
        extra_terms, expand)'''

new_locate = '''async def locate(root: str, symptom: str, shortlist_model: str,
                 keep: int = 5, hop: float = 0.5, max_lines: int = 160,
                 extra_terms=None, expand: bool = True,
                 with_source: bool = True) -> Dict:
    """Symptom in; the few functions that can contain the bug, with their source."""
    
    t0_llm = time.perf_counter()
    llm_extra_terms = []
    if expand:
        llm_extra_terms = await _llm_expand_query(symptom, shortlist_model)
    
    combined_extra = list(extra_terms or []) + llm_extra_terms

    funcs, named, nfiles, timing = await asyncio.to_thread(
        candidate_functions, root, symptom, hop, _MAX_FUNCS,
        combined_extra, expand)
        
    timing["llm_expand_call"] = time.perf_counter() - t0_llm'''

if old_locate in content:
    content = content.replace(old_locate, new_locate)
    print("Replaced locate")
else:
    print("Could not find locate")

with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
