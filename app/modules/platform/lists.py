"""Platform-wide lists every school shares: languages, grade levels, boards, states, board
rules. Kept as data here and synced into their tables at startup, like the permission
catalogue, so a board's rule change is a data change and a new deploy."""

from dataclasses import dataclass
from typing import Any

# (code, name in its own script, English name, a language of India)
LANGUAGES: tuple[tuple[str, str, str, bool], ...] = (
    ("as", "অসমীয়া", "Assamese", True),
    ("bn", "বাংলা", "Bengali", True),
    ("brx", "बड़ो", "Bodo", True),
    ("doi", "डोगरी", "Dogri", True),
    ("gu", "ગુજરાતી", "Gujarati", True),
    ("hi", "हिन्दी", "Hindi", True),
    ("kn", "ಕನ್ನಡ", "Kannada", True),
    ("ks", "کٲشُر", "Kashmiri", True),
    ("kok", "कोंकणी", "Konkani", True),
    ("mai", "मैथिली", "Maithili", True),
    ("ml", "മലയാളം", "Malayalam", True),
    ("mni", "মৈতৈলোন্", "Manipuri", True),
    ("mr", "मराठी", "Marathi", True),
    ("ne", "नेपाली", "Nepali", True),
    ("or", "ଓଡ଼ିଆ", "Odia", True),
    ("pa", "ਪੰਜਾਬੀ", "Punjabi", True),
    ("sa", "संस्कृतम्", "Sanskrit", True),
    ("sat", "ᱥᱟᱱᱛᱟᱲᱤ", "Santali", True),
    ("sd", "سنڌي", "Sindhi", True),
    ("ta", "தமிழ்", "Tamil", True),
    ("te", "తెలుగు", "Telugu", True),
    ("ur", "اردو", "Urdu", True),
    ("en", "English", "English", False),
    ("fr", "Français", "French", False),
    ("de", "Deutsch", "German", False),
    ("es", "Español", "Spanish", False),
    ("ja", "日本語", "Japanese", False),
    ("zh", "中文", "Chinese", False),
    ("ar", "العربية", "Arabic", False),
)
LANGUAGE_CODES = frozenset(c for c, *_ in LANGUAGES)

# NEP 2020 stages: foundational (pre-primary and classes 1 to 2), preparatory (3 to 5),
# middle (6 to 8), secondary (9 to 12).
GRADE_LEVELS: tuple[tuple[str, int, str, str], ...] = (
    ("pp1", 1, "foundational", "Pre-primary 1"),
    ("pp2", 2, "foundational", "Pre-primary 2"),
    ("pp3", 3, "foundational", "Pre-primary 3"),
    *(
        (str(n), 3 + n, stage, f"Class {n}")
        for n, stage in (
            (1, "foundational"),
            (2, "foundational"),
            (3, "preparatory"),
            (4, "preparatory"),
            (5, "preparatory"),
            (6, "middle"),
            (7, "middle"),
            (8, "middle"),
            (9, "secondary"),
            (10, "secondary"),
            (11, "secondary"),
            (12, "secondary"),
        )
    ),
)
GRADE_CODES = tuple(g[0] for g in GRADE_LEVELS)
GRADE_ORDER = {g[0]: g[1] for g in GRADE_LEVELS}

BOARDS: dict[str, str] = {
    "cbse": "CBSE",
    "cisce": "CISCE",
    "state": "State board",
    "ib": "IB",
    "cambridge": "Cambridge",
    "nios": "NIOS",
    "other": "Other",
}

STATES: tuple[str, ...] = (
    "Andhra Pradesh",
    "Arunachal Pradesh",
    "Assam",
    "Bihar",
    "Chhattisgarh",
    "Goa",
    "Gujarat",
    "Haryana",
    "Himachal Pradesh",
    "Jharkhand",
    "Karnataka",
    "Kerala",
    "Madhya Pradesh",
    "Maharashtra",
    "Manipur",
    "Meghalaya",
    "Mizoram",
    "Nagaland",
    "Odisha",
    "Punjab",
    "Rajasthan",
    "Sikkim",
    "Tamil Nadu",
    "Telangana",
    "Tripura",
    "Uttar Pradesh",
    "Uttarakhand",
    "West Bengal",
    "Andaman and Nicobar Islands",
    "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu",
    "Delhi",
    "Jammu and Kashmir",
    "Ladakh",
    "Lakshadweep",
    "Puducherry",
)


@dataclass(frozen=True)
class BoardRuleDef:
    key: str
    board: str
    grades: tuple[str, ...]
    kind: str  # min_languages, min_indian_languages, min_subjects, max_subjects, requires_language
    params: dict[str, Any]
    description: str


BOARD_RULES: tuple[BoardRuleDef, ...] = (
    BoardRuleDef(
        "cbse-three-languages",
        "cbse",
        ("6", "7", "8", "9"),
        "min_languages",
        {"n": 3},
        "CBSE from 2026-27: three languages in classes 6 to 9",
    ),
    BoardRuleDef(
        "cbse-two-indian-languages",
        "cbse",
        ("6", "7", "8", "9"),
        "min_indian_languages",
        {"n": 2},
        "CBSE from 2026-27: at least two of the three languages are Indian",
    ),
    BoardRuleDef(
        "cbse-senior-five-subjects",
        "cbse",
        ("11", "12"),
        "min_subjects",
        {"n": 5},
        "CBSE classes 11 and 12: at least five subjects",
    ),
    BoardRuleDef(
        "cbse-senior-one-language",
        "cbse",
        ("11", "12"),
        "min_languages",
        {"n": 1},
        "CBSE classes 11 and 12: at least one language",
    ),
    BoardRuleDef(
        "icse-english",
        "cisce",
        ("9", "10"),
        "requires_language",
        {"code": "en"},
        "ICSE: English is compulsory",
    ),
    BoardRuleDef(
        "icse-six-subjects",
        "cisce",
        ("9", "10"),
        "min_subjects",
        {"n": 6},
        "ICSE: at least six subjects",
    ),
    BoardRuleDef(
        "icse-eight-subjects",
        "cisce",
        ("9", "10"),
        "max_subjects",
        {"n": 8},
        "ICSE: at most eight subjects",
    ),
)
