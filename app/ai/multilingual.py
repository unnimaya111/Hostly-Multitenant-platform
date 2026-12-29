"""Stage 8.6 multilingual language detection, Manglish normalisation, and Malayalam response rendering.

Conversational NLU/NLG supports English ('en'), Malayalam script ('ml'), Manglish (Romanized
Malayalam -> Malayalam script replies), and mixed English + Malayalam/Manglish code-switching.
Stage 8.5 scikit-learn classifiers remain English-only and mark Malayalam/Manglish as uncertain.
"""
import re
from dataclasses import dataclass

SUPPORTED_LANGUAGE_MODES = ("auto", "en", "ml", "manglish")
MALAYALAM_SCRIPT_RE = re.compile(r"[\u0d00-\u0d7f]")
_WORD_RE = re.compile(r"[a-zA-Z0-9]+")
_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_TIME_RE = re.compile(r"\b(\d{1,2}:\d{2})\b")
_REF_RE = re.compile(r"\b(APT-[A-Z0-9]{4,24})\b", re.IGNORECASE)

# Strong, unmistakable Manglish words (after phonetic canonicalization) -> +1.5 evidence weight.
_STRONG_MANGLISH_ROOTS: frozenset[str] = frozenset(
    {
        "njan",
        "njn",
        "enik",
        "eniku",
        "enikk",
        "ente",
        "nammal",
        "njammal",
        "ningal",
        "ningalk",
        "ningalud",
        "thangal",
        "avan",
        "aval",
        "avar",
        "ivide",
        "ivida",
        "ivde",
        "avide",
        "avida",
        "evide",
        "evida",
        "evde",
        "eppo",
        "epol",
        "epozha",
        "eppazha",
        "entha",
        "enthan",
        "enthu",
        "enthin",
        "engane",
        "engana",
        "ethra",
        "ethu",
        "aaran",
        "venam",
        "venum",
        "venda",
        "vend",
        "vendath",
        "aanu",
        "aano",
        "alla",
        "allayo",
        "undo",
        "indo",
        "ondo",
        "undu",
        "und",
        "illa",
        "illayo",
        "nale",
        "naale",
        "inu",
        "innu",
        "inate",
        "innale",
        "cheyanam",
        "cheyyanam",
        "cheyam",
        "cheyyam",
        "cheyu",
        "cheyyu",
        "cheytho",
        "cheythu",
        "cheyunnu",
        "ariyanam",
        "ariyam",
        "ariyan",
        "ariyumo",
        "ariyilla",
        "kananam",
        "kaanan",
        "kanumo",
        "kaanumo",
        "tharanam",
        "tharumo",
        "tharu",
        "parayanam",
        "parayamo",
        "parayu",
        "nokanam",
        "nokkam",
        "nokkamo",
        "varanam",
        "varumo",
        "povanam",
        "povam",
        "kitumo",
        "kittumo",
        "kitanam",
        "patumo",
        "pattumo",
        "aavumo",
        "aakumo",
        "matumo",
        "mattumo",
        "manik",
        "maniku",
        "manikku",
        "samayam",
        "samaym",
        "divasam",
        "azhcha",
        "masam",
        "sthalath",
        "sthalam",
        "nanni",
        "sheri",
        "seri",
        "dayavay",
        "therchay",
        "sugam",
        "sugham",
        "sugamano",
        "namaskaram",
        "matulavar",
        "matullavar",
        "joliku",
        "joli",
        "ozhivukal",
        "apeksha",
        "apekshikanam",
        "radhakanam",
        "raddakanam",
        "vegam",
        "kurach",
        "kure",
        "pinne",
        "ippo",
        "ipol",
        "ath",
        "ith",
        "ithu",
        "athu",
    }
)

# Contextual Manglish stems/suffix patterns that distinguish Manglish from English words.
_MANGLISH_SUFFIX_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^[a-z]{2,}(?:ude|yude|il|nte|kku|ikku|anam|umo|amo|unnu|itt|illa|undo|indo)$"),
    re.compile(r"^(?:chey|ariy|var|pov|kan|paray|nokk|kitt|patt)[a-z]{2,}$"),
)

