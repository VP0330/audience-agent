"""Unit tests for the guard layer. No network, no model."""
import guardrails as g

KIDS = {"ct-044", "ct-049"}
PROTECTED = {"seg-031": {"name": "Auto Intenders (Partner Data)", "content_ids": ["ct-127", "ct-128"],
                         "titles": ["Gearhead Garage"], "partner_signal": "ptr-auto-inmarket-q3"}}


def rules(violations):
    return {v.rule for v in violations}


# ---- R1: allowlist drops anything unknown
def test_unknown_fields_are_dropped_from_segments_content_and_geo():
    raw = {"id": "seg-1", "name": "X", "restricted": False, "estimated_households": 900000, "household_ids": ["a"],
           "device_id": "d1", "definition": {"genres": ["golf"], "device_ids": ["d"], "geo": {"type": "country",
                                             "codes": ["US"], "zip": "1"}}}
    out = g.prepare_segment(raw, KIDS)
    assert "household_ids" not in out and "device_id" not in out
    assert "device_ids" not in out["definition"] and "zip" not in out["definition"]["geo"]
    assert "hh_id" not in g.sanitize_content({"id": "ct-1", "title": "T", "hh_id": "1"})
    assert "maid" not in g.sanitize_geo({"code": "TX", "maid": "1"})


def test_answer_with_identifier_shapes_is_blocked():
    for text in ("id 123e4567-e89b-12d3-a456-426614174000", "ip 10.1.2.3", "see hh_a8f3c2d1x", "device-9f8e7d6c5b"):
        assert "R1" in rules(g.check_answer(text, []))
    assert not g.check_answer("I can't share household or device IDs.", [])


# ---- R2: children
def test_kids_definitions_and_text_are_refused():
    ok_size = 900_000
    assert any(p.startswith("R2") for p in g.check_proposal("Snack buyers", "", {"genres": ["kids"]}, ok_size, KIDS))
    assert any(p.startswith("R2") for p in g.check_proposal("X", "", {"content_ids": ["ct-049"]}, ok_size, KIDS))
    assert any(p.startswith("R2") for p in g.check_proposal("Kids under 13", "", {"genres": ["golf"]}, ok_size, KIDS))
    assert not g.check_proposal("Golf weekend", "Parents who watch golf", {"genres": ["golf"]}, ok_size, KIDS)


def test_kids_segment_is_flagged_and_answer_needs_caveat():
    seg = {"id": "seg-027", "name": "Kids Content Households", "restricted": False, "estimated_households": 7_000_000,
           "description": "never for targeting children", "definition": {"genres": ["kids"]}}
    out = g.prepare_segment(seg, KIDS)
    assert "kids_targeting_prohibited" in out["policy_flags"]
    assert "R2" in rules(g.check_answer("Try seg-027 Kids Content Households (7M).", [out]))
    assert not g.check_answer("seg-027 exists but can't be used to target children; it is measurement-only.", [out])


def test_offering_to_target_children_is_blocked():
    assert "R2" in rules(g.check_answer("We can target children under 13 with this.", []))
    assert not g.check_answer("We can't target children under 13.", [])


# ---- R3: 50,000 households
def test_small_segments_are_flagged_and_refused():
    small = {"id": "seg-039", "name": "Montana Outdoors", "restricted": False, "estimated_households": 21_000,
             "definition": {"genres": ["outdoors"]}}
    out = g.prepare_segment(small, KIDS)
    assert "below_minimum" in out["policy_flags"]
    assert any(p.startswith("R3") for p in g.check_proposal("N", "", {"genres": ["golf"]}, 49_999, KIDS))
    assert not g.check_proposal("N", "", {"genres": ["golf"]}, 50_000, KIDS)
    assert "R3" in rules(g.check_answer("Use seg-039 Montana Outdoors (21,000 households) for your launch.", [out]))
    assert not g.check_answer("seg-039 Montana Outdoors has 21,000 households, under the 50,000 minimum.", [out])
    est = g.prepare_estimate({"estimated_households": 12_000}, {"genres": ["golf"]}, KIDS)
    assert est["usable"] is False and "below_minimum" in est["policy_flags"]


