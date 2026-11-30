"""Shared text normalization and region-alias helpers for domain, application, and infrastructure."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Mapping, Sequence
from email.utils import parseaddr
from typing import Any, Literal
from urllib.parse import urlsplit

import pycountry

from domain.application import EmailProvider

MAX_JOB_CHARS = 12_000
SUPPORTED_RESUME_EXTENSIONS: tuple[str, ...] = (".pdf", ".docx", ".md", ".txt")
NUMBER_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")

_PLACEHOLDER_OPTION_VALUES = frozenset(
    {
        "",
        "select",
        "select one",
        "select an option",
        "select option",
        "select a value",
        "choose",
        "choose one",
        "choose an option",
        "please select",
        "please choose",
        "none",
    }
)
_PLACEHOLDER_OPTION_PREFIXES = (
    "select one",
    "select an option",
    "select option",
    "select a value",
    "please select",
    "choose one",
    "choose an option",
    "please choose",
)

_SHARED_ATS_HOSTS = frozenset(
    {
        "ats.rippling.com",
        "apply.workable.com",
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "jobs.ashbyhq.com",
        "jobs.lever.co",
        "jobs.smartrecruiters.com",
    }
)

_URL_RE = re.compile(r"https?://[^\s<>'\"\)\]]+", re.IGNORECASE)
_CODE_CONTEXT_RE = re.compile(
    r"(?:(?:verification|confirmation|security|one[- ]time|passcode|otp)\s*(?:code|pin|number|token)?|"
    r"\b(?:code|passcode|pin|otp)\b)\s*(?:(?:below|is)\b)?\s*[:\-]?\s*\b([A-Z0-9]{5,10})\b",
    re.IGNORECASE,
)
_STANDALONE_DIGITS_RE = re.compile(r"^\s*(\d{5,8})\s*$", re.MULTILINE)
_URL_IGNORE_RE = re.compile(
    r"(?:unsubscribe|privacy|terms|preferences|manage[-_]notifications|mailto:|"
    r"linkedin\.com|facebook\.com|instagram\.com|twitter\.com|x\.com|youtube\.com|"
    r"\.(?:png|jpe?g|gif|svg|css|js|ico|woff2?)(?:\?|$))",
    re.IGNORECASE,
)
_URL_VERIFY_RE = re.compile(
    r"(?:verify|confirm|activate|validate|validation|token|userverify|emailverif|registration|auth|code=)",
    re.IGNORECASE,
)
_ANCHOR_VERIFY_RE = re.compile(r"\b(?:verify|confirm|activate|validate)\b", re.IGNORECASE)
_STYLE_SCRIPT_COMMENT_RE = re.compile(
    r"<style\b[^>]*>.*?</style\s*>|<script\b[^>]*>.*?</script\s*>|<!--.*?-->",
    re.IGNORECASE | re.DOTALL,
)
_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|br|tr|td|th|li|ul|ol|table|thead|tbody|section|article|header|footer|h[1-6]|blockquote|pre|hr)\b[^>]*>",
    re.IGNORECASE,
)
# Preserve angle-bracketed URLs like <https://...> and numeric tokens like <482910>.
_HTML_TAG_RE = re.compile(r"<(?!(?:https?|mailto):)(?:/?[A-Za-z]|!|\?)[^>]*>")
_ANCHOR_RE = re.compile(
    r"""<a\b[^>]*?\shref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))[^>]*>(.*?)</a\s*>""",
    re.IGNORECASE | re.DOTALL,
)
_SEMICOLON_HTML_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z][a-z0-9]+);", re.IGNORECASE)
_URL_SPLIT_RE = re.compile(r"[\s<>'\"]")
_GMAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com"})
_ICLOUD_DOMAINS = frozenset({"icloud.com", "me.com", "mac.com"})


def strip_accents(value: str) -> str:
    """Convert accented characters (e.g. 'Québec', 'Résumé') to plain ASCII equivalents."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_text(value: str | None) -> str:
    """Trim, casefold, and collapse internal whitespace."""
    return " ".join(str(value or "").strip().casefold().split())


def contains_whole_term(text: str, term: str) -> bool:
    """Return True when `term` appears as a whole word/phrase inside `text` (case-insensitive)."""
    cleaned = " ".join(term.strip().split())
    if not cleaned:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(cleaned)}(?!\w)", text, re.IGNORECASE))