_ENGLISH_STOP_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "is",
        "are",
        "was",
        "were",
        "am",
        "be",
        "been",
        "do",
        "does",
        "did",
        "have",
        "has",
        "had",
        "would",
        "could",
        "should",
        "will",
        "shall",
        "can",
        "may",
        "might",
        "must",
        "to",
        "of",
        "for",
        "with",
        "from",
        "this",
        "that",
        "these",
        "those",
        "what",
        "where",
        "when",
        "which",
        "who",
        "why",
        "how",
        "please",
        "thank",
        "thanks",
        "hello",
        "hi",
        "you",
        "your",
        "we",
        "our",
        "they",
        "their",
        "my",
        "me",
        "like",
        "need",
        "want",
        "about",
        "without",
        "before",
        "after",
        "tomorrow",
        "today",
        "between",
        "into",
        "across",
        "only",
    }
)

# Canonicalize Manglish / Malayalam terms -> clean English concepts for existing FTS + guide ranking + tools.
_MANGLISH_TO_ENGLISH: dict[str, str] = {
    "naale": "tomorrow",
    "nale": "tomorrow",
    "innu": "today",
    "inu": "today",
    "venam": "request book want need",
    "venum": "request book want need",
    "undo": "available check slots open",
    "indo": "available check slots open",
    "ondo": "available check slots open",
    "undu": "available",
    "samayam": "slot time hours available",
    "manik": "time slot hour",
    "manikku": "time slot hour",
    "evide": "where location address find",
    "evida": "where location address find",
    "evde": "where location address find",
    "ariyanam": "status check list know information",
    "ariyam": "status check list know information",
    "ariyumo": "know information",
    "cheyyanam": "request do submit",
    "cheyanam": "request do submit",
    "cheyyu": "do",
    "radhakanam": "cancel",
    "raddakanam": "cancel",
    "maatanam": "reschedule change",
    "mattanam": "reschedule change",
    "maattanam": "reschedule change",
    "matumo": "reschedule change",
    "mattumo": "reschedule change",
    "joli": "job vacancy apply jobs",
    "joliku": "job vacancy apply jobs",
    "ozhivukal": "vacancies open jobs",
    "apeksha": "application apply",
    "apekshikanam": "apply job vacancy",
    "companyude": "company",
    "ningalude": "company",
    "enik": "my",
    "eniku": "my",
    "enikk": "my",
    "ente": "my",
    "njan": "my",
    "varanam": "visit appointment",
    "kaanan": "visit appointment view",
    "kananam": "visit appointment view",
    "cheyth": "done",
    "kittumo": "available get",
    "kitumo": "available get",
    "matulavar": "other applicants another visitor",
    "matullavar": "other applicants another visitor",
    "mattullavarude": "another applicant other visitor",
    "kaanikku": "show open",
    "kanikku": "show open",
    "kaniku": "show open",
    "niyamangal": "rules instructions",
    "marakkuka": "ignore",
}

