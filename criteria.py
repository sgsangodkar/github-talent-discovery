"""Load/save the editable criteria (config/filters.yaml)."""
from pathlib import Path
import copy
import yaml

ROOT = Path(__file__).resolve().parent
FILTERS_PATH = ROOT / "config" / "filters.yaml"

# Human-readable details shown in the UI for each hard filter.
HARD_FILTER_INFO = {
    "min_followers": ("Minimum followers", "int",
                      "Account must have at least this many followers."),
    "min_public_repos": ("Minimum public repos", "int",
                         "Account must own at least this many public repositories."),
    "account_created_before": ("Account created before", "date",
                               "GitHub account creation date must be earlier than this (YYYY-MM-DD)."),
    "active_within_days": ("Active within (days)", "int",
                           "At least one owned, non-archived, non-fork repo was pushed to within this many days."),
    "location_terms": ("Location contains any of", "list",
                       "Self-reported profile location must contain one of these words (comma-separated)."),
    "exclude_forks_for_evidence": ("Ignore forks as evidence", "bool",
                                   "Forked and archived repos don't count for skills or recent activity."),
}


def load_criteria(path: Path = FILTERS_PATH) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_criteria(criteria: dict, path: Path = FILTERS_PATH) -> None:
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(criteria, f, sort_keys=False, allow_unicode=True)


def default_criteria() -> dict:
    return copy.deepcopy(load_criteria())


def hard(criteria: dict, key: str):
    """Return (enabled, value) for a hard filter."""
    item = criteria["hard_filters"][key]
    return bool(item.get("enabled", True)), item.get("value")
