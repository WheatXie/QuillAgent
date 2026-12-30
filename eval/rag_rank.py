"""SciFact branch retrieval and fusion, before reranking or intent boosts."""

from collections import Counter
from importlib import import_module

from quill_agent.retrieval.bm25 import _build_postings, _rank, tokenize_bilingual
from quill_agent.retrieval.hybrid import _fuse_branches
from quill_agent.retrieval.protocol import SearchRequest
from rag_encode import CONFIG

np = import_module("numpy")
DEPTH = CONFIG["depth"]
type Hits = list[tuple[str, float]]


class Index:
    """Reuse a single production posting table and an aligned exact dense index."""

    def __init__(self, docs: dict[str, str], vectors):
        self.docs = sorted(docs.items())
        self.table = _build_postings(self.docs)
        if vectors.shape != (len(docs), 384):
            raise ValueError("Misaligned index")
        self.vectors = vectors

    def retrieve(self, query: str, vector) -> tuple[Hits, Hits]:
        """Stable sorting preserves ascending string ID when dot products tie."""
        terms = Counter(tokenize_bilingual(query))
        lexical = _rank(self.docs, terms, self.table, DEPTH, (1.5, 0.75))
        scores = self.vectors @ vector
        order = np.argsort(-scores, kind="stable")[:DEPTH]
        return lexical, [(self.docs[i][0], float(scores[i])) for i in order]


def rrf(lexical: Hits, dense: Hits, weight: float = 0.3) -> Hits:
    """Use production weighted RRF, retaining the registered top 40."""
    request = SearchRequest("eval", "", mode="rrf", w_vec=1 - weight, w_bm25=weight, rrf_k=60)
    fused, _ = _fuse_branches(request, lexical[:DEPTH], dense[:DEPTH], vector_ran=True)
    return [(item.chunk_id, item.score) for item in fused[:DEPTH]]


def _normalize(hits: Hits) -> dict[str, float]:
    if not hits:
        return {}
    low, high = hits[-1][1], hits[0][1]
    return {doc: (score - low) / (high - low) if high > low else 1.0 for doc, score in hits}


def convex(lexical: Hits, dense: Hits, weight: float) -> Hits:
    """Combine normalized branch scores on the same union, including zeroes."""
    left, right = _normalize(lexical[:DEPTH]), _normalize(dense[:DEPTH])
    hits = [
        (doc, weight * left.get(doc, 0) + (1 - weight) * right.get(doc, 0))
        for doc in left.keys() | right.keys()
    ]
    return sorted(hits, key=lambda item: (-item[1], item[0]))[:DEPTH]