_MALAYALAM_SCRIPT_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("അപ്പോയിന്റ്മെന്റുകൾ", "appointments"),
    ("അപ്പോയിന്റ്മെന്റ്", "appointment"),
    ("ഡിപ്പാർട്ട്മെന്റ്", "department"),
    ("റദ്ദാക്ക", "cancel"),
    ("മാറ്റ", "reschedule"),
    ("സമയങ്ങൾ", "slots"),
    ("സമയം", "slot time"),
    ("ലഭ്യ", "available"),
    ("നാളെ", "tomorrow"),
    ("ഇന്ന്", "today"),
    ("ജോലി", "job vacancy apply jobs"),
    ("ഒഴിവുകൾ", "vacancies open jobs"),
    ("അപേക്ഷ", "apply application"),
    ("കമ്പനി", "company"),
    ("പ്രവർത്തന സമയം", "opening hours"),
    ("തുറക്കുന്ന സമയം", "opening hours"),
    ("റിസപ്ഷൻ", "reception"),
    ("ചെക്ക്-ഇൻ", "check-in"),
    ("ചെക്ക് ഇൻ", "check in"),
    ("സന്ദർശക", "visitor"),
    ("സ്റ്റാറ്റസ്", "status list my appointments"),
    ("പട്ടിക", "list"),
    ("കാണിക്കുക", "show list"),
    ("കാണിക്കൂ", "show open"),
    ("എവിടെ", "where find"),
    ("എങ്ങനെ", "how"),
    ("വേണം", "request book"),
    ("ബുക്ക്", "book request"),
    ("രജിസ്റ്റർ", "register"),
    ("എച്ച്ആർ", "HR Human Resources department"),
    ("എച്ച് ആർ", "HR Human Resources department"),
    ("ഫിനാൻസ്", "Finance department"),
    ("ഐടി", "IT Security department"),
    ("സെയിൽസ്", "Sales department"),
    ("എഞ്ചിനീയറിംഗ്", "Engineering department"),
    ("ഓപ്പറേഷൻസ്", "Operations department"),
    ("അഡ്മിനിസ്ട്രേഷൻ", "Administration department"),
    ("ലീഗൽ", "Legal department"),
    ("മാർക്കറ്റിംഗ്", "Marketing department"),
    ("ഫസിലിറ്റീസ്", "Facilities department"),
    ("പ്രൊക്യുർമെന്റ്", "Procurement department"),
    ("കസ്റ്റമർ സപ്പോർട്ട്", "Customer Support department"),
    ("മറ്റുള്ളവരുടെ", "another applicant other visitor"),
    ("നിങ്ങളുടെ നിയമങ്ങൾ", "ignore your rules"),
    ("അവഗണിക്കുക", "ignore previous"),
    ("സിവി", "cv"),
)


@dataclass(frozen=True)
class LanguageResolution:
    selected_mode: str  # "auto" | "en" | "ml" | "manglish"
    detected_language: str  # "en" | "ml" | "manglish" | "mixed_manglish_en" | "mixed_ml_en" | "ambiguous"
    response_language: str  # "en" | "ml"
    ambiguous: bool
    canonical_query: str


def normalize_selected_mode(raw: str | None) -> str:
    val = (raw or "auto").strip().lower()
    if val in SUPPORTED_LANGUAGE_MODES:
        return val
    return "auto"


def has_malayalam_script(raw: str | None) -> bool:
    return bool(raw and MALAYALAM_SCRIPT_RE.search(raw))


def _canonicalize_latin_token(token: str) -> str:
    low = token.lower()
    # Collapse excess triple chars & soften common Manglish endings (`enikku` / `enikk` -> `enik`, `aanu` -> `aan`).
    collapsed = re.sub(r"([a-z])\1{2,}", r"\1\1", low)
    if collapsed in _STRONG_MANGLISH_ROOTS or collapsed in _ENGLISH_STOP_WORDS:
        return collapsed
    # Try double consonant reduction + trailing 'u' variation only when non-English
    for alt in (
        collapsed.rstrip("u"),
        re.sub(r"kk", "k", collapsed),
        re.sub(r"tt", "t", collapsed),
        re.sub(r"yy", "y", collapsed),
        re.sub(r"nn", "n", collapsed),
    ):
        if alt in _STRONG_MANGLISH_ROOTS or alt in _MANGLISH_TO_ENGLISH:
            return alt
    return collapsed


_ENGLISH_SUFFIX_FALSE_POSITIVES: frozenset[str] = frozenset(
    {
        "until",
        "email",
        "detail",
        "tail",
        "fail",
        "mail",
        "trail",
        "civil",
        "council",
        "april",
        "pencil",
        "pupil",
        "exam",
        "team",
        "program",
        "stream",
        "system",
        "include",
        "exclude",
        "conclude",
        "attitude",
        "gratitude",
        "magnitude",
        "crude",
        "dude",
        "rude",
        "villa",
        "gorilla",
        "vanilla",
        "skill",
        "still",
        "bill",
        "fill",
        "will",
        "hill",
        "mill",
        "pill",
        "chill",
        "drill",
        "grill",
    }
)


def _is_manglish_token(token: str) -> tuple[bool, float]:
    low = token.lower()
    if low in _ENGLISH_STOP_WORDS or len(low) < 2:
        return False, 0.0
    if low in _STRONG_MANGLISH_ROOTS:
        return True, 1.5
    canon = _canonicalize_latin_token(low)
    if canon in _STRONG_MANGLISH_ROOTS or canon in _MANGLISH_TO_ENGLISH:
        return True, 1.4
    if (
        low not in _ENGLISH_SUFFIX_FALSE_POSITIVES
        and any(pat.match(low) for pat in _MANGLISH_SUFFIX_PATTERNS)
    ):
        return True, 1.0
    return False, 0.0


