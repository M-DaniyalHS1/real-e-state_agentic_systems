"""Turning text into numbers so we can find FAQ answers by meaning.

What it does: an "embedding" is a list of numbers that stands for a piece
of text. Texts about the same thing get similar lists. So "what fee do you
charge?" and the FAQ entry K-03 "On a sale, the agency commission is 1%..."
end up close together, even though they use different words ("fee" and
"commission" are treated as one idea).

How the offline version works, simply: it chops the text into words, drops
filler words ("the", "please", "assalam"), treats similar words as one idea
("rent", "kiraya", "lease" all count as renting), and turns all of that into
a list of 512 numbers. No internet or paid service is needed.

Text embeddings for FAQ and policy retrieval.

The provider is pluggable like the model client. Only the offline
LocalHashEmbedder exists so far: it is deterministic, needs no API key and
no download, so tests and CI run anywhere. A hosted embedding model
implements `Embedder.embed` and is selected with GAT_EMBEDDING_PROVIDER.

LocalHashEmbedder is a feature-hashing bag of words: each normalised word,
word pair and synonym group is hashed (blake2b, stable across runs) into one
of `dim` signed buckets, and the vector is L2-normalised. Cosine similarity
is then word overlap weighted by rarity, which is enough for a few dozen FAQ
entries and is fully explainable.
"""
# hashlib turns a word into a fixed number (always the same for the same word).
import hashlib
# math gives square roots and logarithms.
import math
# re finds patterns in text (here: words).
import re
# Protocol = "a shape to follow".
from typing import Protocol

# The settings (which embedder, how many numbers).
from app.config import Settings

# Filler words that carry no meaning for search, so they are ignored.
# EDIT HERE to ignore more words.
_STOPWORDS = frozenset("""
a an the and or but if of to in on at for from by with about as is are was were be been being do does did
i me my we our you your he she it its they them their this that these those there here what which who whom
can could would should will shall may might must have has had having am any some please kindly hi hello
salam assalam alaikum o dear sir madam thanks thank so just also very really much more how when where why
aap ap ka ki ke ko se hai hain hy aur or kya kia kaise kahan kab mein me mai main ye yeh wo woh koi kuch bhi
mujhe mera meri hum tum ji jee na nahi
""".split())
# (The last two lines, added December 2026, are the same kind of filler words in Roman Urdu:
# "aap ka office kahan hai" was missing the office-hours answer because of them.)

# Words customers use for the same idea. Each group adds one shared feature.
# EDIT HERE to teach the search a new synonym: add "word": "g_group".
# (Words are written in their shortened form, e.g. "negotiabl", because of _stem below.)
_SYNONYMS = {
    "rent": "g_rent", "rental": "g_rent", "kiraya": "g_rent", "tenant": "g_rent", "tenancy": "g_rent",
    "lease": "g_rent", "landlord": "g_rent",
    "buy": "g_buy", "purchase": "g_buy", "buying": "g_buy", "transfer": "g_buy",
    "commission": "g_fee", "fee": "g_fee", "charge": "g_fee", "brokerage": "g_fee",
    "visit": "g_view", "viewing": "g_view", "view": "g_view", "see": "g_view", "show": "g_view",
    "timing": "g_hours", "open": "g_hours", "hour": "g_hours", "close": "g_hours", "sunday": "g_hours",
    "deposit": "g_deposit", "security": "g_deposit", "advance": "g_deposit",
    "token": "g_token", "bayana": "g_token",
    "pay": "g_pay", "payment": "g_pay", "cash": "g_pay", "bank": "g_pay", "account": "g_pay",
    "loan": "g_loan", "financing": "g_loan", "finance": "g_loan", "mortgage": "g_loan",
    "discount": "g_price", "negotiate": "g_price", "negotiabl": "g_price", "negotiation": "g_price", "offer": "g_price",
    "cheaper": "g_price", "lower": "g_price",
    "document": "g_docs", "cnic": "g_docs", "paper": "g_docs", "nicop": "g_docs",
    "overseas": "g_overseas", "abroad": "g_overseas", "attorney": "g_overseas", "dubai": "g_overseas",
    "uk": "g_overseas", "usa": "g_overseas",
    "pet": "g_pets", "dog": "g_pets", "cat": "g_pets",
    "complaint": "g_complaint", "unhappy": "g_complaint", "manager": "g_complaint",
    "stop": "g_unsub", "unsubscribe": "g_unsub",
    "ai": "g_ai", "bot": "g_ai", "assistant": "g_ai", "human": "g_ai", "person": "g_ai",
    "area": "g_areas", "cover": "g_areas", "city": "g_areas",
    # Added December 2026 after testing real customer messages (Roman Urdu words too):
    # office hours ("kab khulta hai", "timing kya hai")... ("office" is left out: it is also a property type)
    "time": "g_hours", "waqt": "g_hours", "khula": "g_hours", "khulta": "g_hours",  # "time" also catches "timing"
    # ...loans ("qarza" = loan)...
    "qarza": "g_loan", "qarz": "g_loan",
    # ...overseas buyers...
    "remote": "g_overseas", "remotely": "g_overseas", "nicop": "g_overseas", "bahar": "g_overseas",
    # ...legal checks ("court case", "NOC", "registry")...
    "legal": "g_legal", "legally": "g_legal", "noc": "g_legal", "court": "g_legal", "case": "g_legal",
    "registry": "g_legal", "title": "g_legal", "lawyer": "g_legal", "clear": "g_legal",
    # ...taxes and transfer fees...
    "tax": "g_tax", "taxes": "g_tax", "fbr": "g_tax", "stamp": "g_tax", "duty": "g_tax", "filer": "g_tax",
    # ...guarantees and profit ("price double ho jayegi?")...
    "guarantee": "g_invest", "profit": "g_invest", "double": "g_invest", "return": "g_invest",
    "appreciation": "g_invest", "munafa": "g_invest", "rise": "g_invest",
    # ...and selling your own property ("bechna" = to sell).
    "sell": "g_sell", "seller": "g_sell", "selling": "g_sell", "bechna": "g_sell", "bechni": "g_sell",
    "list": "g_sell", "listing": "g_sell",
}

