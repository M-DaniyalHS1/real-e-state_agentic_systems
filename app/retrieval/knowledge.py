"""The agency's FAQ and policy library, and the search that finds the right answer.

What it does: stores each FAQ answer and policy paragraph (for example
K-01: "Our offices are open Monday to Saturday, 10 am to 7 pm...") together with its
embedding (see embeddings.py). When a customer asks "are you open on
Sunday?", search() returns the few entries whose meaning is closest.

FAQ and policy retrieval over the agency knowledge base.

On Postgres with pgvector the nearest chunks are found in the database
(`embedding_vec <=> query`, HNSW index). Anywhere else, including the SQLite
tests, the same cosine similarity is computed in Python over the JSON
embeddings. Both paths return the same chunks for the same query.
"""
# dataclass = a simple box of named values.
from dataclasses import dataclass

# select builds database questions; text lets us write raw SQL.
from sqlalchemy import select, text
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# Tells us whether the database supports pgvector (fast meaning-search).
from app.db import has_pgvector
# KnowledgeChunk = one FAQ answer or policy paragraph in the database.
from app.models import KnowledgeChunk
# Embedder turns text into numbers; concepts finds key words; cosine measures how similar two texts are.
from app.retrieval.embeddings import Embedder, concepts, cosine


# One search result. frozen=True: cannot be changed after it is made.
@dataclass(frozen=True)
class Hit:
    """One search result: which FAQ entry, its text, and how close a match it is."""

    # The entry's id, e.g. "K-01".
    id: str
    # "faq" or "policy".
    kind: str
    # The entry's title, e.g. "Office hours".
    title: str
    # The full answer text.
    text: str
    # How close the match is: 1.0 = perfect, 0 = nothing in common.
    score: float


# Helper: write numbers in the format Postgres expects.
def _vec_literal(vec: list[float]) -> str:
    """Write a list of numbers the way Postgres' pgvector expects: "[0.1,0.2,...]"."""
    # Each number with 6 decimals, joined by commas, inside square brackets.
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


# Prepare FAQ entries for search by turning their text into numbers.
def index_knowledge(session: Session, embedder: Embedder) -> int:
    """Embed every chunk not yet embedded by this embedder. Returns how many."""
    # Find entries that were not yet prepared by this embedder.
    rows = [c for c in session.execute(select(KnowledgeChunk)).scalars() if c.embedder != embedder.name]
    # Does this database support pgvector?
    use_vec = has_pgvector(session)
    # For each entry...
    for chunk in rows:
        # ...turn "title. text" into a list of numbers...
        chunk.embedding = embedder.embed(f"{chunk.title}. {chunk.text}")
        # ...and record which embedder made them.
        chunk.embedder = embedder.name
    # Send the changes to the database.
    session.flush()
    # On Postgres, also store the numbers in the special fast-search column.
    if use_vec:
        for chunk in rows:
            session.execute(text("UPDATE knowledge_chunks SET embedding_vec = CAST(:v AS vector) WHERE id = :id"),
                            {"v": _vec_literal(chunk.embedding or []), "id": chunk.id})
    # Return how many entries were prepared.
    return len(rows)


# The search tool itself.
class KnowledgeBase:
    """Search the FAQ and policy entries by meaning."""

    # Remember the database connection and the embedder.
    def __init__(self, session: Session, embedder: Embedder):
        self.session = session
        self.embedder = embedder

    # @property lets us read kb.backend like a value instead of calling it.
    @property
    def backend(self) -> str:
        """Where the search runs: inside Postgres ("pgvector") or in Python ("python")."""
        # pgvector if the database has it, otherwise plain Python.
        return "pgvector" if has_pgvector(self.session) else "python"

    # Find the best k entries for a question. min_score drops weak matches.
    def search(self, query: str, k: int = 3, min_score: float = 0.0) -> list[Hit]:
        """The best `k` entries for a question, dropping any that score below `min_score`."""
        # Turn the question into numbers.
        qv = self.embedder.embed(query)
        # All zeros means the question had no useful words: return nothing.
        if not any(qv):
            return []
        # Path A: let Postgres find the nearest entries (fast).
        if self.backend == "pgvector":
            # "<=>" is pgvector's "distance" operator; 1 - distance = similarity score.
            rows = self.session.execute(text(
                "SELECT id, kind, title, text, 1 - (embedding_vec <=> CAST(:q AS vector)) AS score "
                "FROM knowledge_chunks WHERE embedder = :e AND embedding_vec IS NOT NULL "
                "ORDER BY embedding_vec <=> CAST(:q AS vector), id LIMIT :k"),
                {"q": _vec_literal(qv), "e": self.embedder.name, "k": k}).all()
            # Turn each database row into a Hit.
            hits = [Hit(r.id, r.kind, r.title, r.text, float(r.score)) for r in rows]
        # Path B: no pgvector (e.g. tests), so compare in Python.
        else:
            # Load all entries prepared by this embedder.
            chunks = self.session.execute(
                select(KnowledgeChunk).where(KnowledgeChunk.embedder == self.embedder.name)).scalars()
            # Score each one against the question.
            scored = [Hit(c.id, c.kind, c.title, c.text, cosine(qv, c.embedding or [])) for c in chunks]
            # Best score first (ties broken by id), and keep only the top k.
            hits = sorted(scored, key=lambda h: (-h.score, h.id))[:k]
        # Indexed text is "title. text"; the word-overlap guard uses the same.
        # The key words of the question.
        q_concepts = concepts(query)
        # Keep only hits that score high enough AND share at least one key word
        # with the question (stops "close by numbers but unrelated" answers).
        return [h for h in hits
                if h.score >= min_score and q_concepts & concepts(f"{h.title}. {h.text}")]