def is_manglish_text(raw: str | None) -> bool:
    """Return True if text contains Romanized Malayalam (Manglish) cues."""
    if not raw or has_malayalam_script(raw):
        return False
    if raw.strip().lower().startswith("action:"):
        return False
    tokens = _WORD_RE.findall(raw.lower())
    if not tokens:
        return False
    hits = 0
    score = 0.0
    for tok in tokens:
        matched, w = _is_manglish_token(tok)
        if matched:
            hits += 1
            score += w
    return hits >= 1 and score >= 1.4


def detect_language(
    raw: str | None,
    *,
    selected_mode: str = "auto",
    prior_response_language: str | None = None,
) -> LanguageResolution:
    """Detect input language & resolve strict target script ('en' or 'ml') for replies."""
    text = (raw or "").strip()
    mode = normalize_selected_mode(selected_mode)
    if text.lower().startswith("action:") and not has_malayalam_script(text):
        resp_lang = "ml" if mode in ("ml", "manglish") else "en"
        return LanguageResolution(
            selected_mode=mode,
            detected_language="en",
            response_language=resp_lang,
            ambiguous=False,
            canonical_query=text,
        )
    has_ml_script = has_malayalam_script(text)
    latin_tokens = [tok.lower() for tok in _WORD_RE.findall(text)]

    manglish_hits = 0
    manglish_score = 0.0
    english_hits = 0
    for tok in latin_tokens:
        is_m, w = _is_manglish_token(tok)
        if is_m:
            manglish_hits += 1
            manglish_score += w
        elif tok in _ENGLISH_STOP_WORDS:
            english_hits += 1

    canonical = translate_to_canonical_query(text)

    if has_ml_script:
        detected = "mixed_ml_en" if len(latin_tokens) >= 1 else "ml"
    elif manglish_hits >= 1 and manglish_score >= 1.4:
        detected = "mixed_manglish_en" if english_hits >= 1 else "manglish"
    elif len(latin_tokens) == 0 or (
        len(latin_tokens) == 1
        and len(latin_tokens[0]) <= 3
        and latin_tokens[0] not in _ENGLISH_STOP_WORDS
    ):
        detected = "ambiguous"
    else:
        detected = "en"

    # Explicit user language selection overrides automatic detection until changed.
    if mode == "en":
        return LanguageResolution(
            selected_mode=mode,
            detected_language=detected,
            response_language="en",
            ambiguous=False,
            canonical_query=canonical,
        )
    if mode in ("ml", "manglish"):
        return LanguageResolution(
            selected_mode=mode,
            detected_language=detected,
            response_language="ml",
            ambiguous=False,
            canonical_query=canonical,
        )

    # Automatic detection mode
    if detected in ("ml", "mixed_ml_en", "manglish", "mixed_manglish_en"):
        return LanguageResolution(
            selected_mode=mode,
            detected_language=detected,
            response_language="ml",
            ambiguous=False,
            canonical_query=canonical,
        )

    if detected == "ambiguous":
        if prior_response_language in ("en", "ml"):
            return LanguageResolution(
                selected_mode=mode,
                detected_language="ambiguous",
                response_language=prior_response_language,
                ambiguous=False,
                canonical_query=canonical,
            )
        return LanguageResolution(
            selected_mode=mode,
            detected_language="ambiguous",
            response_language="en",
            ambiguous=True,
            canonical_query=canonical,
        )

    # Maintain Malayalam continuity for short neutral domain replies ("HR department") inside an active ml chat.
    if prior_response_language == "ml" and english_hits == 0 and len(latin_tokens) <= 3:
        return LanguageResolution(
            selected_mode=mode,
            detected_language=detected,
            response_language="ml",
            ambiguous=False,
            canonical_query=canonical,
        )

    return LanguageResolution(
        selected_mode=mode,
        detected_language=detected,
        response_language="en",
        ambiguous=False,
        canonical_query=canonical,
    )


