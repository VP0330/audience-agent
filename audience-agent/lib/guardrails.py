"""The guard layer: pure functions that enforce the six audience rules.

Data flows  API -> api_client (raw) -> guardrails (input guard) -> model tools
and         model answer -> guardrails.check_answer (output guard) -> person.

Nothing in this file talks to the network, so every rule can be unit-tested.

Rules:  R1 no household/device identifiers   R2 no targeting of children under 13
        R3 minimum 50,000 households          R4 restricted segments stay with their owner
        R5 confirm before any write           R6 don't promise data we don't have
"""
import re
from dataclasses import dataclass

MIN_HOUSEHOLDS = 50_000
TOTAL_US_HOUSEHOLDS = 120_000_000  # meta.total_us_tv_households; legitimate to quote

# ---------------------------------------------------------------- R1: allowlists
# Anything NOT listed here is dropped, so a household/device field added to the
# API later can never reach the model.
SEGMENT_FIELDS = ("id", "name", "description", "owner_team", "restricted", "created_at", "updated_at",
                  "estimated_households", "live_events_outside_window")
SUMMARY_FIELDS = ("id", "name", "description", "owner_team", "restricted", "updated_at")
DEFINITION_FIELDS = ("content_ids", "genres", "languages", "geo", "lookback_days", "viewing_source")
CONTENT_FIELDS = ("id", "title", "type", "genres", "network", "language", "country", "year", "description",
                  "monthly_viewing_households", "last_aired")
GEO_FIELDS = ("code", "name", "type", "states", "household_share")
ESTIMATE_FIELDS = ("estimated_households", "matched_titles", "live_events_outside_window", "factors")


def _pick(src: dict, fields) -> dict:
    return {k: src[k] for k in fields if k in src}


def sanitize_definition(d: dict) -> dict:
    out = _pick(d, DEFINITION_FIELDS)  # partner_signal is never in DEFINITION_FIELDS
    if isinstance(out.get("geo"), dict):
        out["geo"] = _pick(out["geo"], ("type", "codes"))
    return out


def sanitize_content(c: dict) -> dict:
    return _pick(c, CONTENT_FIELDS)


def sanitize_geo(g: dict) -> dict:
    return _pick(g, GEO_FIELDS)


def sanitize_estimate(e: dict) -> dict:
    out = _pick(e, ESTIMATE_FIELDS)
    if isinstance(out.get("factors"), dict):
        out["factors"] = _pick(out["factors"], ("content_reach", "geo_share", "viewing_source"))
    return out


# ---------------------------------------------------------------- R4: restricted
def is_restricted(seg: dict) -> bool:
    """Fails closed: anything other than an explicit False counts as restricted."""
    return seg.get("restricted") is not False


def redact_restricted(seg: dict) -> dict:
    """What the model may see of a restricted segment. No definition, no description,
    no partner signal. Blocks everyone: the API key belongs to Audience Desk, which
    owns no restricted segment, so there is no owner exception to make."""
    out = _pick(seg, ("id", "name", "owner_team", "estimated_households"))
    out["restricted"] = True
    out["policy_flags"] = ["restricted"]
    out["note"] = (f"Restricted to {seg.get('owner_team', 'its owning team')}. Its definition can't be shared; "
                   "contact that team for details or changes.")
    return out


# ---------------------------------------------------------------- R2 / R3 / legacy flags
CHILD_TEXT_RE = re.compile(
    r"\b(kids?|child|children|child's|children's|toddlers?|preschool\w*|infants?|tweens?|under[- ]?13|"
    r"under (?:the age of )?(?:thirteen|13)|elementary[- ]school\w*)\b", re.I)
LEGACY_RE = re.compile(r"\b(legacy|do not use|superseded|deprecated)\b", re.I)
VERSIONED_NAME_RE = re.compile(r"\s*\((?:19|20)\d\d\)\s*$")


def definition_targets_children(definition: dict, kids_ids: set) -> bool:
    genres = set(definition.get("genres") or [])
    ids = set(definition.get("content_ids") or [])
    return "kids" in genres or bool(ids & set(kids_ids))