# A pattern for one word (letters and digits, hyphens allowed, e.g. "gulshan-e-iqbal").
_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


# Shorten a word to its root.
def _stem(word: str) -> str:
    """Cut common endings so "viewings", "viewing" and "view" count as one word."""
    # Try each ending, longest first.
    for suffix in ("ings", "ing", "ies", "es", "ed", "s"):
        # Only if the word is long enough and ends with it.
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            # "properties" -> "property".
            if suffix == "ies":
                return word[:-3] + "y"
            # Otherwise just cut the ending off.
            return word[: -len(suffix)]
    # No ending matched: keep the word as it is.
    return word


# Split a text into its meaningful words.
def tokens(text: str) -> list[str]:
    """Split text into the meaningful words, lower-cased and shortened by _stem()."""
    out = []
    # Find every word (small letters, "'s" removed).
    for w in _WORD.findall(text.lower().replace("'s", "")):
        # Skip filler words and plain numbers.
        if w in _STOPWORDS or w.isdigit():
            continue
        # Keep the shortened word.
        out.append(_stem(w))
    return out


# The shape every embedder must have.
class Embedder(Protocol):
    """The shape every embedder must have: a name, a size, and embed(text)."""

    # Its name (stored with each FAQ entry).
    name: str
    # How many numbers it makes per text.
    dim: int

    # Turn text into a list of numbers.
    def embed(self, text: str) -> list[float]: ...


# The free offline embedder.
class LocalHashEmbedder:
    """The free, offline embedder: same text in, same numbers out, every time."""

    # dim = how many numbers per text (512 by default).
    def __init__(self, dim: int = 512):
        self.dim = dim
        # The name includes the version and the size, e.g. "local-hash-v2-512". v2 (December 2026)
        # knows more synonyms; a new name makes every FAQ answer get prepared again.
        self.name = f"local-hash-v2-{dim}"

    # Decide where in the list a word goes, and whether it adds or subtracts.
    def _bucket(self, feature: str) -> tuple[int, float]:
        """Pick a fixed position (0..dim-1) and a +1/-1 sign for a word, using a hash."""
        # A fixed "fingerprint" of the word.
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        # Turn it into a big whole number.
        n = int.from_bytes(digest, "big")
        # Position = number modulo dim; sign = from the top bit (+1 or -1).
        return n % self.dim, (1.0 if (n >> 63) & 1 else -1.0)

    # Turn a text into numbers.
    def embed(self, text: str) -> list[float]:
        """Turn a text into its list of numbers."""
        # Start with all zeros.
        vec = [0.0] * self.dim
        # The meaningful words.
        toks = tokens(text)
        # (feature, weight) pairs to add.
        features: list[tuple[str, float]] = []
        # Count how often each word appears.
        counts: dict[str, int] = {}
        for t in toks:
            counts[t] = counts.get(t, 0) + 1
        # For every word...
        for t in toks:
            # Sublinear term frequency: a word repeated in a long answer
            # should not dominate the vector.
            features.append((f"w:{t}", 1.0 / counts[t] * (1.0 + math.log(counts[t]))))
            # ...and if the word belongs to a synonym group, add the group too.
            if group := _SYNONYMS.get(t) or _SYNONYMS.get(t + "e"):
                features.append((group, 1.0))
        # Word pairs too ("security deposit"), at half weight.
        for a, b in zip(toks, toks[1:]):
            features.append((f"b:{a}_{b}", 0.5))
        # Put every feature into its position in the list.
        for feature, weight in features:
            i, sign = self._bucket(feature)
            vec[i] += sign * weight
        # Scale the list to length 1, so long and short texts can be compared fairly.
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm else vec


# The key words and ideas of a text.
def concepts(text: str) -> set[str]:
    """The words and synonym groups of a text. Retrieval keeps a hit only if
    it shares at least one of these with the query, which removes the rare
    false match caused by two different words hashing to the same bucket."""
    out = set()
    for t in tokens(text):
        # The word itself.
        out.add(t)
        # Its synonym group, if any.
        if group := _SYNONYMS.get(t) or _SYNONYMS.get(t + "e"):
            out.add(group)
    return out


# How similar are two lists of numbers?
def cosine(a: list[float], b: list[float]) -> float:
    """How alike two lists of numbers are: 1.0 means the same direction, 0 means unrelated."""
    # Multiply matching numbers and add up.
    dot = sum(x * y for x, y in zip(a, b))
    # The "length" of each list.
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    # Similarity = dot / (length a x length b); 0 if either list is all zeros.
    return dot / (na * nb) if na and nb else 0.0


# Choose the embedder from the settings.
def build_embedder(settings: Settings) -> Embedder:
    """Pick the embedder named in settings (only "local" exists for now)."""
    # "local" = the offline one.
    if settings.embedding_provider == "local":
        return LocalHashEmbedder(settings.embedding_dim)
    # Any other name is unknown.
    raise ValueError(
        f"Unknown embedding provider {settings.embedding_provider!r}. Only 'local' is available so far."
    )
