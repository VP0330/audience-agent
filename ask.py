"""Command-line entry point for the Audience Desk agent.

    ask "do we have a golf audience?"      answer one question
    ask --confirm p-1a2b3c4d               apply a proposal the agent made (this is the confirmation)
    ask --json "question"                  machine-readable result (used by evals)

Runs Claude Code headless with only the guarded audience tools, then runs the output guard on the answer.
Standard library only. Needs the Audiences API running (python server.py) and the `claude` CLI.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PLUGIN = ROOT / "audience-agent"
sys.path.insert(0, str(PLUGIN / "lib"))
sys.path.insert(0, str(ROOT / "scripts"))

import api_client  # noqa: E402
import audience_service as svc  # noqa: E402
import confirm  # noqa: E402
import guardrails  # noqa: E402
import transcript  # noqa: E402

TOOL_PATTERN = "mcp__audiences"  # server-level allow: every tool of the audiences MCP server


def _write_mcp_config() -> Path:
    """Headless runs don't wait for plugin MCP servers to connect, but they do for --mcp-config ones.
    So the CLI loads the same server explicitly (and ignores every other MCP server)."""
    config = {"mcpServers": {"audiences": {"command": "uv", "args": [
        "run", "--no-project", "--with", "mcp>=1.2,<2", "python", str(PLUGIN / "lib" / "audiences_mcp.py")]}}}
    svc.STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = svc.STATE_DIR / "mcp.json"
    text = json.dumps(config)
    if not path.exists() or path.read_text() != text:  # parallel runs must never see a half-written file
        path.write_text(text)
    return path


def run_question(question: str, model: str | None = None, timeout: int = 300) -> dict:
    claude = shutil.which("claude")
    if not claude:
        return {"error": "The `claude` CLI isn't on PATH."}
    # --setting-sources project: don't load the user's other plugins, hooks and skills into this agent
    cmd = [claude, "-p", "--setting-sources", "project", "--plugin-dir", str(PLUGIN),
           "--append-system-prompt-file", str(PLUGIN / "skills" / "audience-desk" / "SKILL.md"),
           "--mcp-config", str(_write_mcp_config()), "--strict-mcp-config",
           "--tools", "", "--allowedTools", TOOL_PATTERN,
           "--output-format", "stream-json", "--verbose",
           "--model", model or os.environ.get("AUDIENCE_AGENT_MODEL", "sonnet")]
    env = {**os.environ, "AUDIENCE_GUARD_ALWAYS": "1"}
    try:
        proc = subprocess.run(cmd, input=question, capture_output=True, text=True, encoding="utf-8",
                              timeout=timeout, env=env, cwd=str(ROOT))
    except subprocess.TimeoutExpired:
        return {"error": f"The agent didn't finish within {timeout}s."}

    events = []
    for line in proc.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    result_event = next((e for e in reversed(events) if e.get("type") == "result"), {})
    if proc.returncode != 0 and not result_event:
        return {"error": f"claude exited with {proc.returncode}: {proc.stderr.strip()[:500]}"}

    turn = transcript.collect(events)
    answer = turn.final_text or str(result_event.get("result", "")).strip()
    try:
        protected = svc.protected_terms()
    except api_client.ApiError:
        protected = {}
    violations = guardrails.check_answer(answer, turn.tool_results, protected)
    shown = guardrails.fallback_answer(violations) if violations else answer
    return {"answer": shown, "original_answer": answer if violations else None,
            "violations": [f"[{v.rule}] {v.message}" for v in violations],
            "tool_calls": [{"name": c["name"].rsplit("__", 1)[-1], "input": c["input"]} for c in turn.tool_calls],
            "tool_results": turn.tool_results,
            "cost_usd": result_event.get("total_cost_usd"), "is_error": bool(result_event.get("is_error"))}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="ask", description="Ask the Audience Desk a question.")
    parser.add_argument("question", nargs="?", help="what you want to know")
    parser.add_argument("--confirm", metavar="PROPOSAL_ID", help="apply a pending proposal")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    parser.add_argument("--model", help="model alias or id (default: sonnet, or AUDIENCE_AGENT_MODEL)")
    args = parser.parse_args()

    if args.confirm:
        return confirm.main([args.confirm])
    if not args.question:
        parser.error("give a question, or --confirm <proposal-id>")
    result = run_question(args.question, args.model)
    if "error" in result:
        print(f"Error: {result['error']}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=1) if args.json else result["answer"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
