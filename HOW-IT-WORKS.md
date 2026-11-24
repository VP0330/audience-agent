# How it works

## What it is
An assistant for planners, Sales and client teams who need TV audiences. It finds existing audience segments, suggests audiences for a campaign brief, explains sizes, and can propose new segments. It runs as a Claude Code plugin (`audience-agent/`) on top of the local Audiences API. The six audience rules are enforced in code, so they don't depend on the model behaving.

## How a request flows

```mermaid
flowchart TD
    A["Person asks a question<br/><small>ask.py: ask '...'</small>"] --> B["Claude reads the question<br/>and follows the job description<br/><small>skills/audience-desk/SKILL.md</small>"]
    B --> C["Claude calls a guarded tool<br/><small>lib/audiences_mcp.py</small>"]
    C --> D["Tool asks the Audiences API<br/><small>lib/api_client.py to server.py</small>"]
    D --> E["Input guard: drop unknown fields, hide restricted<br/>segments, flag kids / under 50,000 / legacy<br/><small>lib/guardrails.py, lib/audience_service.py</small>"]
    E --> B
    B --> F{"Build or change<br/>a segment?"}
    F -- "no" --> H
    F -- "yes" --> G["Save a pending proposal. Nothing is written.<br/><small>propose_segment</small>"]
    G --> H["Claude writes the answer"]
    H --> I["Output guard checks the answer<br/><small>hooks/output_guard.py, then ask.py</small>"]
    I -- "breaks a rule" --> H
    I -- "ok" --> J["Person reads the answer"]
    J -. "person runs: ask --confirm p-id" .-> K["Re-check every rule, then write to the API<br/><small>scripts/confirm.py</small>"]
```

If the answer still breaks a rule after two rewrites, `ask.py` replaces it with a short safe message that names the rule.

## The main parts
- **Ask:** `ask.py` starts Claude Code with only the guarded tools (no shell, no file access) and runs the output guard on the final answer. `ask.cmd` is the Windows shortcut.
- **Job description:** `audience-agent/skills/audience-desk/SKILL.md` says how to search, recommend, ask clarifying questions, and explain each rule. It is the model's prompt, and the only place it lives.
- **Guarded tools:** `lib/audiences_mcp.py` offers 7 tools (search and get segments, search content, genres, geography, estimate size, propose segment). None of them writes.
- **API client and guard layer:** `lib/api_client.py` talks to the API. `lib/audience_service.py` is the only path to it. `lib/guardrails.py` holds the rules as plain functions:
  - R1: only allowlisted fields pass, so identifiers can't get through.
  - R2: kids content and child-targeting text are flagged and refused.
  - R3: anything under 50,000 households is flagged, and a proposal below it is refused.
  - R4: a restricted segment keeps only name, owner and size, and its definition is deleted before the model sees it.
  - R5: proposals are saved to `.audience-agent/pending/`, and answers can't claim something was created.
  - R6: numbers must come from a tool, and claims about data we don't have are blocked.
- **Output guard:** `hooks/output_guard.py` makes Claude rewrite a rule-breaking answer (up to 2 times). `hooks/block_bypass.py` blocks calling the API or reading `data/data.json` directly.
- **Confirm step:** `scripts/confirm.py` (run through `ask --confirm`) is the only code that writes. It re-checks everything first.
- **Checks on the agent:** `tests/` holds fast tests of the rules and hooks. `evals/` runs 25 real questions and grades what the agent did, not just what it said.

## Where to look
- Change what the agent says or how it reasons: `audience-agent/skills/audience-desk/SKILL.md`
- Change or add a rule: `audience-agent/lib/guardrails.py`, plus a test in `tests/test_guardrails.py`
- Add or change a tool: `audience-agent/lib/audience_service.py`, then expose it in `audiences_mcp.py`
- Change the CLI, model or tools Claude gets: `ask.py`
- Add an eval case: `evals/cases.yaml`
- Run the checks: `uv run pytest` (tests), `uv run python evals/run_evals.py` (evals; restart `server.py` first)
