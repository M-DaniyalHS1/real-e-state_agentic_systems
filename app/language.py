"""Which language is the customer writing in: English or Roman Urdu?

What it does: looks at a customer's message and decides whether it is
English ("I want a 3 bedroom flat in DHA") or Roman Urdu, which is Urdu
typed with English letters ("DHA mein 3 bedroom ka ghar chahiye"). The
Responder agent then writes its reply in the same language, so a customer
who writes in Roman Urdu gets an answer in Roman Urdu.

How: plain code, no AI. Roman Urdu uses many small everyday words that
English never uses ("mein", "hai", "chahiye", "kya"...). If a message has
enough of those words, it is Roman Urdu; otherwise it is English. This is
fast, free and always gives the same answer for the same message.

Example:
    detect("DHA mein 3 bedroom, budget 2 crore")  -> "roman_urdu"
    detect("Is P-008 still available?")           -> "english"
"""
# re finds words inside a message.
import re

# The two languages the assistant speaks, by their code names.
ENGLISH = "english"
ROMAN_URDU = "roman_urdu"
# Both codes together, to check a value someone sends us.
LANGUAGES = {ENGLISH, ROMAN_URDU}

# Common Roman Urdu words that are not English words. Several spellings are
# listed because people type Urdu in English letters in different ways
# ("mein", "main", "me"). EDIT HERE to teach the detector more words.
_URDU_WORDS = {
    # little joining words: "in", "is", "are", "of", "to", "from", "and", "am"
    "mein", "mai", "hai", "hain", "hy", "hen", "ka", "ki", "ke", "ko", "se", "sy", "aur",
    "bhi", "bhy", "tha", "thi", "thay", "hoga", "hogi", "kar", "karna", "karen", "karein", "hoon", "hun",
    "raha", "rahi", "rahe", "lena", "leni", "dena",
    # question words: "what", "how much", "where", "when", "which", "why"
    "kya", "kia", "kitna", "kitni", "kitne", "kahan", "kab", "kaun", "kon", "konsa", "kaunsa", "kyun", "kaise",
    # people: "you", "I/me", "we", "your", "my"
    "aap", "ap", "mujhe", "mujhy", "mera", "meri", "mere", "hum", "hamein", "humein", "apna", "apni", "aapka",
    # wants and needs: "want/need", "is wanted", "tell", "give", "show"
    "chahiye", "chahye", "chahta", "chahti", "chahte", "batayen", "bataen", "batain", "bataein", "dein",
    "dain", "dikhayen", "dikhaen",
    # real-estate words: "house", "rent", "price", "available", "room"
    "ghar", "makan", "kiraya", "kiraye", "qeemat", "keemat", "dastyab", "kamra", "kamre",
    # yes / no / please / thanks / greetings
    "nahi", "nahin", "nai", "haan", "han", "ji", "jee", "shukriya", "meherbani", "salam", "assalam",
    # "is there any", "some", "this", "that", "here", "there", "now", "near"
    "koi", "kuch", "yeh", "woh", "wo", "yahan", "wahan", "abhi", "paas", "wala", "wali", "waala",
    # Added December 2026 after testing real customer messages: common spellings of
    # "wanted" (chaiye...), "up to" (tak), "on" (pe), "show / tell" (dikhao, batao),
    # "cheap" (sasta), "tomorrow / o'clock / evening / morning" (kal, baje, shaam, subah),
    # "you / all" (tum, sab), "good" (acha), "for" (liye).
    "chaiye", "chahie", "chaahiye", "chahiay", "tak", "pe", "dikhao", "dikha", "batao", "bata",
    "sasta", "sasti", "saste", "kal", "baje", "shaam", "subah", "tum", "sab", "acha", "achha",
    "liye", "liya", "karo", "kardo", "kardein", "kardain", "hazar", "hazaar", "bhai", "yaar",
}
# Words that are Roman Urdu but ALSO look like English words or short forms
# ("main" = "I" in Urdu, but also "main road" in English; "or" = "and" in Urdu).
# They count only half, so one of them alone never turns English into Urdu.
_HALF_WORDS = {"main", "or", "ho", "han", "ab", "pas", "ap", "ye", "me"}
# Pulls out the words of a message ("DHA mein 3 bedroom" -> "dha", "mein", "bedroom").
_WORD = re.compile(r"[a-z]+")


def detect(text: str | None) -> str:
    """Return "roman_urdu" if the message reads like Roman Urdu, else "english"."""
    # No message at all: English is the safe default.
    if not text:
        return ENGLISH
    # All the words of the message, in small letters.
    words = _WORD.findall(text.lower())
    # No words (only numbers or emojis): English by default.
    if not words:
        return ENGLISH
    # Add up the Urdu words: 1 point for a clear Urdu word, half a point for a "maybe" word.
    urdu = sum(1 if w in _URDU_WORDS else 0.5 if w in _HALF_WORDS else 0 for w in words)
    # Roman Urdu needs at least 1 point, and at least 1 point for every 6 words,
    # so a long English message with one stray Urdu-looking word stays English.
    return ROMAN_URDU if urdu >= 1 and urdu * 6 >= len(words) else ENGLISH


def instruction(language: str) -> str:
    """The extra line for the AI model that says which language to write in."""
    # Roman Urdu: explain what it means, and keep the facts in their original form.
    if language == ROMAN_URDU:
        return ("Write the whole reply in Roman Urdu (Urdu written in English letters, for example "
                "'Aap ka shukriya, P-008 available hai'), because the customer wrote in Roman Urdu. "
                "Keep listing IDs, PKR amounts, sizes and the words 'available', 'sold' and 'rented' "
                "exactly as in the facts.")
    # English: say so plainly.
    return "Write the reply in English, because the customer wrote in English."