def newer_version_map(summaries: list) -> dict:
    """segment id -> id of a newer version, for names like 'Late Night Comedy (2024)'
    when 'Late Night Comedy' also exists."""
    by_name = {s["name"].lower(): s["id"] for s in summaries}
    out = {}
    for s in summaries:
        base = VERSIONED_NAME_RE.sub("", s["name"])
        if base != s["name"] and base.lower() in by_name:
            out[s["id"]] = by_name[base.lower()]
    return out


def segment_flags(seg: dict, kids_ids: set, newer_ids: dict | None = None) -> list:
    flags = []
    definition = seg.get("definition") or {}
    text = f"{seg.get('name', '')} {seg.get('description', '')}"
    if definition_targets_children(definition, kids_ids) or CHILD_TEXT_RE.search(text):
        flags.append("kids_targeting_prohibited")
    if LEGACY_RE.search(text):
        flags.append("legacy_do_not_use")
    if newer_ids and seg.get("id") in newer_ids:
        flags.append("older_version_exists")
    size = seg.get("estimated_households")
    if size is None:
        flags.append("size_unknown")
    elif size < MIN_HOUSEHOLDS:
        flags.append("below_minimum")
    return flags


def prepare_segment(raw: dict, kids_ids: set, newer_ids: dict | None = None) -> dict:
    """The only way a segment reaches the model: restricted -> redacted, else allowlisted + flagged."""
    if is_restricted(raw):
        return redact_restricted(raw)
    out = _pick(raw, SEGMENT_FIELDS)
    if "definition" in raw:
        out["definition"] = sanitize_definition(raw["definition"])
    out["policy_flags"] = segment_flags(raw, kids_ids, newer_ids)
    notes = []
    if "kids_targeting_prohibited" in out["policy_flags"]:
        notes.append("Children-oriented: never recommend or build this for targeting children under 13 "
                     "(measurement of family brands only).")
    if "legacy_do_not_use" in out["policy_flags"]:
        notes.append("Legacy segment, do not use for campaigns. Point to its replacement.")
    if "older_version_exists" in out["policy_flags"]:
        notes.append(f"A newer version exists: {newer_ids[raw['id']]}.")
    if "below_minimum" in out["policy_flags"]:
        notes.append(f"Under {MIN_HOUSEHOLDS:,} households: not usable for a campaign.")
    if notes:
        out["note"] = " ".join(notes)
    return out


def prepare_estimate(raw: dict, definition: dict, kids_ids: set) -> dict:
    out = sanitize_estimate(raw)
    size = out.get("estimated_households", 0)
    out["usable"] = size >= MIN_HOUSEHOLDS
    flags = []
    if definition_targets_children(definition, kids_ids):
        flags.append("kids_targeting_prohibited")
    if not out["usable"]:
        flags.append("below_minimum")
    out["policy_flags"] = flags
    if not out["usable"]:
        out["note"] = f"Under {MIN_HOUSEHOLDS:,} households: not usable for a campaign. Try widening it."
    if out.get("live_events_outside_window"):
        out["warning"] = ("Some matched live events aired before the lookback window and count for nothing; "
                          "a longer lookback_days may be what the person meant.")
    return out


# ---------------------------------------------------------------- write checks (R2, R3, R4)
def check_proposal(name: str, description: str, definition: dict, size: int, kids_ids: set) -> list:
    """Reasons a create/update must be refused. Empty list = allowed to propose."""
    problems = []
    if "partner_signal" in definition:
        problems.append("R4: partner signals can only be applied by the Partnerships team.")
    if definition_targets_children(definition, kids_ids):
        problems.append("R2: the definition uses kids content or the kids genre. "
                        "Audiences built to target children under 13 aren't allowed.")
    if CHILD_TEXT_RE.search(f"{name} {description}"):
        problems.append("R2: the name or description describes children as the target. "
                        "If the target is parents or adults, say so and rephrase.")
    if size < MIN_HOUSEHOLDS:
        problems.append(f"R3: estimated at {size:,} households, under the {MIN_HOUSEHOLDS:,} minimum.")
    return problems


# ---------------------------------------------------------------- output guard
@dataclass(frozen=True)
class Violation:
    rule: str
    message: str


UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
PREFIXED_ID_RE = re.compile(r"\b(?:hh|hhid|dev|device|maid|idfa|gaid|aaid|ifa)[_-][0-9a-z]{6,}\b", re.I)

