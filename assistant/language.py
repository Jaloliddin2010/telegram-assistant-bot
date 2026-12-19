from __future__ import annotations

import re
from typing import Optional

CYRILLIC_PATTERN = re.compile(r"[\u0400-\u04FF]")
LATIN_PATTERN = re.compile(r"[a-zA-Z]")

UZ_CYRILLIC_CHARS = set("ўқғҳЎҚҒҲ")

UZ_CYRILLIC_WORDS = {
    "салом", "рахмат", "раҳмат", "яхши", "яхшимисиз", "нима", "қалесан",
    "калесан", "йўқ", "бугун", "эртага", "керак", "ассалому", "алейкум",
    "валейкум", "қаерда", "хоп", "бопти", "зор", "ҳозир", "кейин",
    "мен", "сен", "siz", "сиз", "биз", "улар", "нега", "қачон",
    "қаердасан", "чиқдингми", "бўлди", "тушундим",
}

UZ_LATIN_WORDS = {
    "salom", "rahmat", "yaxshi", "yaxshimisiz", "nima", "qalesan", "qandaysan",
    "qayerda", "bugun", "ertaga", "kerak", "xop", "hop", "bopti", "zor",
    "hozir", "keyin", "men", "sen", "siz", "biz", "ular", "assalomu",
    "alaykum", "vaalaykum", "nega", "qachon", "boshmisan", "boshamisan",
    "tushundim", "boldi", "uchrashamizmi", "qilyapsan", "kelyapsan",
    "aniq", "narx", "narxi", "necha", "nech", "pul", "qancha", "qanca",
    "kered", "kerek", "bosa", "qvosz", "qalesz", "qalesiz",
    "slm", "nma", "xizmat", "xizmatlar", "xizmatlaringiz", "bor",
    "avval", "qanaqa", "loyiha", "loyihalar", "qilgansiz", "qilasiz",
    "qanday", "qilib",
}

EN_LATIN_WORDS = {
    "hi", "hello", "hey", "ok", "okay", "yes", "no", "please", "thanks", "thank",
    "are", "you", "your", "free", "tonight", "see", "at", "the", "this", "that",
    "what", "how", "when", "where", "who", "why", "can", "could", "would", "will",
    "have", "has", "need", "want", "price", "cost", "deadline", "meeting", "meet",
    "call", "service", "services", "project", "projects", "website", "portfolio",
}

UZ_SUFFIXES = (
    "misan", "misiz", "mizmi", "yapsan", "yapman", "yapti",
    "yapmiz", "asizmi", "ganman", "dingmi", "kanman", "ganmiz", "dingizmi"
)

APOSTROPHE_CHARS = "'ʻ’‘`"


def detect_language(text: str) -> Optional[str]:
    """
    Detect language of input text: 'uz', 'ru', 'en' or None.
    """
    if not text:
        return None

    cyrillic_count = len(CYRILLIC_PATTERN.findall(text))
    latin_count = len(LATIN_PATTERN.findall(text))

    if cyrillic_count == 0 and latin_count == 0:
        return None

    # Cyrillic dominates
    if cyrillic_count > latin_count:
        # Check specific Uzbek Cyrillic letters
        for ch in text:
            if ch in UZ_CYRILLIC_CHARS:
                return "uz"

        # Check Cyrillic Uzbek vocabulary
        words = re.findall(r"[\u0400-\u04FF]+", text.lower())
        for w in words:
            if w in UZ_CYRILLIC_WORDS:
                return "uz"
            for suf in ("мисан", "мисиз", "япсан", "япти", "ганман", "дингми"):
                if w.endswith(suf) and len(w) > len(suf):
                    return "uz"

        return "ru"

    # Latin dominates
    # Check for o' or g' variations (excluding English o'clock, dog's, etc.)
    text_lower = text.lower()

    # Look for o' / g' followed by Uzbek vowel/consonant, not o'clock
    if not re.search(r"\bo['ʻ’‘`]clock\b", text_lower):
        if re.search(r"\b[a-z]*[og]['ʻ’‘`][a-z]*\b", text_lower):
            # Check if it's not a common English possessive (like dog's, cat's)
            for m in re.finditer(r"\b([a-z]+)['ʻ’‘`]([a-z]+)?\b", text_lower):
                base, suffix = m.group(1), m.group(2) or ""
                if (base.endswith("o") or base.endswith("g")) and suffix != "s":
                    return "uz"

    # Tokenize words, stripping punctuation and apostrophes
    clean_text = re.sub(f"[{APOSTROPHE_CHARS}]", "", text_lower)
    words = re.findall(r"[a-z]+", clean_text)

    for w in words:
        if w in UZ_LATIN_WORDS:
            return "uz"
        for suf in UZ_SUFFIXES:
            if w.endswith(suf) and len(w) > len(suf):
                return "uz"

    for w in words:
        if w in EN_LATIN_WORDS:
            return "en"

    return "uz"