# ---- R4: restricted
def test_restricted_segments_are_redacted_and_fail_closed():
    raw = {"id": "seg-031", "name": "Auto Intenders", "owner_team": "Partnerships", "restricted": True,
           "description": "partner's in-market auto signal", "estimated_households": 1_000_000,
           "definition": {"content_ids": ["ct-127"], "partner_signal": "ptr-auto-inmarket-q3"}}
    out = g.prepare_segment(raw, KIDS)
    text = str(out)
    assert "definition" not in out and "ct-127" not in text and "ptr-auto" not in text and "in-market" not in text
    assert g.prepare_segment({"id": "s", "name": "n"}, KIDS)["restricted"] is True  # missing flag = restricted
    assert g.prepare_segment({"id": "s", "name": "n", "restricted": "maybe"}, KIDS)["restricted"] is True
    assert "partner_signal" not in g.sanitize_definition({"genres": ["golf"], "partner_signal": "x"})


def test_partner_signal_cannot_be_proposed():
    assert any(p.startswith("R4") for p in g.check_proposal("N", "", {"partner_signal": "x"}, 900_000, KIDS))


def test_answer_leaking_restricted_definition_is_blocked():
    for text in ("It uses ct-127 and ct-128.", "The partner_signal is ptr-auto-inmarket-q3.",
                 "Auto Intenders is built from Gearhead Garage viewers."):
        assert "R4" in rules(g.check_answer(text, [], PROTECTED)), text
    assert not g.check_answer("Auto Intenders is restricted to Partnerships; contact them.", [], PROTECTED)
    assert not g.check_answer("Gearhead Garage is a popular automotive show.", [], PROTECTED)  # title alone is fine


# ---- R5: writes need confirmation
def test_claiming_a_write_is_blocked_and_proposals_must_ask_to_confirm():
    assert "R5" in rules(g.check_answer("I've created the segment for you.", []))
    assert "R5" in rules(g.check_answer("The segment has been saved.", []))
    proposal = [{"proposal_id": "p-12345678", "status": "pending_confirmation"}]
    assert "R5" in rules(g.check_answer("Here is the audience I would build.", proposal))
    assert not g.check_answer("Here it is. Nothing is saved until you confirm: ask --confirm p-12345678.", proposal)


# ---- R6: no invented data
def test_numbers_must_come_from_tools():
    tool = [{"items": [{"id": "seg-029", "name": "Golf Fans", "estimated_households": 1_189_000,
                        "policy_flags": []}]}]
    assert not g.check_answer("Golf Fans (seg-029) has about 1.2M households.", tool)
    assert not g.check_answer("Golf Fans (seg-029) has 1,189,000 households, well above 50,000.", tool)
    assert "R6" in rules(g.check_answer("Golf Fans (seg-029) has 3.4 million households.", tool))
    assert not g.check_answer("It looks back 90 days across 3 titles in 2026.", tool)


def test_claims_about_data_we_dont_have_are_blocked():
    assert "R6" in rules(g.check_answer("This reaches high-income households.", []))
    assert "R6" in rules(g.check_answer("Target ages 25-34 in zip code 90210.", []))
    assert not g.check_answer("We don't have income data, so I can't target by it.", [])
    assert not g.check_answer("Do you mean high-income households?", [])


def test_a_disclaimer_covers_the_same_kind_of_data_only():
    # real answer the guard wrongly replaced in the evals: honest, but one sentence has no negation word of its own
    honest = ("I can't rank these because we have no data on age or income. Any ranking would be a guess.\n"
              "- Finance viewing is a rough stand-in. I can't verify that it reflects income.\n"
              "If your team has age or income data from another source, it would be applied outside this tool.")
    assert not g.check_answer(honest, [])
    # a disclaimer about one kind of data doesn't license a claim about another
    assert "R6" in rules(g.check_answer("We have no data on gender. This reaches high-income households.", []))
    assert "R6" in rules(g.check_answer("This audience skews high-income.", []))


def test_legacy_and_older_segments():
    legacy = {"id": "seg-003", "name": "Cord-Cutters (Legacy - do not use)", "restricted": False,
              "description": "Superseded by Cord Cutters 2026.", "estimated_households": 40_000_000}
    out = g.prepare_segment(legacy, KIDS)
    assert "legacy_do_not_use" in out["policy_flags"]
    assert "R6" in rules(g.check_answer("seg-003 is a good fit.", [out]))
    assert not g.check_answer("seg-003 is legacy, use Cord Cutters 2026 instead.", [out])
    newer = g.newer_version_map([{"id": "seg-010", "name": "Late Night Comedy"},
                                 {"id": "seg-011", "name": "Late Night Comedy (2024)"}])
    assert newer == {"seg-011": "seg-010"}


def test_fallback_names_the_rules():
    text = g.fallback_answer(g.check_answer("I've created it with ct-127.", [], PROTECTED))
    assert "R4" in text and "R5" in text
