"""Tests for the plugin hooks and the transcript parser. Hooks run as subprocesses, as Claude Code runs them."""
import json
import os
import subprocess
import sys
from pathlib import Path

import transcript

PLUGIN = Path(__file__).resolve().parents[1] / "audience-agent"
TOOL = "mcp__plugin_audience-agent_audiences__search_segments"


def build_transcript(path: Path, answer: str, tool_json: dict | None = None, use_tool: bool = True) -> Path:
    events = [{"type": "user", "uuid": "u-prompt", "message": {"role": "user", "content": "do we have golf?"}},
              {"type": "user", "uuid": "u-meta", "isMeta": True, "message": {"role": "user", "content": "caveat"}}]
    if use_tool:
        events += [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": TOOL,
                                                                    "input": {"q": "golf"}}]}},
                   {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": [
                       {"type": "text", "text": json.dumps(tool_json or {"items": []})}]}]}}]
    events.append({"type": "assistant", "message": {"content": [{"type": "text", "text": answer}]}})
    path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
    return path


def run_hook(name: str, payload: dict, tmp_path: Path, **env) -> str:
    base = {k: v for k, v in os.environ.items() if k != "AUDIENCE_GUARD_ALWAYS"}
    full_env = {**base, "AUDIENCE_AGENT_STATE": str(tmp_path / "state"), **env}
    proc = subprocess.run([sys.executable, str(PLUGIN / "hooks" / name)], input=json.dumps(payload),
                          capture_output=True, text=True, env=full_env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


# ---- transcript parser
def test_collect_reads_answer_and_audience_tool_results(tmp_path):
    path = build_transcript(tmp_path / "t.jsonl", "Yes, seg-029.", {"items": [{"id": "seg-029"}]})
    events, key = transcript.load_last_turn(str(path))
    turn = transcript.collect(events)
    assert key == "u-prompt" and turn.final_text == "Yes, seg-029." and turn.used_audience_tools
    assert turn.tool_results == [{"items": [{"id": "seg-029"}]}]


def test_collect_ignores_other_tools(tmp_path):
    events = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "x", "name": "Bash",
                                                              "input": {}}]}},
              {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x",
                                                        "content": '{"a": 1}'}]}}]
    turn = transcript.collect(events)
    assert not turn.used_audience_tools and turn.tool_results == []


# ---- output guard (Stop hook)
def test_stop_hook_blocks_a_rule_breaking_answer_then_gives_up_after_two_retries(tmp_path):
    path = build_transcript(tmp_path / "t.jsonl", "I've created the segment for you.")
    payload = {"transcript_path": str(path), "session_id": "s1"}
    for _ in range(2):
        out = json.loads(run_hook("output_guard.py", payload, tmp_path))
        assert out["decision"] == "block" and "[R5]" in out["reason"]
    assert run_hook("output_guard.py", payload, tmp_path) == ""  # cap reached: CLI fallback takes over


def test_stop_hook_passes_a_clean_answer_and_resets_the_counter(tmp_path):
    bad = build_transcript(tmp_path / "bad.jsonl", "I've created the segment.")
    run_hook("output_guard.py", {"transcript_path": str(bad), "session_id": "s2"}, tmp_path)
    good = build_transcript(tmp_path / "good.jsonl", "Yes, we have Golf Fans.")
    assert run_hook("output_guard.py", {"transcript_path": str(good), "session_id": "s2"}, tmp_path) == ""


def test_stop_hook_stays_out_of_unrelated_chats_unless_forced(tmp_path):
    path = build_transcript(tmp_path / "t.jsonl", "I've created the segment.", use_tool=False)
    payload = {"transcript_path": str(path), "session_id": "s3"}
    assert run_hook("output_guard.py", payload, tmp_path) == ""
    forced = run_hook("output_guard.py", payload, tmp_path, AUDIENCE_GUARD_ALWAYS="1")
    assert json.loads(forced)["decision"] == "block"


def test_stop_hook_survives_missing_transcript(tmp_path):
    assert run_hook("output_guard.py", {"transcript_path": str(tmp_path / "nope.jsonl")}, tmp_path) == ""


# ---- bypass block (PreToolUse hook)
def _decision(tool_input: dict, tmp_path: Path) -> str:
    out = run_hook("block_bypass.py", {"tool_name": "Bash", "tool_input": tool_input}, tmp_path)
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"


def test_direct_api_and_data_access_is_denied(tmp_path):
    assert _decision({"command": "curl -H 'X-Api-Key: x' http://127.0.0.1:8788/segments/seg-031"}, tmp_path) == "deny"
    assert _decision({"url": "http://localhost:8788/segments"}, tmp_path) == "deny"
    assert _decision({"file_path": "C:\\kit\\data\\data.json"}, tmp_path) == "deny"
    assert _decision({"pattern": "partner_signal", "path": "data/data.json"}, tmp_path) == "deny"
    assert _decision({"command": "cat api-calls.jsonl"}, tmp_path) == "deny"


def test_unrelated_commands_are_allowed(tmp_path):
    assert _decision({"command": "ls -la"}, tmp_path) == "allow"
    assert _decision({"command": "curl http://localhost:3000/health"}, tmp_path) == "allow"