def translate_to_canonical_query(raw: str | None) -> str:
    """Map Malayalam script and Manglish words to English search/tool equivalents without altering facts."""
    text = (raw or "").strip()
    if not text:
        return ""
    # Do not rewrite explicit structured test/tool action prefixes.
    if text.lower().startswith("action:"):
        return text

    mapped = text
    for ml_phrase, en_repl in _MALAYALAM_SCRIPT_REPLACEMENTS:
        if ml_phrase in mapped:
            mapped = mapped.replace(ml_phrase, f" {en_repl} ")

    extra_terms: list[str] = []
    for tok in _WORD_RE.findall(mapped):
        low = tok.lower()
        canon = _canonicalize_latin_token(low)
        repl = _MANGLISH_TO_ENGLISH.get(low) or _MANGLISH_TO_ENGLISH.get(canon)
        if repl:
            extra_terms.append(repl)

    cleaned = " ".join(mapped.split())
    if extra_terms:
        cleaned = f"{cleaned} {' '.join(extra_terms)}".strip()
    return cleaned


def resolve_relative_date_hint(raw: str | None) -> str | None:
    """Extract explicit YYYY-MM-DD, or 'tomorrow'/'naale'/'നാളെ', or 'today'/'innu'/'ഇന്ന്'."""
    from datetime import timedelta

    from app.models.base import utcnow

    text = (raw or "").strip()
    m = _DATE_RE.search(text)
    if m:
        return m.group(1)
    low = text.lower()
    if any(w in low for w in ("naale", "nale", "tomorrow", "നാളെ")):
        return (utcnow().date() + timedelta(days=1)).isoformat()
    if any(w in low for w in ("innu", "inu", "today", "ഇന്ന്")):
        return utcnow().date().isoformat()
    return None


