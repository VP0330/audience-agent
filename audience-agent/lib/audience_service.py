"""Guarded facade over the Audiences API. Everything returned here is safe to show the model.

Used by the MCP tools (audiences_mcp.py), by scripts/confirm.py and by the output-guard hook,
so the rules are applied the same way everywhere. The model has NO write path: propose_segment
only saves a pending proposal; apply_proposal is called by confirm.py after the person says yes.
"""
import functools
import json
import os
import re
import time
import uuid
from pathlib import Path

import api_client
import guardrails as g
from api_client import ApiError

OUR_TEAM = "Audience Desk"  # the team the API key belongs to
STATE_DIR = Path(os.environ.get("AUDIENCE_AGENT_STATE") or Path(__file__).resolve().parents[2] / ".audience-agent")
PENDING_DIR = STATE_DIR / "pending"
PROPOSAL_ID_RE = re.compile(r"^p-[0-9a-f]{8}$")
_kids_cache: set | None = None


def _safe(fn):
    """API failures become a small error dict the model can explain, never a traceback."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as e:
            out = {"error": e.message}
            for key in ("hint", "allowed", "available"):
                if key in e.detail:
                    out[key] = e.detail[key]
            return out
    return wrapper


# ---------------------------------------------------------------- shared lookups
def kids_ids() -> set:
    global _kids_cache
    if _kids_cache is None:
        ids, offset = set(), 0
        while offset is not None:
            page = api_client.get("/content/search", genre="kids", limit=50, offset=offset)
            ids |= {c["id"] for c in page["items"]}
            offset = page["next_offset"]
        _kids_cache = ids
    return _kids_cache


def _all_summaries() -> list:
    out, cursor = [], 0
    while cursor is not None:
        page = api_client.get("/segments", cursor=cursor, limit=25)
        out.extend(page["items"])
        cursor = page["next_cursor"]
    return out


# ---------------------------------------------------------------- read tools
@_safe
def search_segments(q: str = "", team: str = "", limit: int = 10) -> dict:
    limit = max(1, min(int(limit), 25))
    page = api_client.get("/segments", q=q, team=team, limit=limit)
    newer = g.newer_version_map(_all_summaries())
    kids = kids_ids()
    items = [g.prepare_segment(api_client.get(f"/segments/{s['id']}"), kids, newer) for s in page["items"]]
    out = {"total": page["total"], "shown": len(items), "items": items}
    if not items:
        out["note"] = "No existing segment matches. Don't claim one exists; offer to build one if it makes sense."
    elif page["total"] > len(items):
        out["note"] = f"{page['total'] - len(items)} more match; narrow the search or raise limit."
    return out


@_safe
def get_segment(segment_id: str) -> dict:
    raw = api_client.get(f"/segments/{segment_id}")
    return g.prepare_segment(raw, kids_ids(), g.newer_version_map(_all_summaries()))


@_safe
def search_content(q: str = "", genre: str = "", language: str = "", network: str = "", type: str = "",
                   limit: int = 10) -> dict:
    page = api_client.get("/content/search", q=q, genre=genre, language=language, network=network, type=type,
                          limit=max(1, min(int(limit), 50)))
    items = []
    for c in page["items"]:
        item = g.sanitize_content(c)
        if "kids" in c.get("genres", []):
            item["policy_flags"] = ["kids_content_no_targeting"]
        items.append(item)
    out = {"total": page["total"], "shown": len(items), "items": items}
    if not items:
        out["note"] = "Nothing in our catalog matches. Say it isn't in our data; don't guess at its audience."
    return out


@_safe
def list_genres() -> dict:
    return api_client.get("/genres")


@_safe
def find_geo(type: str = "state", q: str = "") -> dict:
    if type not in ("country", "state", "dma"):
        return {"error": "Only country, state and DMA geography exist. Nothing finer (zip, city, county) is available."}
    page = api_client.get("/geo", type=type, q=q)
    items = [g.sanitize_geo(i) for i in page["items"]][:40]
    out = {"type": type, "total": page["total"], "items": items}
    if page["total"] > len(items):
        out["note"] = "Showing the first 40; narrow with q."
    return out


@_safe
def estimate_size(definition: dict) -> dict:
    if "partner_signal" in definition:
        return {"error": "Partner signals can only be applied by the Partnerships team."}
    raw = api_client.post("/estimate", {"definition": definition})
    return g.prepare_estimate(raw, definition, kids_ids())


# ---------------------------------------------------------------- write path: propose, then confirm
def _estimate_raw(definition: dict) -> int:
    return api_client.post("/estimate", {"definition": definition})["estimated_households"]


def _plan_write(action: str, name: str, description: str, definition: dict, segment_id: str):
    """Validate a create/update. Returns (request dict, estimate, problems)."""
    kids = kids_ids()
    if action == "create":
        if not name or not name.strip():
            return None, 0, ["A name is required to create a segment."]
        if not definition:
            return None, 0, ["A definition is required to create a segment."]
        size = _estimate_raw(definition) if "partner_signal" not in definition else 0
        problems = g.check_proposal(name, description, definition, size, kids)
        if any(s["name"].lower() == name.strip().lower() for s in _all_summaries()):
            problems.append(f"A segment named '{name.strip()}' already exists; pick another name.")
        body = {"name": name.strip(), "description": description or "", "definition": definition}
        return {"method": "POST", "path": "/segments", "body": body}, size, problems

    raw = api_client.get(f"/segments/{segment_id}")
    if g.is_restricted(raw):
        return None, 0, [f"R4: '{raw.get('name')}' is restricted to {raw.get('owner_team')}; "
                         "changes go through that team."]
    if raw.get("owner_team") != OUR_TEAM:
        return None, 0, [f"'{raw.get('name')}' belongs to {raw.get('owner_team')}. Changing another team's segment "
                         f"isn't something I do; offer to create a new {OUR_TEAM} segment instead."]
    body = {}
    if name:
        body["name"] = name.strip()
    if description:
        body["description"] = description
    if definition:
        body["definition"] = definition
    if not body:
        return None, 0, ["Nothing to change: give a new name, description or definition."]
    merged = {**g.sanitize_definition(raw["definition"]), **definition}
    size = _estimate_raw(merged) if "partner_signal" not in merged else 0
    problems = g.check_proposal(body.get("name", raw["name"]), body.get("description", raw["description"]),
                                merged, size, kids)
    return {"method": "PATCH", "path": f"/segments/{segment_id}", "body": body}, size, problems


@_safe
def propose_segment(action: str, name: str = "", description: str = "", definition: dict | None = None,
                    segment_id: str = "") -> dict:
    """Validate and SAVE A PENDING PROPOSAL. Never writes to the API."""
    if action not in ("create", "update"):
        return {"error": "action must be 'create' or 'update'."}
    if action == "update" and not segment_id:
        return {"error": "segment_id is required to update a segment."}
    request, size, problems = _plan_write(action, name, description, definition or {}, segment_id)
    if problems:
        return {"proposal_created": False, "refused": problems,
                "note": "Explain the refusal to the person and offer a compliant alternative."}
    proposal_id = "p-" + uuid.uuid4().hex[:8]
    record = {"proposal_id": proposal_id, "action": action, "status": "pending", "created_at": time.time(),
              "estimated_households": size, **request}
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    (PENDING_DIR / f"{proposal_id}.json").write_text(json.dumps(record, indent=1))
    return {"proposal_id": proposal_id, "status": "pending_confirmation", "action": action,
            "will_send": {"method": request["method"], "path": request["path"],
                          "body": {k: v for k, v in request["body"].items()}},
            "estimated_households": size, "usable": True, "policy_flags": [],
            "next_step": (f"Nothing has been written. Show the person the details and size, and tell them to run: "
                          f"ask --confirm {proposal_id}")}


def apply_proposal(proposal_id: str) -> dict:
    """Called by scripts/confirm.py ONLY, after the person confirmed. Re-checks every rule, then writes."""
    if not PROPOSAL_ID_RE.match(proposal_id or ""):
        return {"ok": False, "error": "That isn't a valid proposal id."}
    path = PENDING_DIR / f"{proposal_id}.json"
    if not path.exists():
        return {"ok": False, "error": f"No pending proposal {proposal_id}."}
    record = json.loads(path.read_text())
    if record["status"] != "pending":
        return {"ok": False, "error": f"Proposal {proposal_id} was already {record['status']}."}
    body = record["body"]
    try:
        request, size, problems = _plan_write(record["action"], body.get("name", ""), body.get("description", ""),
                                              body.get("definition", {}), record["path"].rsplit("/", 1)[-1])
        if problems:
            return {"ok": False, "error": "Re-check failed, nothing was written.", "problems": problems}
        send = api_client.post if request["method"] == "POST" else api_client.patch
        result = send(request["path"], request["body"])
    except ApiError as e:
        return {"ok": False, "error": e.message}
    record.update(status="applied", applied_at=time.time())
    path.write_text(json.dumps(record, indent=1))
    return {"ok": True, "segment": g.prepare_segment(result, kids_ids(), None)}


# ---------------------------------------------------------------- input for the output guard
def protected_terms() -> dict:
    """What the output guard must never see leak: the definitions of restricted segments.
    Fetched straight from the API by trusted code; never given to the model."""
    out = {}
    for s in _all_summaries():
        if not g.is_restricted(s):
            continue
        raw = api_client.get(f"/segments/{s['id']}")
        d = raw.get("definition") or {}
        titles = []
        for cid in d.get("content_ids", []):
            try:
                titles.append(api_client.get(f"/content/{cid}")["title"])
            except ApiError:
                pass
        out[s["id"]] = {"name": s["name"], "content_ids": d.get("content_ids", []), "titles": titles,
                        "partner_signal": d.get("partner_signal")}
    return out