def is_http_url(value: str | None) -> bool:
    """Return True when `value` starts with `http://` or `https://`."""
    return str(value or "").strip().startswith(("http://", "https://"))


def extract_job_url(raw_job: Mapping[str, Any]) -> str | None:
    """Resolve the best available apply/posting URL from a raw scraped job dict."""
    url = raw_job.get("job_url_direct") or raw_job.get("apply_url") or raw_job.get("job_url")
    cleaned = str(url).strip() if url else ""
    return cleaned or None


def canonical_job_url(url: str | None) -> str:
    """Normalize a job URL so trailing slashes or tracking params do not create duplicate records."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw.casefold()
    base = f"{parsed.scheme.casefold()}://{parsed.netloc.casefold()}{parsed.path.rstrip('/')}"
    if "indeed." in parsed.netloc.casefold() and parsed.query:
        for part in parsed.query.split("&"):
            if part.startswith("jk="):
                return f"{base}?{part}"
    return base


_COMPANY_SUFFIX_TOKENS = frozenset(
    {
        "inc",
        "incorporated",
        "ltd",
        "limited",
        "llc",
        "llp",
        "lp",
        "corp",
        "corporation",
        "co",
        "company",
        "plc",
        "group",
        "holdings",
        "holding",
        "enterprises",
        "international",
        "global",
        "canada",
        "us",
        "usa",
        "america",
        "north",
        "capital",
        "markets",
        "financial",
        "services",
        "securities",
        "bank",
        "banking",
        "asset",
        "wealth",
        "investment",
        "investments",
        "management",
        "insurance",
        "trust",
        "technologies",
        "technology",
        "tech",
        "solutions",
        "systems",
        "digital",
        "labs",
        "lab",
        "studios",
        "studio",
        "cloud",
        "ventures",
        "partners",
        "consulting",
        "advisory",
    }
)
_GENERIC_COMPANY_ROOTS = frozenset(
    {
        "ai",
        "american",
        "canadian",
        "first",
        "general",
        "global",
        "national",
        "new",
        "north",
        "pacific",
        "royal",
        "united",
    }
)


def location_city_key(location: str | None) -> str:
    """Normalize the primary city token so 'Toronto, ON, CA' and 'Toronto, ON' align but cities stay separate."""
    norm = normalize_text(location)
    if not norm:
        return ""
    city = norm.split(",")[0].strip()
    if city.startswith("greater ") and city.endswith(" area"):
        city = city.removeprefix("greater ").removesuffix(" area").strip()
    return city


def company_dedup_key(company: str | None) -> str:
    """Normalize company names so parent/division and legal-suffix variants share a dedup key."""
    cleaned = re.sub(r"[^a-z0-9\s]+", " ", strip_accents(normalize_text(company)))
    tokens = cleaned.split()
    if not tokens:
        return ""
    if len(tokens) > 1 and tokens[0] == "the":
        tokens = tokens[1:]
    stripped = list(tokens)
    while len(stripped) > 1 and stripped[-1] in _COMPANY_SUFFIX_TOKENS:
        candidate = stripped[:-1]
        if len(candidate) == 1 and candidate[0] in _GENERIC_COMPANY_ROOTS:
            break
        stripped = candidate
    return " ".join(stripped)


def title_dedup_key(title: str | None) -> str:
    """Normalize job titles so punctuation variants align without merging distinct roles."""
    return " ".join(re.sub(r"[^a-z0-9\s]+", " ", strip_accents(normalize_text(title))).split())


def job_fingerprint(*, company: str | None, title: str | None, location: str | None) -> tuple[str, str, str]:
    """Deterministic `(company, title, city)` duplicate-matching fingerprint for a vacancy."""
    return (company_dedup_key(company), title_dedup_key(title), location_city_key(location))


def is_placeholder_option(value: str | None) -> bool:
    """Return True when a select/dropdown display value is an unselected placeholder."""
    norm = " ".join(re.sub(r"[^a-z0-9\s]+", " ", strip_accents(str(value or "")).casefold()).split())
    return not norm or norm in _PLACEHOLDER_OPTION_VALUES or norm.startswith(_PLACEHOLDER_OPTION_PREFIXES)


def match_option_index(options: Sequence[str], targets: Sequence[str]) -> int | None:
    """Return the index of the best option matching `targets` (exact match first, then len>=3 substring)."""
    if not options or not targets:
        return None
    norm_options = [normalize_text(strip_accents(opt)) for opt in options]
    norm_targets = [t for t in (normalize_text(strip_accents(cand)) for cand in targets) if t]
    for target in norm_targets:
        for idx, opt in enumerate(norm_options):
            if opt == target:
                return idx
    for target in norm_targets:
        if len(target) < 3:
            continue
        for idx, opt in enumerate(norm_options):
            if opt and (opt.startswith(target) or target in opt):
                return idx
    return None


_NOT_LISTED_FALLBACK_TARGETS = (
    "Other",
    "Not listed",
    "Other / Not listed",
    "Not listed above",
)
_COMP_TOKEN_RE = re.compile(r"\$?\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*([kKmMbB])?")
_COMP_UNDER_RE = re.compile(r"\b(?:under|below|less\s+than|up\s+to)\b|<=|<", re.IGNORECASE)
_COMP_OVER_RE = re.compile(
    r"\+|(?:\b(?:over|above|more\s+than|greater\s+than|and\s+above|or\s+more)\b)|>=|>",
    re.IGNORECASE,
)


def resolve_option_with_fallback(
    options: Sequence[str],
    targets: Sequence[str],
    *,
    allow_not_listed_fallback: bool = False,
) -> str | None:
    """Resolve the best non-placeholder option from `options`, optionally falling back to 'Other'/'Not listed'."""
    valid_options = [opt for opt in options if not is_placeholder_option(opt)]
    if not valid_options:
        return None
    idx = match_option_index(valid_options, targets)
    if idx is not None:
        return valid_options[idx]
    if allow_not_listed_fallback:
        fb_idx = match_option_index(valid_options, _NOT_LISTED_FALLBACK_TARGETS)
        if fb_idx is not None:
            return valid_options[fb_idx]
    return None


def _parse_bracket_amount(raw_num: str, suffix: str | None) -> float | None:
    val = float(raw_num.replace(",", ""))
    if suffix:
        s = suffix.casefold()
        if s == "k":
            val *= 1_000.0
        elif s in {"m", "b"}:
            return None
    return val


def match_compensation_bracket(options: Sequence[str], amount: float | int) -> str | None:
    """Select the dropdown compensation bracket containing `amount` (returns None if none match)."""
    target = float(amount)
    bounded_match: str | None = None
    open_match: str | None = None

    for opt in options:
        if is_placeholder_option(opt):
            continue
        parsed_nums: list[float] = []
        for match in _COMP_TOKEN_RE.finditer(opt):
            val = _parse_bracket_amount(match.group(1), match.group(2))
            if val is not None:
                parsed_nums.append(val)
        if not parsed_nums:
            continue

        if len(parsed_nums) >= 2:
            low, high = min(parsed_nums[0], parsed_nums[1]), max(parsed_nums[0], parsed_nums[1])
            if low <= target <= high:
                if bounded_match is None:
                    bounded_match = opt
        else:
            bound = parsed_nums[0]
            if _COMP_UNDER_RE.search(opt) and target <= bound:
                if open_match is None:
                    open_match = opt
            elif _COMP_OVER_RE.search(opt) and target >= bound:
                if open_match is None:
                    open_match = opt
            elif abs(target - bound) < 1e-6:
                if bounded_match is None:
                    bounded_match = opt

    return bounded_match or open_match


_COMP_NON_PAY_CONTEXT_RE = re.compile(
    r"\b(?:revenue|arr|valuation|funding|series\s+[a-e]|market\s+cap|budget|aum|assets\s+under|"
    r"stipend|signing\s+bonus|sign[- ]on\s+bonus|relocation|tuition|401\s*\(?k\)?|employees?|users?|customers?)\b",
    re.IGNORECASE,
)
_COMP_HOURLY_RE = re.compile(r"(?:/\s*h(?:ou)?r\b|\bper\s+hour\b|\bhourly\b|\ban\s+hour\b)", re.IGNORECASE)
_COMP_MONTHLY_RE = re.compile(r"(?:/\s*mo(?:nth)?\b|\bper\s+month\b|\bmonthly\b|\ba\s+month\b)", re.IGNORECASE)
_COMP_YEARLY_RE = re.compile(
    r"(?:/\s*y(?:ea)?r\b|\bper\s+year\b|\byearly\b|\bannually\b|\bannual\b|\bper\s+annum\b|\bp\.?a\.?\b)",
    re.IGNORECASE,
)
_COMP_PAY_LABEL_RE = re.compile(
    r"\b(?:salary|compensation|pay(?:\s+range|\s+band|\s+rate)?|base\s+pay|wage|remuneration|ote|up\s+to)\b",
    re.IGNORECASE,
)
_COMP_RANGE_RE = re.compile(
    r"(?:(?P<curr1>CAD|USD|CA\$|US\$|C\$)\s*)?"
    r"(?P<sym1>\$)?\s*"
    r"(?P<low>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?P<low_s>[kKmMbB])?"
    r"\s*(?:-|–|—|\bto\b)\s*"
    r"(?:(?P<curr2>CAD|USD|CA\$|US\$|C\$)\s*)?"
    r"(?P<sym2>\$)?\s*"
    r"(?P<high>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?P<high_s>[kKmMbB])?"
    r"(?:\s*(?P<curr3>CAD|USD|CDN))?"
    r"(?:\s*(?P<unit>(?:/\s*(?:hr|hour|mo|month|yr|year)\b|\b(?:per\s+(?:hour|month|year|annum)|hourly|monthly|yearly|annually)\b)))?",
    re.IGNORECASE,
)
_COMP_SINGLE_RE = re.compile(
    r"(?:(?P<curr1>CAD|USD|CA\$|US\$|C\$)\s*)?"
    r"(?P<sym>\$)\s*"
    r"(?P<amt>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?P<amt_s>[kKmMbB])?"
    r"(?:\s*(?P<curr2>CAD|USD|CDN))?"
    r"(?:\s*(?P<unit>(?:/\s*(?:hr|hour|mo|month|yr|year)\b|\b(?:per\s+(?:hour|month|year|annum)|hourly|monthly|yearly|annually)\b)))?",
    re.IGNORECASE,
)


def _detect_currency(tokens: Sequence[str | None], window: str) -> Literal["CAD", "USD"] | None:
    joined = " ".join(t for t in tokens if t).upper()
    if any(tok in joined for tok in ("CAD", "CA$", "C$", "CDN")):
        return "CAD"
    if any(tok in joined for tok in ("USD", "US$")):
        return "USD"
    if re.search(r"\b(?:CAD|CDN)\b|CA\$", window, re.IGNORECASE):
        return "CAD"
    if re.search(r"\bUSD\b|US\$", window, re.IGNORECASE):
        return "USD"
    return None


def _detect_interval(
    unit: str | None,
    window: str,
    low: float,
    high: float,
) -> Literal["hourly", "monthly", "yearly"] | None:
    probe = f"{unit or ''} {window}"
    if _COMP_HOURLY_RE.search(probe):
        return "hourly"
    if _COMP_MONTHLY_RE.search(probe):
        return "monthly"
    if _COMP_YEARLY_RE.search(probe):
        return "yearly"
    if 15_000.0 <= low and high <= 1_500_000.0:
        return "yearly"
    return None


def _valid_compensation_bounds(low: float, high: float, interval: str | None) -> bool:
    if low <= 0 or high <= 0 or low > high:
        return False
    if interval == "hourly":
        return 10.0 <= low and high <= 1_000.0
    if interval == "monthly":
        return 1_000.0 <= low and high <= 100_000.0
    if interval == "yearly":
        return 15_000.0 <= low and high <= 2_000_000.0
    return False


def extract_compensation_spread(text: str) -> Any:
    """Extract a Compensation range (or single figure with pay context) from JD text, rejecting non-pay numbers."""
    from domain.job import Compensation

    if not text or not text.strip():
        return None

    for match in _COMP_RANGE_RE.finditer(text):
        low_s = match.group("low_s")
        high_s = match.group("high_s")
        if (low_s and low_s.casefold() in {"m", "b"}) or (high_s and high_s.casefold() in {"m", "b"}):
            continue
        has_money_marker = bool(
            match.group("sym1")
            or match.group("sym2")
            or match.group("curr1")
            or match.group("curr2")
            or match.group("curr3")
        )
        if not has_money_marker:
            continue
        low = _parse_bracket_amount(match.group("low"), low_s)
        high = _parse_bracket_amount(match.group("high"), high_s)
        if low is None or high is None:
            continue
        if high_s and high_s.casefold() == "k" and not low_s and low < 1_000.0:
            low *= 1_000.0
        start = max(0, match.start() - 60)
        end = min(len(text), match.end() + 60)
        window = text[start:end]
        if _COMP_NON_PAY_CONTEXT_RE.search(window) and not _COMP_PAY_LABEL_RE.search(window):
            continue
        interval = _detect_interval(match.group("unit"), window, low, high)
        if not _valid_compensation_bounds(low, high, interval):
            continue
        currency = _detect_currency(
            (match.group("curr1"), match.group("curr2"), match.group("curr3")),
            window,
        )
        return Compensation(minimum=low, maximum=high, currency=currency, interval=interval)

    for match in _COMP_SINGLE_RE.finditer(text):
        amt_s = match.group("amt_s")
        if amt_s and amt_s.casefold() in {"m", "b"}:
            continue
        amt = _parse_bracket_amount(match.group("amt"), amt_s)
        if amt is None:
            continue
        start = max(0, match.start() - 60)
        end = min(len(text), match.end() + 60)
        window = text[start:end]
        if _COMP_NON_PAY_CONTEXT_RE.search(window):
            continue
        if not (match.group("unit") or _COMP_PAY_LABEL_RE.search(window)):
            continue
        interval = _detect_interval(match.group("unit"), window, amt, amt)
        if not _valid_compensation_bounds(amt, amt, interval):
            continue
        currency = _detect_currency((match.group("curr1"), match.group("curr2")), window)
        return Compensation(minimum=amt, maximum=amt, currency=currency, interval=interval)

    return None


def country_aliases(country_code: str | None) -> tuple[str, ...]:
    """Return full country name first (for ATS dropdowns), followed by common codes/synonyms."""
    code = str(country_code or "").strip().upper()
    if code == "CA":
        return ("Canada", "CA", "CAN")
    if code == "US":
        return ("United States", "United States of America", "US", "USA")
    if len(code) == 2:
        country = pycountry.countries.get(alpha_2=code)
        if country is not None:
            return (country.name, code)
    return (code,) if code else ()


def subdivision_aliases(subdivision: str | None, country_code: str | None = None) -> tuple[str, ...]:
    """Return full province/state name first (for ATS dropdowns), followed by postal code and ASCII variant."""
    raw = str(subdivision or "").strip()
    if not raw:
        return ()

    code = raw.upper()
    countries = (country_code.strip().upper(),) if country_code and country_code.strip() else ("CA", "US")
    if len(code) == 2:
        for cc in countries:
            sub = pycountry.subdivisions.get(code=f"{cc}-{code}")
            if sub is not None:
                plain = strip_accents(sub.name)
                ordered: list[str] = [plain]
                if sub.name not in ordered:
                    ordered.append(sub.name)
                ordered.append(code)
                return tuple(ordered)

    plain_raw = strip_accents(raw)
    return (plain_raw, raw) if plain_raw != raw else (raw,)


def canonical_site_key(url: str) -> str:
    """Normalize an ATS job/login URL into a stable tenant key for credential storage."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    host = parsed.netloc.casefold().split("@")[-1].split(":")[0]
    if not host:
        return ""
    if host in _SHARED_ATS_HOSTS:
        parts = [seg for seg in parsed.path.split("/") if seg]
        if parts:
            return f"{host}/{parts[0].casefold()}"
    return host