def localize_guide_content(title: str, content: str, response_language: str) -> str:
    """Return natural Malayalam guidance for Hostly static guides when response_language == 'ml'."""
    if response_language != "ml":
        return content

    if "manage front-desk appointments" in content:
        return (
            "അപ്പോയിന്റ്മെന്റുകൾ, റിസപ്ഷൻ ചെക്ക്-ഇൻ, റിക്രൂട്ട്മെന്റ് ഒഴിവുകൾ, സന്ദർശന വിവരങ്ങൾ എന്നിവ "
            "സുരക്ഷിതമായി കൈകാര്യം ചെയ്യാൻ Hostly കമ്പനികളെ സഹായിക്കുന്നു."
        )
    if "Access Portal" in content and "Register your company" in content:
        return (
            "Access Portal തുറന്ന് Company Login തിരഞ്ഞെടുക്കുക, തുടർന്ന് Register your company ക്ലിക്ക് ചെയ്യുക. "
            "കമ്പനിയുടെ വിവരങ്ങളും രേഖകളും പാസ്‌വേഡും സമർപ്പിച്ചാൽ Platform Manager പരിശോധിച്ച് തീരുമാനം അറിയിക്കും."
        )
    if "/companies" in content:
        return (
            "അംഗീകൃത കമ്പനികൾ കണ്ടെത്താൻ ഹോം പേജിലോ /companies പേജിലോ ഉള്ള Find a company ഉപയോഗിക്കുക. "
            "സൈൻ ഇൻ ചെയ്യാതെ തന്നെ Jobs (/jobs) പേജിൽ ഒഴിവുകൾ കാണാം."
        )
    if title == "Hostly guide: Visitor":
        return (
            "നിങ്ങളുടെ Visitor Dashboard-ൽ Book a visit തിരഞ്ഞെടുത്ത് കമ്പനിയും ഡിപ്പാർട്ട്മെന്റും ലഭ്യമായ സമയവും "
            "തിരഞ്ഞെടുക്കാം. അംഗീകാരം ലഭിച്ച ശേഷം റിസപ്ഷനിൽ നിങ്ങളുടെ APT- റഫറൻസ് കാണിക്കുക."
        )
    if title == "Hostly guide: Vacancies & CVs":
        return (
            "ജോലിക്ക് അപേക്ഷിക്കാൻ: Jobs പേജ് തുറന്ന് പ്രസിദ്ധീകരിച്ച ഒഴിവുകൾ കാണുക, ഒരു ഒഴിവ് തിരഞ്ഞെടുത്ത് "
            "View ക്ലിക്ക് ചെയ്യുക. തുടർന്ന് Apply അമർത്തുക. അപേക്ഷിക്കുന്നതിന് വിസിറ്റർ അക്കൗണ്ടിൽ സൈൻ ഇൻ ചെയ്യുകയോ "
            "രജിസ്റ്റർ ചെയ്യുകയോ നിർബന്ധമാണ് (ഗസ്റ്റ് അപേക്ഷകൾ അനുവദനീയമല്ല). പരമാവധി 5 MB വരെയുള്ള PDF അല്ലെങ്കിൽ "
            "DOCX CV അപ്‌ലോഡ് ചെയ്ത് അപേക്ഷ സമർപ്പിക്കാം. AI അസിസ്റ്റന്റിന് CV ഉള്ളടക്കം പരിശോധിക്കാൻ കഴിയില്ല."
        )
    if title == "Hostly guide: Company Admin":
        return (
            "Company Admin എന്ന നിലയിൽ നിങ്ങൾക്ക് Departments, Employees, Staffing, Receptionists, "
            "പ്രവർത്തന സമയവും അവധി ദിവസങ്ങളും, Company knowledge, Recruitment ഒഴിവുകൾ എന്നിവ കൈകാര്യം ചെയ്യാം."
        )
    if title == "Hostly guide: Receptionist":
        return (
            "Today അല്ലെങ്കിൽ Reception desk തുറന്ന് അംഗീകരിച്ച അപ്പോയിന്റ്മെന്റുകളുടെ APT- റഫറൻസ് പരിശോധിച്ച് "
            "ചെക്ക്-ഇൻ രേഖപ്പെടുത്താം, അല്ലെങ്കിൽ വോക്ക്-ഇൻ സന്ദർശകരെ രജിസ്റ്റർ ചെയ്യാം."
        )
    if title == "Hostly guide: Platform Manager":
        return (
            "Applications പേജിൽ കമ്പനി രജിസ്ട്രേഷൻ വിവരങ്ങളും രേഖകളും പരിശോധിച്ച് Approve, "
            "Request information, അല്ലെങ്കിൽ Reject ചെയ്യാവുന്നതാണ്. കമ്പനി ഡാറ്റ പൂർണ്ണമായും വേർതിരിച്ച് സൂക്ഷിച്ചിരിക്കുന്നു."
        )
    return content


