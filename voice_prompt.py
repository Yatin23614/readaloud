"""Turn a description such as "calm older Indian man, a bit slow" into a voice.

Everything happens on this computer with a word list: the description picks the closest of
Microsoft's voices and sets its speed and pitch. It doesn't clone or invent a new speaker.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Indian languages first; "Indian" alone means Indian English
LANGUAGES = {
    "hindi": "hi-IN", "tamil": "ta-IN", "telugu": "te-IN", "bengali": "bn-IN", "bangla": "bn-IN",
    "marathi": "mr-IN", "gujarati": "gu-IN", "kannada": "kn-IN", "malayalam": "ml-IN", "urdu": "ur-IN",
    "british": "en-GB", "uk": "en-GB", "american": "en-US", "usa": "en-US",
    "australian": "en-AU", "irish": "en-IE", "canadian": "en-CA", "french": "fr-FR",
    "german": "de-DE", "spanish": "es-ES", "italian": "it-IT", "japanese": "ja-JP",
}
LOCALE_NAMES = {
    "en-IN": "Indian English", "hi-IN": "Hindi", "ta-IN": "Tamil", "te-IN": "Telugu", "bn-IN": "Bengali",
    "mr-IN": "Marathi", "gu-IN": "Gujarati", "kn-IN": "Kannada", "ml-IN": "Malayalam", "ur-IN": "Urdu (India)",
    "en-GB": "British English", "en-US": "American English", "en-AU": "Australian English",
    "en-IE": "Irish English", "en-CA": "Canadian English", "fr-FR": "French", "de-DE": "German",
    "es-ES": "Spanish", "it-IT": "Italian", "ja-JP": "Japanese",
}
FEMALE = {"female", "woman", "women", "lady", "girl", "she", "her", "mother", "mom", "aunty", "auntie",
          "grandmother", "grandma", "dadi", "nani", "didi"}
MALE = {"male", "man", "men", "guy", "boy", "he", "him", "gentleman", "father", "dad", "uncle",
        "grandfather", "grandpa", "dada", "nana", "bhaiya"}
# word -> (speed %, pitch Hz)
TONE = {
    "slow": (-20, 0), "slower": (-20, 0), "slowly": (-20, 0), "relaxed": (-12, -2), "calm": (-12, -3),
    "calming": (-12, -3), "soothing": (-15, -4), "gentle": (-10, 0), "soft": (-8, 0), "sleepy": (-25, -6),
    "bedtime": (-20, -4), "clear": (-5, 0), "teacher": (-8, 0), "storyteller": (-10, -2),
    "fast": (25, 0), "faster": (25, 0), "quick": (25, 0), "quickly": (25, 0), "brisk": (15, 0),
    "energetic": (15, 6), "excited": (15, 8), "lively": (12, 6), "cheerful": (8, 6), "happy": (6, 6),
    "news": (8, -2), "newsreader": (8, -2),
    "deep": (0, -15), "deeper": (0, -15), "low": (0, -12), "bass": (0, -18), "serious": (-4, -6),
    "high": (0, 15), "higher": (0, 15), "bright": (0, 8),
    "old": (-12, -8), "older": (-10, -8), "elderly": (-15, -10), "mature": (-5, -6),
    "grandmother": (-15, -8), "grandma": (-15, -8), "dadi": (-15, -8), "nani": (-15, -8),
    "grandfather": (-15, -10), "grandpa": (-15, -10), "dada": (-15, -10), "nana": (-15, -10),
    "young": (5, 8), "younger": (5, 8), "girl": (4, 12), "boy": (4, 12), "child": (5, 20), "kid": (5, 20),
}
MORE = {"very", "really", "extra", "super", "much"}
LESS = {"slightly", "bit", "little", "somewhat"}
EXPRESSIVE = {"expressive", "storyteller", "lively", "cheerful", "happy", "excited", "energetic", "warm", "friendly"}
# best-sounding first, for languages with many voices
PREFERRED = ["en-IN-NeerjaNeural", "en-IN-PrabhatNeural", "en-US-AvaMultilingualNeural",
             "en-US-AndrewMultilingualNeural", "en-GB-SoniaNeural", "en-GB-RyanNeural"]
# the Indian voices, so descriptions work before the online voice list has loaded
INDIAN_VOICES = [
    {"name": f"{loc}-{who}Neural", "gender": g, "locale": loc}
    for loc, f, m in (
        ("en-IN", "Neerja", "Prabhat"), ("hi-IN", "Swara", "Madhur"), ("ta-IN", "Pallavi", "Valluvar"),
        ("te-IN", "Shruti", "Mohan"), ("bn-IN", "Tanishaa", "Bashkar"), ("mr-IN", "Aarohi", "Manohar"),
        ("gu-IN", "Dhwani", "Niranjan"), ("kn-IN", "Sapna", "Gagan"), ("ml-IN", "Sobhana", "Midhun"),
        ("ur-IN", "Gul", "Salman"))
    for who, g in ((f, "Female"), (m, "Male"))
] + [{"name": "en-IN-NeerjaExpressiveNeural", "gender": "Female", "locale": "en-IN"}]


@dataclass
class Match:
    voice: str
    gender: str
    locale: str
    rate: int = 0  # percent
    pitch: int = 0  # Hz
    understood: list = field(default_factory=list)  # words of the description that were used


def match(prompt: str, voices: list[dict] | None = None) -> Match | None:
    """The closest voice for a description, or None if no word in it was understood."""
    voices = voices or INDIAN_VOICES
    words = re.findall(r"[a-z]+", prompt.lower())
    used: list[str] = []
    locale, gender = None, None
    rate = pitch = 0
    factor = 1.0
    negate = False
    for w in words:
        if w in ("not", "no", "without"):
            negate = True
            continue
        if w in MORE or w in LESS:
            factor = 1.5 if w in MORE else 0.5
            used.append(w)
            continue
        if w in ("too", "a", "and", "with", "of"):  # "not too fast", "a bit slow"
            continue
        hit = False
        if w in LANGUAGES and not negate:
            locale, hit = LANGUAGES[w], True
        elif w in ("indian", "india", "desi"):
            hit = True
        if w in FEMALE or w in MALE:
            is_female = (w in FEMALE) != negate
            gender, hit = ("Female" if is_female else "Male"), True
        if w in TONE:
            dr, dp = TONE[w]
            if not negate:
                rate += round(dr * factor)
                pitch += round(dp * factor)
            hit = True
        if w in EXPRESSIVE:
            hit = True
        if hit:
            used.append(w)
        factor, negate = 1.0, False
    if not used or all(w in MORE | LESS for w in used):
        return None

    locale = locale or "en-IN"  # "man, slow" with no language: an Indian voice
    pool = [v for v in voices if v["locale"] == locale]
    if not pool:
        return None
    pool = [v for v in pool if gender in (None, v["gender"])] or pool
    want_expressive = any(w in EXPRESSIVE for w in used)

    def score(v: dict) -> tuple:
        rank = PREFERRED.index(v["name"]) if v["name"] in PREFERRED else len(PREFERRED)
        return (0 if want_expressive and "Expressive" in v["name"] else 1, rank, v["name"])

    best = min(pool, key=score)
    return Match(best["name"], best["gender"], locale, max(-50, min(100, rate)), max(-50, min(50, pitch)), used)
