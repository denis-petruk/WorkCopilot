"""Whether a line of prose names a catalog skill.

A catalog name matches as a whole phrase. Short names that are also ordinary English words carry
their own rule, so "go above and beyond" is not the Go language and "the rest of the team" is not REST.
"""

from __future__ import annotations

import re
from functools import cache

from job_automation.skills.domain.models import normalize_skill_name
from job_automation.skills.domain.seed import SEED_SKILLS

# A list neighbour: the end of a list item, or "and"/"or" before the next one.
_ITEM = r"(?=\s*(?:[,;/)]|\.(?:\s|$)|$|(?:and|or)\b))"
_IN = r"(?:(?<=\bin )|(?<=\bwith )|(?<=\busing )|(?<=\bof ))"

# Case-sensitive unless the rule says (?i).
_RULES: dict[str, str] = {
    "go": rf"\bGolang\b|(?<![\w-])Go(?![\w-])(?:{_ITEM}|(?=\s+(?:programming|language|services|developer|code)\b))"
    rf"|{_IN}Go(?![\w-])(?!\s+(?:to|beyond|above|the|for)\b)",
    "r": rf"(?<![\w.&/'-])R(?![\w&'-])(?:(?=\s*(?:[,;/]|\)))|(?=\s+(?:programming|language)\b)"
    rf"|(?=\s+(?:and|or)\s+(?:Python|SQL|SAS|Julia|MATLAB)\b))|(?:Python|SQL|SAS)\s*(?:,|/|or|and)\s*R(?![\w&'-])"
    rf"|{_IN}R(?![\w&'/-])",
    "c": r"(?<![\w.&/'+#-])C(?=\s*(?:/\s*C\+\+|,\s*C(?:\+\+|#)|(?:and|or)\s+C(?:\+\+|#))|\s+(?:programming|language)\b)"
    r"|C\+\+\s*(?:,|/|and|or)\s*C(?![\w+#-])|(?:(?<=\bin )|(?<=\bwith ))C(?=$|[.,;)]\s|[.,;)]$)",
    "spark": r"(?<![\w-])Spark(?![\w-])(?!\s+(?:joy|innovation|creativity|change|curiosity|conversations?|new|the|a|"
    r"your|interest|ideas)\b)",
    "swift": r"(?<![\w-])Swift(?![\w-])(?!\s+(?:resolution|action|response|pace|and decisive|decisions?|follow)\b)",
    "express": rf"(?<![\w-])Express\.?js\b|(?:(?<=, )|(?<=/)|(?<=Node )|(?<=Node\.js and ))Express(?![\w-]){_ITEM}",
    "rest": r"\bREST(?![\w-])|\b[Rr][Ee][Ss][Tt]ful\b|\b(?i:rest apis?)\b",
    "excel": rf"\b(?:MS|Microsoft) Excel\b|(?<![\w-])Excel(?![\w-])(?!\s+(?:at|in)\b)"
    rf"(?:{_ITEM}|(?=\s+(?:skills?|spreadsheets?|formulas|pivot|macros|models?)\b)|(?<=\bin Excel)|(?<=\bwith Excel))",
    "lean": rf"\bLean(?=\s+(?:Six Sigma|methodolog|manufacturing|principles|process|management|practices)\w*)"
    rf"|(?:(?<=, )|(?<=/))Lean(?![\w-]){_ITEM}",
    "spring": r"(?<![\w-])Spring(?![\w-])(?!\s*(?:\d|semester|term|cohort|intern))(?<!this Spring)(?<!the Spring)",
    "react": r"(?<![\w-])React(?![\w-])(?!\s+(?:to|quickly|fast)\b)",
    "node": r"(?<![\w-])Node(?=\s*(?:[,;/)]|$|and\b|or\b))|\bNode\.?js\b",
    "rag": r"(?<![\w.-])RAG(?![\w])",
    "helm": r"(?<![\w-])Helm(?![\w-])",
    "ray": r"(?<![\w-])Ray(?=\s*(?:[,;/)]|$|Serve\b|Train\b))",
    "rails": r"(?<![\w-])Rails(?![\w-])",
    "rust": r"(?<![\w-])Rust(?![\w-])",
    "julia": r"(?:(?<=, )|(?<=/))Julia(?![\w-])|(?<![\w-])Julia(?=\s*(?:[,/]|programming\b))",
    "dart": r"(?<![\w-])Dart(?![\w-])",
    "hive": r"(?<![\w-])Hive(?![\w-])",
    "cursor": r"(?<![\w-])Cursor(?![\w-])",
    "sketch": r"(?:(?<=, )|(?<=/))Sketch(?![\w-])|(?<![\w-])Sketch(?=\s*(?:,|/|and Figma\b|or Figma\b))",
    "jest": r"(?<![\w-])Jest(?![\w-])",
    "safe": r"(?<![\w-])SAFe(?![\w-])",
    "sem": r"(?<![\w-])SEM(?![\w-])",
    "sap": r"(?<![\w-])SAP(?![\w-])",
    "cro": r"(?<![\w-])CRO(?![\w-])",
    "s3": r"(?<![\w-])S3(?![\w-])",
    "ios": r"(?<![\w-])iOS(?![\w-])",
    "net": r"(?<![\w-])\.(?i:net)\b|\b(?i:dotnet)\b",
}


@cache
def _catalog_names() -> frozenset[str]:
    return frozenset(normalize_skill_name(n) for s in SEED_SKILLS for n in (s.canonical_name, *s.aliases))


@cache
def mention_pattern(name: str) -> re.Pattern[str] | None:
    """The pattern for a catalog name or alias; None for a name the catalog does not know."""
    key = normalize_skill_name(name)
    if key in _RULES:
        return re.compile(_RULES[key], re.MULTILINE)
    if key not in _catalog_names():
        return None
    body = r"[\s-]+".join(re.escape(part) for part in re.split(r"[\s-]+", key))
    body = body.replace("/", r"\s*/\s*")
    if len(key) > 3 and key[-1].isalpha():
        if key[-1] != "s":
            body += "s?"
        elif " " in key and key[-2] != "s":
            body += "?"  # "vector databases" also names "a vector database"
    # "Java" must not match inside "JavaScript", "C++" or "node.js"; a sentence-final dot is fine.
    return re.compile(rf"(?<![\w+#.&]){body}(?![\w+#&]|\.\w)", re.IGNORECASE)