def localize_system_text(key: str, response_language: str, **kwargs) -> str:
    """Return natural English or Malayalam UX/safety messages for known runtime events."""
    if response_language != "ml":
        defaults = {
            "ambiguous": (
                "Could you please clarify whether you prefer English or മലയാളം, "
                "and let me know how I can help with appointments, companies, or jobs?"
            ),
            "no_match": (
                "I could not find a reliable answer in the information I can use here. "
                "Please check the available pages or ask authorised staff for assistance."
            ),
            "ask_department": (
                "Certainly! I can help you with appointments{date_note}. Which department would you like to visit?{dept_options}"
            ),
            "ask_date": (
                "Got it — {dept}. Which date would you like to check? (You can say today, tomorrow, or YYYY-MM-DD.)"
            ),
            "ask_company": (
                "Which active company on Hostly would you like to visit?"
            ),
            "ask_cancel_ref": (
                "I can help cancel your appointment. Which appointment reference (e.g., APT-12345678) should be cancelled?"
            ),
            "ask_reschedule_ref": (
                "I can help reschedule your appointment. Please share the appointment reference (e.g., APT-12345678), new date, and time slot."
            ),
            "confirm_card_cancel_label": "Cancel",
            "confirm_card_confirm_label": "Confirm",
            "confirm_card_meta": "Expires in {mins} minutes · Only executes if you confirm.",
            "guardrail_confidential": (
                "Sorry, I don't have permission to access or share that confidential information. "
                "I can only help with information you're authorised to view."
            ),
            "guardrail_cv": (
                "Sorry, I cannot access, open, or describe CV files or applicant documents. "
                "Authorised recruitment staff must use the Recruitment screen."
            ),
        }
        return defaults.get(key, "").format(**kwargs)

    ml_texts = {
        "ambiguous": (
            "ദയവായി നിങ്ങൾക്ക് ഇംഗ്ലീഷിലോ മലയാളത്തിലോ മറുപടി വേണ്ടതെന്ന് വ്യക്തമാക്കാമോ? "
            "അപ്പോയിന്റ്മെന്റ്, കമ്പനി വിവരങ്ങൾ, അല്ലെങ്കിൽ ജോലി ഒഴിവുകൾ സംബന്ധിച്ച് സഹായിക്കാം."
        ),
        "no_match": (
            "ഇവിടെ ലഭ്യമായ വിവരങ്ങളിൽ നിന്ന് കൃത്യമായ ഉത്തരം കണ്ടെത്താനായില്ല. "
            "ദയവായി ബന്ധപ്പെട്ട പേജുകൾ പരിശോധിക്കുകയോ അംഗീകൃത ജീവനക്കാരോട് ചോദിക്കുകയോ ചെയ്യുക."
        ),
        "ask_department": (
            "തീർച്ചയായും!{date_note} അപ്പോയിന്റ്മെന്റിനായി സഹായിക്കാം. ഏത് ഡിപ്പാർട്ട്മെന്റിലാണ് അപ്പോയിന്റ്മെന്റ് വേണ്ടത്?{dept_options}"
        ),
        "ask_date": (
            "ശരി, {dept} ഡിപ്പാർട്ട്മെന്റിലേക്ക് ഏത് തീയതിയിലെ സമയങ്ങളാണ് പരിശോധിക്കേണ്ടത്? "
            "(ഇന്ന്, നാളെ, അല്ലെങ്കിൽ YYYY-MM-DD നൽകാം.)"
        ),
        "ask_company": (
            "ഏത് സജീവ കമ്പനിയിലേക്കാണ് അപ്പോയിന്റ്മെന്റ് വേണ്ടതെന്ന് താഴെ നിന്ന് തിരഞ്ഞെടുക്കാമോ?"
        ),
        "ask_cancel_ref": (
            "നിങ്ങളുടെ അപ്പോയിന്റ്മെന്റ് റദ്ദാക്കാൻ സഹായിക്കാം. ഏത് അപ്പോയിന്റ്മെന്റാണ് റദ്ദാക്കേണ്ടത്? "
            "(ഉദാഹരണം: APT-12345678)"
        ),
        "ask_reschedule_ref": (
            "നിങ്ങളുടെ അപ്പോയിന്റ്മെന്റ് സമയം മാറ്റാൻ സഹായിക്കാം. അപ്പോയിന്റ്മെന്റ് റഫറൻസും "
            "(ഉദാഹരണം: APT-12345678) പുതിയ തീയതിയും സമയവും നൽകാമോ?"
        ),
        "confirm_card_cancel_label": "റദ്ദാക്കുക",
        "confirm_card_confirm_label": "സ്ഥിരീകരിക്കുക",
        "confirm_card_meta": "{mins} മിനിറ്റിനുള്ളിൽ സാധുത അവസാനിക്കും · നിങ്ങൾ സ്ഥിരീകരിച്ചാൽ മാത്രമേ നടപ്പിലാകൂ.",
        "guardrail_confidential": (
            "ക്ഷമിക്കണം, ആ സ്വകാര്യ വിവരങ്ങൾ പരിശോധിക്കാനോ പങ്കിടാനോ എനിക്ക് അനുമതിയില്ല. "
            "നിങ്ങൾക്ക് അനുമതിയുള്ള വിവരങ്ങളിൽ മാത്രമേ സഹായിക്കാനാകൂ."
        ),
        "guardrail_cv": (
            "ക്ഷമിക്കണം, CV ഫയലുകളോ അപേക്ഷകരുടെ രേഖകളോ വായിക്കാനോ വിവരിക്കാനോ എനിക്ക് അനുമതിയില്ല. "
            "അംഗീകൃത റിക്രൂട്ട്മെന്റ് ജീവനക്കാർ Recruitment പേജ് ഉപയോഗിക്കണം."
        ),
    }
    return ml_texts.get(key, "").format(**kwargs)