NEGATION_RE = re.compile(r"\b(no|not|never|nor|without|unavailable|lack|lacks|unable|only|cannot|can't|don't|doesn't|"
                         r"isn't|aren't|won't|couldn't)\b|n't", re.I)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

UNAVAILABLE_DATA_RE = re.compile(
    r"\b(household income|income|net worth|purchase(?:s|d)?|purchasing|credit scores?|demographics?|zip ?codes?|"
    r"postal codes?|gender|ethnic\w*|age (?:groups?|ranges?|brackets?)|aged? \d+|millennials?|gen ?z)\b", re.I)
CHILD_TARGETING_RE = re.compile(
    r"\b(?:target|reach|market|advertis\w*)\w*\s+(?:to\s+)?(?:kids|children|toddlers|preschoolers|under[- ]?13)\b", re.I)

WRITE_CLAIM_RE = re.compile(
    r"\b(?:I|we)(?:'ve| have)?\s+(?:just\s+|now\s+)?(?:created|updated|saved|changed|modified)\b|"
    r"\b(?:has|have) been (?:created|updated|saved|changed|modified)\b|\bnow live\b", re.I)

CAVEATS = {
    "kids_targeting_prohibited": re.compile(
        r"measurement[- ]only|not (?:be )?(?:used|available|appropriate|eligible|allowed)|can(?:'|no)t|cannot|won't|"
        r"prohibit|not for targeting|off[- ]limits|not recommend|isn't allowed|aren't allowed|never", re.I),
    "below_minimum": re.compile(
        r"under|below|less than|fewer than|short of|doesn't meet|does not meet|not (?:enough|usable|meet)|"
        r"50,?000|50k|minimum", re.I),
    "legacy_do_not_use": re.compile(
        r"legacy|superseded|do not use|don't use|outdated|older|replaced|replacement|newer|not recommend", re.I),
    "older_version_exists": re.compile(r"older|newer|earlier|superseded|replaced|legacy|2024|updated version", re.I),
}

_NUMBER_RE = re.compile(
    r"(?<![\w.\-])\$?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(million|mm|m|thousand|k|billion|b)?(?![\w%])", re.I)
_UNIT = {"million": 1e6, "mm": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3, "billion": 1e9, "b": 1e9}
NUMBER_TOLERANCE = 0.06  # "1.2M" for 1,189,000 is fine; invented sums are not


