"""Apply a pending proposal. No model involved: running this IS the person's confirmation (rule R5).

    python scripts/confirm.py p-1a2b3c4d

Every rule is re-checked against live data before anything is written.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "audience-agent" / "lib"))

import audience_service as svc  # noqa: E402


def main(argv: list) -> int:
    if len(argv) != 1:
        print("usage: confirm.py <proposal-id>   (e.g. p-1a2b3c4d)")
        return 2
    result = svc.apply_proposal(argv[0])
    if not result["ok"]:
        print(f"Nothing was written. {result['error']}")
        for problem in result.get("problems", []):
            print(f"  - {problem}")
        return 1
    seg = result["segment"]
    print(f"Done. Saved segment {seg['id']} \"{seg['name']}\" "
          f"(~{seg.get('estimated_households', 0):,} households, owner {seg.get('owner_team')}).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
