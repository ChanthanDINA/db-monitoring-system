"""Strip literals from SQL before it is stored. Errs on the side of removing too much."""
import re

MAX_LENGTH = 4000

# One alternation scanned left to right, so a quote inside a comment (or the
# reverse) cannot desynchronise the match. Unterminated strings - engines
# truncate long statements - are masked through to the end of the text.
_SCAN = re.compile(
    r"""
      (?P<comment>--[^\n]*|/\*.*?(?:\*/|\Z))
    | (?P<dollar>\$(?P<tag>[A-Za-z_]\w*|)\$.*?(?:\$(?P=tag)\$|\Z))
    | (?P<string>(?:\b[NnEeXxBb])?'(?:[^'\\]|\\.|'')*(?:'|\Z))
    | (?P<dquote>"(?:[^"\\]|\\.|"")*(?:"|\Z))
    | (?P<number>(?<![\w$@:.])(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?!\w))
    """,
    re.VERBOSE | re.DOTALL,
)
# Oracle and others accept unquoted or double-quoted passwords.
_PASSWORD = re.compile(
    r"""\b(identified\s+by\s+(?:values\s+)?|password\s*=?\s*)("[^"]*(?:"|\Z)|'[^']*(?:'|\Z)|[^\s;,)]+)""",
    re.IGNORECASE,
)


def mask_sql(text: str | None, engine: str) -> str:
    if not text:
        return ""
    text = text.replace("\0", " ")  # legal in some engines, unstorable in PostgreSQL text

    def replace(match: re.Match) -> str:
        if match["comment"]:
            return " "
        # Double quotes delimit identifiers everywhere except MySQL.
        if match["dquote"] and engine != "MYSQL":
            return match[0]
        return "?"

    text = _PASSWORD.sub(lambda m: m[1] + "?", text)
    text = _SCAN.sub(replace, text)
    return re.sub(r"\s+", " ", text).strip()[:MAX_LENGTH]
