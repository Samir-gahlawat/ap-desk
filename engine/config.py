"""All tunable settings in one place. Every value can be overridden by an environment variable."""
from __future__ import annotations

import os
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# --- paths -------------------------------------------------------------------
DB_PATH = os.environ.get("AP_DB_PATH", os.path.join(ROOT, "apdesk.sqlite3"))
DATA_DIR = os.path.join(ROOT, "data")
SAMPLES_DIR = os.path.join(ROOT, "samples")
UPLOAD_DIR = os.environ.get("AP_UPLOAD_DIR", os.path.join(ROOT, "uploads"))

# --- the buying company (names that must never be read as the vendor) ----------
BUYER_NAME = "Meridian Industrial Co."
BUYER_ALIASES = ["meridian industrial co", "meridian industrial"]

# --- matching tolerance -------------------------------------------------------
# An invoice amount is "close enough" to the PO balance when BOTH limits hold.
TOLERANCE_PCT = _float("AP_TOL_PCT", 2.0)      # percent of the PO balance
TOLERANCE_ABS = _float("AP_TOL_ABS", 250.0)    # currency units
LINE_PRICE_TOL_PCT = _float("AP_LINE_TOL_PCT", 2.0)
TAX_RATE_TOL_POINTS = _float("AP_TAX_TOL", 1.0)   # percentage points
ARITH_TOL = _float("AP_ARITH_TOL", 0.05)          # currency units for sum checks

# --- document reading ---------------------------------------------------------
MIN_TEXT_CHARS_PER_PAGE = _int("AP_MIN_TEXT_CHARS", 25)
OCR_DPI = _int("AP_OCR_DPI", 300)
MAX_PAGES = _int("AP_MAX_PAGES", 8)
LOW_CONFIDENCE = _float("AP_LOW_CONF", 0.60)       # critical field below this -> review
MAX_UPLOAD_BYTES = _int("AP_MAX_UPLOAD_MB", 15) * 1024 * 1024

# --- duplicate detection ------------------------------------------------------
DUP_REJECT_SCORE = 0.85
DUP_REVIEW_SCORE = 0.50
DUP_DATE_WINDOW_DAYS = 7

# --- implied PO ---------------------------------------------------------------
IMPLIED_PO_MIN_SCORE = 0.80      # below this: no automatic choice
IMPLIED_PO_MIN_MARGIN = 0.15     # lead over the second candidate

# --- dates --------------------------------------------------------------------
DATE_ORDER = os.environ.get("AP_DATE_ORDER", "MDY")   # used only when a date is ambiguous
FUTURE_DAYS_ALLOWED = 7
STALE_DAYS = 180

# --- demo pacing --------------------------------------------------------------
# A real run is fast. For the live demo the UI can ask the server to hold each
# stage for a short time so people can watch. The pacing never changes any result.
PACE_MS_DEFAULT = _int("AP_PACE_MS", 450)

# --- optional AI assist -------------------------------------------------------
AI_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
AI_MODEL = os.environ.get("AP_AI_MODEL", "claude-sonnet-5-5")
AI_ENABLED = bool(AI_KEY) and os.environ.get("AP_AI_ASSIST", "1") == "1"


def as_of() -> date:
    """The date used for date sanity checks. Set AP_AS_OF=YYYY-MM-DD to freeze it (tests do)."""
    v = os.environ.get("AP_AS_OF")
    if v:
        return date.fromisoformat(v)
    return date.today()
