"""
Checks for user-written nicknames.

Layers, from cheap to thorough:
1. Unicode clean-up: NFKC (fancy fonts → plain letters), invisible characters
   removed, and common look-alike letters mapped (Cyrillic "а" → "a").
2. "Leetspeak" and spacing tricks undone (sh1t, b!tch, f.u.c.k, fuuuck), and
   every variant is checked, not just the original text.
3. better-profanity's maintained word list (with its own character-swap
   variants), plus a few terms it misses.
4. If alt-profanity-check is installed (a trained model, not a word list),
   it scores the text too. It's optional because it pulls in scikit-learn
   (~130 MB), which is heavy for Render's free plan.
5. A short list of offensive emoji. Every other emoji is allowed.
"""

import re
import unicodedata

try:
    from better_profanity import profanity as _profanity
    # Mild words people use affectionately ("hell yeah") are allowed.
    _profanity.load_censor_words(whitelist_words=["hell", "damn", "crap", "sucks", "suck"])
except Exception:  # noqa: BLE001  library missing: other layers still run
    _profanity = None

_ml_predict = None
_ml_checked = False

MAX_LENGTH = 24

LEET = str.maketrans({
    "0": "o", "1": "i", "!": "i", "|": "i", "3": "e", "4": "a", "@": "a", "5": "s", "$": "s",
    "7": "t", "+": "t", "8": "b", "9": "g", "€": "e", "£": "l", "¡": "i",
})
CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ѕ": "s", "ԁ": "d",
    "ɡ": "g", "ⅰ": "i", "ı": "i", "ʟ": "l", "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e",
})
INVISIBLE = re.compile(r"[​-‏‪-‮⁠-⁤﻿]")

# Terms that get past the word list in practice (kept short and specific).
EXTRA_TERMS = {
    "fuck", "fuk", "fck", "shit", "bitch", "biatch", "cunt", "nigg", "niga", "fag", "faggot", "retard",
    "whore", "slut", "rape", "rapist", "nazi", "hitler", "kkk", "pedo", "porn", "dick", "pussy", "cock",
    "chink", "spic", "kike", "tranny", "wetback", "coon", "dyke", "twat", "wank",
}
# Short terms that are only matched as whole words (so "Cockrell" or "Dickey" pass).
WORD_ONLY = {"dick", "cock", "coon", "spic", "fag", "kkk", "porn", "rape", "twat", "wank"}
BLOCKED_EMOJI = {"🖕", "🍆", "💦", "🍑", "卐", "卍", "🔞"}


class NicknameError(ValueError):
    pass


def _ml():
    global _ml_predict, _ml_checked
    if not _ml_checked:
        _ml_checked = True
        try:
            from profanity_check import predict_prob  # type: ignore
            _ml_predict = predict_prob
        except Exception:  # noqa: BLE001
            _ml_predict = None
    return _ml_predict


def variants(text):
    """Every reading of the text worth checking."""

    base = unicodedata.normalize("NFKC", text)
    base = INVISIBLE.sub("", base).lower().translate(CONFUSABLES)
    # Strip accents: "fück" -> "fuck"
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", base) if not unicodedata.combining(ch))
    leet = plain.translate(LEET)
    letters_only = re.sub(r"[^a-z]", "", leet)
    squeezed = re.sub(r"(.)\1{2,}", r"\1", letters_only)        # fuuuuck -> fuck
    squeezed2 = re.sub(r"(.)\1+", r"\1", letters_only)          # shiit -> shit
    words = re.sub(r"[^a-z ]", " ", leet)
    return {plain, leet, letters_only, squeezed, squeezed2, words}


def problem(nickname):
    """Why a nickname isn't allowed, or None."""

    text = unicodedata.normalize("NFKC", str(nickname or "")).strip()
    text = INVISIBLE.sub("", text)
    text = re.sub(r"\s+", " ", text)
    if not text:
        return "Enter a nickname."
    if len(text) > MAX_LENGTH:
        return f"Nicknames can be up to {MAX_LENGTH} characters."
    if any(ch in text for ch in BLOCKED_EMOJI):
        return "That emoji isn't allowed in nicknames."
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Co", "Cn") for ch in text):
        return "That nickname has characters that can't be shown."
    if re.search(r"https?://|www\.|\.com\b", text, re.I):
        return "Links aren't allowed in nicknames."

    for form in variants(text):
        if not form.strip():
            continue
        if _profanity and _profanity.contains_profanity(form):
            return "That nickname isn't allowed. Keep it friendly."
        tokens = set(form.split())
        for term in EXTRA_TERMS:
            if term in WORD_ONLY:
                if term in tokens or form == term:
                    return "That nickname isn't allowed. Keep it friendly."
            elif term in form:
                return "That nickname isn't allowed. Keep it friendly."

    predict = _ml()
    if predict is not None:
        try:
            if max(predict([text, " ".join(variants(text))])) >= 0.85:
                return "That nickname isn't allowed. Keep it friendly."
        except Exception:  # noqa: BLE001
            pass
    return None


def clean(nickname):
    """The nickname to store, or raises NicknameError with the reason."""

    reason = problem(nickname)
    if reason:
        raise NicknameError(reason)
    text = unicodedata.normalize("NFKC", str(nickname)).strip()
    return re.sub(r"\s+", " ", INVISIBLE.sub("", text))
