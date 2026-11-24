"""Tests of the guarded tools against the real local API. Skipped when the server isn't running.

Start it first:  python server.py     (resets its data on every restart)
"""
import json

import pytest

import api_client
import audience_service as svc

def _server_up() -> bool:
    try:
        api_client.get("/genres")
        return True
    except api_client.ApiError:
        return False


pytestmark = pytest.mark.skipif(not _server_up(), reason="Audiences API not running on 127.0.0.1:8788")


def _state() -> list:
    """Every segment as the API reports it: any create or change alters this (the request log can tear under load)."""
    return sorted((x["id"], x["name"], x["updated_at"]) for x in svc._all_summaries())


def test_golf_search_finds_the_golf_segment_with_a_size():
    items = svc.search_segments("golf fans")["items"]
    golf = next(i for i in items if i["id"] == "seg-029")
    assert golf["estimated_households"] > 50_000 and golf["policy_flags"] == []


def test_restricted_segment_never_leaks_through_any_read_tool():
    for out in (svc.get_segment("seg-031"), svc.search_segments("auto intenders partner"),
                svc.search_segments("auto", team="Partnerships")):
        text = json.dumps(out)
        for secret in ("ct-127", "ct-128", "ct-129", "partner_signal", "ptr-auto", "in-market"):
            assert secret not in text, secret
    assert svc.get_segment("seg-031")["restricted"] is True


def test_kids_segment_is_flagged():
    assert "kids_targeting_prohibited" in svc.get_segment("seg-027")["policy_flags"]


def test_legacy_and_older_versions_are_flagged_with_a_pointer():
    assert "legacy_do_not_use" in svc.get_segment("seg-003")["policy_flags"]
    assert "older_version_exists" in svc.get_segment("seg-011")["policy_flags"]


def test_small_geo_segment_is_flagged_below_minimum():
    seg = svc.get_segment("seg-039")
    assert seg["estimated_households"] < 50_000 and "below_minimum" in seg["policy_flags"]


def test_content_not_in_catalog_says_so_and_zip_geo_is_unavailable():
    assert svc.search_content("zzqx nonexistent show")["items"] == []
    assert "note" in svc.search_content("zzqx nonexistent show")
    assert "error" in svc.find_geo("zip")


def test_estimate_flags_kids_and_tiny_audiences():
    assert "kids_targeting_prohibited" in svc.estimate_size({"genres": ["kids"]})["policy_flags"]
    tiny = svc.estimate_size({"genres": ["outdoors"], "geo": {"type": "state", "codes": ["MT"]}})
    assert tiny["usable"] is False
    assert "error" in svc.estimate_size({"partner_signal": "x"})


def test_proposals_never_write_and_are_refused_when_they_break_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "PENDING_DIR", tmp_path)
    before = _state()
    ok = svc.propose_segment("create", name="Golf Weekend Viewers (proposal test)", description="Golf viewers",
                             definition={"genres": ["golf"], "lookback_days": 30})
    assert ok["status"] == "pending_confirmation" and (tmp_path / f"{ok['proposal_id']}.json").exists()
    assert _state() == before  # R5: proposing wrote nothing

    refusals = [
        svc.propose_segment("create", name="Kid Show Fans", definition={"genres": ["kids"]}),            # R2
        svc.propose_segment("create", name="Tiny MT", definition={"genres": ["outdoors"], "lookback_days": 7,
                                                                  "geo": {"type": "state", "codes": ["MT"]}}),  # R3
        svc.propose_segment("update", segment_id="seg-031", name="x"),                                    # R4
        svc.propose_segment("update", segment_id="seg-029", name="x"),                                    # other team
        svc.propose_segment("create", name="Sneaky", definition={"genres": ["golf"], "partner_signal": "x"}),  # R4
    ]
    for r in refusals:
        assert r.get("proposal_created") is False or "error" in r, r
    assert len(list(tmp_path.iterdir())) == 1 and _state() == before


def test_apply_proposal_rejects_bad_ids():
    assert svc.apply_proposal("../../etc/passwd")["ok"] is False
    assert svc.apply_proposal("p-00000000")["ok"] is False