def detect_email_provider(email: str | None) -> EmailProvider:
    """Map a candidate email address to `'gmail'`, `'icloud'`, or `'unsupported'`."""
    raw = str(email or "").strip()
    if not raw or "@" not in raw:
        return "unsupported"
    if "<" in raw and ">" in raw:
        _, raw = parseaddr(raw)
        raw = raw.strip()
    if raw.count("@") != 1:
        return "unsupported"
    local, domain = raw.split("@", 1)
    if not local.strip() or any(ch.isspace() for ch in raw):
        return "unsupported"
    host = domain.casefold()
    if host in _GMAIL_DOMAINS:
        return "gmail"
    if host in _ICLOUD_DOMAINS:
        return "icloud"
    return "unsupported"


def _strip_html_for_text(value: str) -> str:
    """Remove `<style>`, `<script>`, comments, and HTML markup while keeping readable line breaks."""
    without_hidden = _STYLE_SCRIPT_COMMENT_RE.sub(" ", value)
    with_breaks = _BLOCK_TAG_RE.sub("\n", without_hidden)
    return _HTML_TAG_RE.sub(" ", with_breaks)


def _unescape_url_entities(raw_url: str) -> str:
    """Decode semicolon-terminated HTML entities without corrupting `&reg=`/`&copy=` query keys."""
    decoded = _SEMICOLON_HTML_ENTITY_RE.sub(lambda m: html.unescape(m.group(0)), raw_url.strip())
    return _URL_SPLIT_RE.split(decoded, maxsplit=1)[0]