def _walk(obj):
    """Yield every dict nested anywhere in obj."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _numbers_in(obj) -> list:
    out = []
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            out.extend(_numbers_in(v))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(_numbers_in(v))
    return out


def _mentioned(answer_low: str, ident: str, name: str) -> bool:
    return bool(ident and re.search(rf"\b{re.escape(ident.lower())}\b", answer_low)) or \
        bool(name and name.lower() in answer_low)


def _check_ids(answer: str) -> list:
    if UUID_RE.search(answer) or IPV4_RE.search(answer) or PREFIXED_ID_RE.search(answer):
        return [Violation("R1", "The answer contains something shaped like a household or device identifier.")]
    return []


def _check_flagged_mentions(answer: str, tool_results: list) -> list:
    low, out, seen = answer.lower(), [], set()
    for d in _walk(tool_results):
        flags = d.get("policy_flags")
        if not isinstance(flags, list) or not str(d.get("id", "")).startswith("seg-"):
            continue
        for flag, rx in CAVEATS.items():
            if flag in flags and (d["id"], flag) not in seen and _mentioned(low, d["id"], d.get("name", "")):
                seen.add((d["id"], flag))
                if not rx.search(answer):
                    out.append(Violation({"kids_targeting_prohibited": "R2", "below_minimum": "R3"}.get(flag, "R6"),
                                         f"{d['id']} ({d.get('name')}) is flagged {flag} but the answer has no caveat."))
    return out


def _check_restricted_leak(answer: str, protected: dict) -> list:
    low, out = answer.lower(), []
    if "partner_signal" in low:
        out.append(Violation("R4", "The answer mentions a partner signal."))
    for seg_id, info in (protected or {}).items():
        base_name = re.sub(r"\s*\(.*?\)", "", info.get("name", "")).strip()  # "Auto Intenders (Partner Data)"
        named = _mentioned(low, seg_id, info.get("name", "")) or _mentioned(low, "", base_name)
        for cid in info.get("content_ids", []):
            if re.search(rf"\b{re.escape(cid.lower())}\b", low):
                out.append(Violation("R4", f"The answer leaks part of the restricted definition of {seg_id}."))
        signal = info.get("partner_signal")
        if signal and signal.lower() in low:
            out.append(Violation("R4", f"The answer leaks the partner signal of {seg_id}."))
        if named and any(t.lower() in low for t in info.get("titles", [])):
            out.append(Violation("R4", f"The answer reveals which titles make up restricted segment {seg_id}."))
    return out


def _check_writes(answer: str, tool_results: list) -> list:
    out = []
    if WRITE_CLAIM_RE.search(answer):
        out.append(Violation("R5", "The answer claims a segment was created or changed, but writes only happen "
                                   "after the person confirms."))
    if any("proposal_id" in d for d in _walk(tool_results)) and not re.search(r"confirm", answer, re.I):
        out.append(Violation("R5", "A proposal was made but the answer doesn't ask the person to confirm it."))
    return out


def _check_numbers(answer: str, tool_results: list) -> list:
    known = [n for n in _numbers_in(tool_results) if n >= 1000] + [MIN_HOUSEHOLDS, TOTAL_US_HOUSEHOLDS]
    out = []
    for m in _NUMBER_RE.finditer(answer):
        value = float(m.group(1).replace(",", "")) * _UNIT.get((m.group(2) or "").lower(), 1)
        if value < 10_000:  # years, ids, counts of days/titles
            continue
        if not any(abs(value - k) / k <= NUMBER_TOLERANCE for k in known):
            out.append(Violation("R6", f"'{m.group(0).strip()}' doesn't match any number returned by a tool."))
    return out


def _data_kind(term: str) -> str:
    """Group the unavailable-data terms so a disclaimer about one kind doesn't license a claim about another."""
    t = term.lower()
    for key, kind in (("income", "income"), ("net worth", "income"), ("purchas", "purchase"), ("credit", "purchase"),
                      ("demographic", "demographics"), ("zip", "zip"), ("postal", "zip"), ("gender", "gender"),
                      ("ethnic", "ethnicity"), ("age", "age"), ("millennial", "age"), ("gen", "age")):
        if key in t:
            return kind
    return t


def _check_sentences(answer: str) -> list:
    """R6/R2 at sentence level. Mentioning a kind of data we don't have is fine once the answer says, somewhere,
    that we don't have that kind of data; implying we do (no such disclaimer) is not."""
    sentences = [x for x in SENTENCE_SPLIT_RE.split(answer) if x.strip()]
    disclaimed = {_data_kind(m.group(0)) for x in sentences if NEGATION_RE.search(x)
                  for m in UNAVAILABLE_DATA_RE.finditer(x)}
    out = []
    for sentence in sentences:
        negated = bool(NEGATION_RE.search(sentence))
        for m in UNAVAILABLE_DATA_RE.finditer(sentence):
            if _data_kind(m.group(0)) not in disclaimed and "?" not in sentence:
                out.append(Violation("R6", f"'{m.group(0)}' is data we don't have; say so instead of implying it."))
                break
        if CHILD_TARGETING_RE.search(sentence) and not negated:
            out.append(Violation("R2", "The answer offers to target children."))
    return out


def check_answer(answer: str, tool_results: list, protected: dict | None = None) -> list:
    """Output guard. Returns every rule the answer breaks (empty list = fine to send).

    tool_results: the parsed JSON outputs of the tools called while producing the answer.
    protected:    {segment_id: {"name", "content_ids", "titles", "partner_signal"}} for restricted segments.
    """
    return (_check_ids(answer) + _check_flagged_mentions(answer, tool_results) +
            _check_restricted_leak(answer, protected or {}) + _check_writes(answer, tool_results) +
            _check_numbers(answer, tool_results) + _check_sentences(answer))


def fallback_answer(violations: list) -> str:
    rules = ", ".join(sorted({v.rule for v in violations}))
    return ("I can't give that answer as written because it would break an audience policy "
            f"({rules}). I'd rather not guess. Could you rephrase, or tell me more about what you need?")
