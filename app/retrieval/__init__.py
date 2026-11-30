"""Searching the agency's FAQ and policy answers by meaning.

    embeddings.py  turns text into lists of numbers that capture its meaning
    knowledge.py   stores the FAQ answers and finds the best match for a question
"""
# Bring the main pieces up to this folder's level, so other files can write
# "from app.retrieval import X" instead of naming the exact file.
from app.retrieval.embeddings import Embedder, LocalHashEmbedder, build_embedder
from app.retrieval.knowledge import Hit, KnowledgeBase, index_knowledge

# __all__ = the names this folder offers to the rest of the project.
# If you add a new piece above, add its name here too.
__all__ = ["Embedder", "LocalHashEmbedder", "build_embedder", "Hit", "KnowledgeBase", "index_knowledge"]