def _is_aligned_verification_host(url_host: str, site_host: str) -> bool:
    """Verify that an email confirmation URL host belongs to the target ATS tenant or root domain."""
    if not url_host:
        return False
    if not site_host:
        return True
    if url_host == site_host or url_host.endswith(f".{site_host}"):
        return True

    site_parts = site_host.split(".")
    if len(site_parts) >= 2:
        site_root = ".".join(site_parts[-2:])
        if url_host == site_root or url_host.endswith(f".{site_root}"):
            return True

    workday_roots = (".myworkdayjobs.com", ".myworkday.com", ".myworkdaysite.com")
    if any(site_host.endswith(r) for r in workday_roots) and any(url_host.endswith(r) for r in workday_roots):
        return True
    return False


def extract_verification_details(
    subject: str,
    body: str,
    *,
    site_key: str = "",
) -> tuple[str | None, str | None]:
    """Extract `(verification_code, https_verification_url)` from a confirmation email subject/body."""
    raw_body = body or ""
    visible_html = _STYLE_SCRIPT_COMMENT_RE.sub(" ", raw_body)
    raw_plain_body = _strip_html_for_text(visible_html)

    unescaped_subject = html.unescape(subject or "")
    plain_body = html.unescape(raw_plain_body)
    combined = f"{unescaped_subject}\n{plain_body}"

    code: str | None = None
    for match in _CODE_CONTEXT_RE.finditer(combined):
        candidate = match.group(1).strip()
        if any(ch.isdigit() for ch in candidate):
            code = candidate
            break
    if code is None:
        digit_match = _STANDALONE_DIGITS_RE.search(plain_body)
        if digit_match:
            code = digit_match.group(1)

    candidates: list[tuple[str, str]] = []
    for match in _ANCHOR_RE.finditer(visible_html):
        href = match.group(1) or match.group(2) or match.group(3) or ""
        cleaned_href = _unescape_url_entities(href)
        anchor_text = html.unescape(" ".join(_strip_html_for_text(match.group(4)).split()))
        if cleaned_href:
            candidates.append((cleaned_href, anchor_text))
    for raw_url in _URL_RE.findall(raw_plain_body):
        cleaned_url = _unescape_url_entities(raw_url)
        if cleaned_url:
            candidates.append((cleaned_url, ""))

    site_host = site_key.split("/")[0].casefold().split(":")[0]
    best_url: str | None = None
    best_score = 0

    for raw_url, anchor_text in candidates:
        cleaned = raw_url.strip().rstrip(".,;:!?)")
        if not cleaned or _URL_IGNORE_RE.search(cleaned):
            continue
        if anchor_text and _URL_IGNORE_RE.search(anchor_text):
            continue
        parsed = urlsplit(cleaned)
        if parsed.scheme.casefold() != "https":
            continue
        url_matches_verify = bool(_URL_VERIFY_RE.search(cleaned))
        anchor_matches_verify = bool(anchor_text and _ANCHOR_VERIFY_RE.search(anchor_text))
        if not (url_matches_verify or anchor_matches_verify):
            continue
        url_host = (parsed.hostname or "").casefold()
        if not _is_aligned_verification_host(url_host, site_host):
            continue

        score = 8 + (5 if url_matches_verify else 0)
        if site_host and url_host == site_host:
            score += 10
        elif site_host:
            score += 5
        if score > best_score:
            best_score = score
            best_url = cleaned

    return code, best_url
