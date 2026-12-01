"""Independent publication boundary: a single-region catalog cannot satisfy a multi-region goal."""

import re
import unicodedata
from .providers import AgentError
from .catalog import REGIONS


def check_scope(request):
    clean = "".join(
        c
        for c in unicodedata.normalize("NFKD", request.casefold()).replace("đ", "d")
        if not unicodedata.combining(c)
    )
    explicit_multi = re.search(
        r"\b(?:multi[ -]region|inter[ -]region|da vung|[2-9]\s+vpcs?\s+per\s+region)\b",
        clean,
    )
    # A line listing multiple regional destinations is a requirement, not a missing
    # region. Follow-up change directives may mention an old and a new region on
    # different lines and must remain compatible with ordinary region changes.
    multiple_destinations = any(
        len(
            {
                code
                for code, name in REGIONS.items()
                if code in line
                or re.search(r"\b" + re.escape(name.casefold()) + r"\b", line)
            }
        )
        > 1
        for line in clean.splitlines()
        if "latest explicit change" not in line
    )
    if explicit_multi or multiple_destinations:
        raise AgentError(
            "UNSUPPORTED_SCOPE",
            "The current generator is single-region. Multi-region/VPC requirements were kept; "
            "no smaller template was generated as a substitute. Continue design planning or explicitly start a separate supported task.",
        )
