from typing import List, Tuple, Dict, Optional
from memory.doc import build_doc as _build_doc
from memory.logger import get_logger

logger = get_logger(__name__)

# ms-marco cross-encoders emit unbounded logits, roughly -11..+11, where >0 means
# "this document answers the query". These defaults are deliberately cautious:
# below FLOOR a candidate is dropped outright, and the pipeline only trusts the
# reranker outright when the top score clears CONFIDENT and there is a visible
# MARGIN between what was kept and what was dropped. Otherwise the LLM selector
# is asked to break the tie.
DEFAULT_FLOOR = 0.0
DEFAULT_CONFIDENT = 2.0
DEFAULT_MARGIN = 1.0
RAW_EXCERPT_CHARS = 800


class Reranker:
    def __init__(self, model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2",
                 lazy: bool = True):
        """
        Cross-encoder reranker.

        lazy=True defers the ~90MB model load until the first rerank, so
        importing a module that constructs a MemoryPipeline no longer costs a
        model download at import time.
        """
        self.model_name = model_name
        self._model: Optional[CrossEncoder] = None
        if not lazy:
            _ = self.model

    @property
    def model(self):
        if self._model is None:
            from sentence_transformers import CrossEncoder
            logger.info(f"Loading CrossEncoder model: {self.model_name}...")
            self._model = CrossEncoder(self.model_name, max_length=512)
        return self._model

    @staticmethod
    def build_doc(data: dict) -> str:
        """
        The text the cross-encoder scores.

        Delegates to memory.doc so that the embedder, FTS5 and this stage all
        agree on what a memory's text is. They did not, and RRF was fusing two
        rankings computed over different corpora.
        """
        return _build_doc(data, excerpt_chars=RAW_EXCERPT_CHARS)

    def rerank(self, query: str, candidates: List[Tuple[int, float]],
               entries: Dict[int, dict]) -> List[Tuple[int, float]]:
        """
        candidates : [(entry_id, fusion_score)] from stage 1
        entries    : {entry_id: {"summary","tags","raw_content"}}
        -> [(entry_id, cross_encoder_score)] sorted best first.

        Returns [] on failure, so the caller can tell "nothing scored well"
        (an empty list after filtering) apart from "the model broke" — the old
        behaviour of echoing the input back made those indistinguishable.
        """
        if not candidates:
            return []
        pairs = [(query, self.build_doc(entries.get(cid, {}))) for cid, _ in candidates]
        try:
            scores = self.model.predict(pairs)
        except Exception as e:
            logger.error(f"Reranker failed during semantic scoring: {e}")
            return []
        reranked = [(cid, float(scores[i])) for i, (cid, _) in enumerate(candidates)]
        reranked.sort(key=lambda x: x[1], reverse=True)
        self._check_score_range([s for _, s in reranked])
        if reranked:
            logger.debug(f"Reranker top score {reranked[0][1]:.2f} (id {reranked[0][0]}), "
                         f"bottom {reranked[-1][1]:.2f}")
        return reranked

    _range_warned = False

    def _check_score_range(self, scores):
        """
        Warn once if the model's output range does not match the thresholds.

        DEFAULT_FLOOR/CONFIDENT assume unbounded ms-marco logits. Swap in a
        cross-encoder that emits sigmoid scores in 0..1 and every candidate
        clears the floor while none ever reaches `confident`, so every single
        query silently escalates to the LLM selector - visible only on the bill.
        """
        if self._range_warned or not scores or len(scores) < 3:
            return
        lo, hi = min(scores), max(scores)
        if 0.0 <= lo and hi <= 1.0:
            self._range_warned = True
            logger.warning(
                f"Reranker '{self.model_name}' produced scores in [{lo:.3f}, {hi:.3f}] "
                f"- that looks like sigmoid output, but rerank_floor/"
                f"rerank_confident default to logit scale ({DEFAULT_FLOOR}/"
                f"{DEFAULT_CONFIDENT}). Every query will fall through to the LLM "
                f"selector. Set rerank_floor≈0.3 and rerank_confident≈0.7 in "
                f"settings.json, or use a logit-scale model.")

    @staticmethod
    def decide(reranked: List[Tuple[int, float]], top_k: int,
               floor: float = DEFAULT_FLOOR,
               confident: float = DEFAULT_CONFIDENT,
               margin: float = DEFAULT_MARGIN):
        """
        Turn scores into a decision.

        -> (kept_ids, confident_bool, reason)

        confident=True means the caller can use kept_ids as-is. False means the
        result is ambiguous and is worth escalating to the LLM selector.
        """
        if not reranked:
            return [], False, "reranker produced no scores"

        above = [(cid, s) for cid, s in reranked if s >= floor]
        if not above:
            # NOT confident. This branch used to return confident=True, which
            # told the caller "I am sure nothing here is relevant" and skipped
            # the LLM selector — precisely when it was most needed.
            #
            # Measured on a 107-memory corpus (bench_memory_eval.py): stage 1
            # reached 100% recall@20, and this stage cut the final result to
            # 43%. Broken out by query flavour it is starker — lexically
            # obvious queries scored 100%, while vague and paraphrased ones
            # scored 20%, because ms-marco logits go NEGATIVE for a relevant
            # document phrased differently from the text it matches, and the
            # 0.0 floor then discarded it.
            #
            # An empty result is now an escalation, not a verdict: stage 3
            # reads the top candidates by rank and decides for itself.
            return [], False, f"no candidate reached the relevance floor ({floor})"

        kept = above[:top_k]
        top = kept[0][1]

        # is there daylight between what we kept and the best thing we dropped?
        if len(reranked) > len(kept):
            gap = kept[-1][1] - reranked[len(kept)][1]
        else:
            gap = float("inf")

        if top < confident:
            return [c for c, _ in kept], False, f"top score {top:.2f} below {confident}"
        if gap < margin:
            return [c for c, _ in kept], False, f"cut-off gap {gap:.2f} below {margin}"
        return [c for c, _ in kept], True, f"top {top:.2f}, gap {gap:.2f}"
