from functools import lru_cache
from pathlib import Path
from rag.stored_documents import lexical_score


@lru_cache(maxsize=1)
def chapters():
    corpus = Path(__file__).with_name("data") / "bhagavad_gita.txt"
    return [s for s in corpus.read_text(encoding="utf-8").split("\n\n") if s.startswith("Chapter ")]


def get_divine_context(query, k=3):
    ranked = sorted(chapters(), key=lambda text: lexical_score(query, text), reverse=True)
    return "\n\n".join(text for text in ranked[:k] if lexical_score(query, text) > 0)
