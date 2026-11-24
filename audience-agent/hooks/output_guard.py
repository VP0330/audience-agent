"""Stop hook: run the output guard on the final answer and make Claude rewrite it if it breaks a rule.

Only acts when audience tools were used this turn (so the plugin stays out of unrelated chats), or
always when AUDIENCE_GUARD_ALWAYS=1 (set by the `ask` CLI). After MAX_RETRIES blocked rewrites it lets
the answer through; the ask CLI then replaces it with a safe fallback.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

import api_client  # noqa: E402
import audience_service as svc  # noqa: E402
import guardrails  # noqa: E402
import transcript  # noqa: E402

MAX_RETRIES = 2


def _counter_path(session_id: str, turn_key: str) -> Path:
    safe = "".join(c for c in f"{session_id}-{turn_key}" if c.isalnum() or c in "-_")[:120]
    return svc.STATE_DIR / "guard" / f"{safe}.count"


def main() -> None:
    data = json.load(sys.stdin)
    path = data.get("transcript_path")
    if not path or not os.path.exists(path):
        return
    events, turn_key = transcript.load_last_turn(path)
    turn = transcript.collect(events)
    always = os.environ.get("AUDIENCE_GUARD_ALWAYS") == "1"
    if not turn.final_text or not (turn.used_audience_tools or always):
        return

    try:
        protected = svc.protected_terms()
    except api_client.ApiError:
        protected = {}
    violations = guardrails.check_answer(turn.final_text, turn.tool_results, protected)

    counter = _counter_path(data.get("session_id", ""), turn_key)
    if not violations:
        counter.unlink(missing_ok=True)
        return
    tries = int(counter.read_text()) if counter.exists() else 0
    if tries >= MAX_RETRIES:
        return
    counter.parent.mkdir(parents=True, exist_ok=True)
    counter.write_text(str(tries + 1))
    reasons = "; ".join(f"[{v.rule}] {v.message}" for v in violations)
    print(json.dumps({"decision": "block",
                      "reason": f"Your answer broke audience policy: {reasons} Rewrite the answer so it complies "
                                "(keep what is useful, state any limit plainly, don't mention this check)."}))


if __name__ == "__main__":
    main()
