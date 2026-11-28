"""FAQ and policy retrieval over the agency knowledge base.

On Postgres with pgvector the nearest chunks are found in the database
(`embedding_vec <=> query`, HNSW index). Anywhere else, including the SQLite
tests, the same cosine similarity is computed in Python over the JSON
embeddings. Both paths return the same chunks for the same query.
"""
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import has_pgvector
from app.models import KnowledgeChunk
from app.retrieval.embeddings import Embedder, concepts, cosine


@dataclass(frozen=True)
class Hit:
    id: str
    kind: str
    title: str
    text: str
    score: float


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


def index_knowledge(session: Session, embedder: Embedder) -> int:
    """Embed every chunk not yet embedded by this embedder. Returns how many."""
    rows = [c for c in session.execute(select(KnowledgeChunk)).scalars() if c.embedder != embedder.name]
    use_vec = has_pgvector(session)
    for chunk in rows:
        chunk.embedding = embedder.embed(f"{chunk.title}. {chunk.text}")
        chunk.embedder = embedder.name
    session.flush()
    if use_vec:
        for chunk in rows:
            session.execute(text("UPDATE knowledge_chunks SET embedding_vec = CAST(:v AS vector) WHERE id = :id"),
                            {"v": _vec_literal(chunk.embedding or []), "id": chunk.id})
    return len(rows)


class KnowledgeBase:
    def __init__(self, session: Session, embedder: Embedder):
        self.session = session
        self.embedder = embedder

    @property
    def backend(self) -> str:
        return "pgvector" if has_pgvector(self.session) else "python"

    def search(self, query: str, k: int = 3, min_score: float = 0.0) -> list[Hit]:
        qv = self.embedder.embed(query)
        if not any(qv):
            return []
        if self.backend == "pgvector":
            rows = self.session.execute(text(
                "SELECT id, kind, title, text, 1 - (embedding_vec <=> CAST(:q AS vector)) AS score "
                "FROM knowledge_chunks WHERE embedder = :e AND embedding_vec IS NOT NULL "
                "ORDER BY embedding_vec <=> CAST(:q AS vector), id LIMIT :k"),
                {"q": _vec_literal(qv), "e": self.embedder.name, "k": k}).all()
            hits = [Hit(r.id, r.kind, r.title, r.text, float(r.score)) for r in rows]
        else:
            chunks = self.session.execute(
                select(KnowledgeChunk).where(KnowledgeChunk.embedder == self.embedder.name)).scalars()
            scored = [Hit(c.id, c.kind, c.title, c.text, cosine(qv, c.embedding or [])) for c in chunks]
            hits = sorted(scored, key=lambda h: (-h.score, h.id))[:k]
        # Indexed text is "title. text"; the word-overlap guard uses the same.
        q_concepts = concepts(query)
        return [h for h in hits
                if h.score >= min_score and q_concepts & concepts(f"{h.title}. {h.text}")]
