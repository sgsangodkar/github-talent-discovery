"""Location matching for free-text GitHub locations ("Miami, FL", "Austin Texas", "Bay Area, CA").

If the wanted terms name the United States, a profile that names a US state also counts. Full state names
match as whole words. Two-letter codes match only after a comma ("Miami, FL"), because bare codes such as
IN, OR, ME or OK are ordinary words."""
import re

from .scoring import find_terms

US_NAMES = {"united states", "united states of america", "usa", "us", "u.s.", "u.s.a.", "america"}

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
STATE_NAMES = list(STATES.values()) + ["Puerto Rico"]
_CODE_RE = re.compile(r",\s*(" + "|".join(STATES) + r")\b(?!\w)")      # case-sensitive on purpose


_US_CAPS = re.compile(r"(?<![A-Za-z])U\.?S\.?(?![A-Za-z])")           # US, U.S. (not "us", "bUS")


def wants_us(terms) -> bool:
    return any(str(t).strip().lower() in US_NAMES for t in (terms or []))


def us_state_hit(loc: str) -> str:
    """Return the state matched in a location string, or ''."""
    hit = find_terms(loc, STATE_NAMES)
    if hit:
        return hit[0]
    m = _CODE_RE.search(loc or "")
    return STATES[m.group(1)] if m else ""


def match_location(loc: str, terms, expand_us_states: bool = True) -> str:
    """Why the location matches the wanted terms ('' if it does not)."""
    loc = loc or ""
    terms = list(terms or [])
    us = wants_us(terms)
    # The word "us" is only the country when written in capitals ("Join us online" is not a location).
    plain = [t for t in terms if str(t).strip().lower() != "us"]
    hit = find_terms(loc, plain)
    if hit:
        return hit[0]
    if us:
        if _US_CAPS.search(loc):
            return "US"
        hit = find_terms(loc, sorted(US_NAMES - {"us"}))      # any spelling of the country counts
        if hit:
            return hit[0]
        if expand_us_states:
            return us_state_hit(loc)
    return ""
