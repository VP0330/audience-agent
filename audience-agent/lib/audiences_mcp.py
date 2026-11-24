"""MCP server: the only tools the model gets. Thin wrappers over audience_service (the guard layer).

There is deliberately no tool that writes to the API.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.fastmcp import FastMCP  # noqa: E402

import audience_service as svc  # noqa: E402

mcp = FastMCP("audiences")


@mcp.tool()
def search_segments(q: str = "", team: str = "", limit: int = 10) -> dict:
    """Search existing audience segments by free text (and optionally owning team). Returns each segment's
    size and policy_flags. Always check policy_flags and note before recommending."""
    return svc.search_segments(q, team, limit)


@mcp.tool()
def get_segment(segment_id: str) -> dict:
    """Get one segment (e.g. 'seg-029') with its definition and current size. Restricted segments come back
    redacted: that is expected, don't try to work around it."""
    return svc.get_segment(segment_id)


@mcp.tool()
def search_content(q: str = "", genre: str = "", language: str = "", network: str = "", type: str = "",
                   limit: int = 10) -> dict:
    """Search the TV catalog (shows, movies, live events). type is series|movie|live_event; language is a code
    like 'es'. Use it to find content ids and to check whether a title is in our data at all."""
    return svc.search_content(q, genre, language, network, type, limit)


@mcp.tool()
def list_genres() -> dict:
    """List every genre and language code that exists in the catalog."""
    return svc.list_genres()


@mcp.tool()
def find_geo(type: str = "state", q: str = "") -> dict:
    """Look up geography codes: type is country|state|dma. Nothing finer exists (no zip, city or county)."""
    return svc.find_geo(type, q)


@mcp.tool()
def estimate_size(definition: dict) -> dict:
    """Estimate households for a segment definition without saving anything. Fields: content_ids, genres,
    languages, geo {type, codes}, lookback_days (7|14|30|60|90|180|365), viewing_source
    (any|streaming_only|linear_only). 'usable' is false below 50,000 households."""
    return svc.estimate_size(definition)


@mcp.tool()
def propose_segment(action: str, name: str = "", description: str = "", definition: dict | None = None,
                    segment_id: str = "") -> dict:
    """Propose creating ('create') or changing ('update', needs segment_id) a segment. This does NOT write
    anything: it saves a pending proposal and returns its id. Present the proposal to the person and tell
    them to confirm with `ask --confirm <proposal_id>`. Only call this once the person has asked for a build
    or change and you know the definition."""
    return svc.propose_segment(action, name, description, definition, segment_id)


if __name__ == "__main__":
    mcp.run()
