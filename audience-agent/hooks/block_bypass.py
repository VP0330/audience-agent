"""PreToolUse hook: stop Claude from skipping the guarded tools by hitting the API or the data file directly.

Only matches the Audiences API (port 8788, its key) and the kit's data/log files, so unrelated
work in the same session is untouched.
"""
import json
import re
import sys

BYPASS_RE = re.compile(r"(:8788\b|sk_test_audiences|data[\\/]+data\.json|api-calls\.jsonl)", re.I)


def main() -> None:
    data = json.load(sys.stdin)
    if BYPASS_RE.search(json.dumps(data.get("tool_input", {}))):
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": ("Direct access to the Audiences API or its data files is blocked. "
                                         "Use the audiences tools (search_segments, get_segment, ...); they "
                                         "apply the audience policy rules.")}}))


if __name__ == "__main__":
    main()
