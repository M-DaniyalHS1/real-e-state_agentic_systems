"""Searching the agency's FAQ and policy answers by meaning.

    embeddings.py  turns text into lists of numbers that capture its meaning
    knowledge.py   stores the FAQ answers and finds the best match for a question
"""
from app.retrieval.embeddings import Embedder, LocalHashEmbedder, build_embedder
from app.retrieval.knowledge import Hit, KnowledgeBase, index_knowledge

__all__ = ["Embedder", "LocalHashEmbedder", "build_embedder", "Hit", "KnowledgeBase", "index_knowledge"]
