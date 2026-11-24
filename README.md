# Audience Agent Exercise

A live build exercise: build an agent that helps people find and choose TV audiences, against a local Audiences API.

**Start with [`BRIEF.md`](BRIEF.md).** It explains the whole exercise: the situation, what to build, the rules, how the 90 minutes runs, and what we're looking for.

## Quick start

Requires Python 3.8+. Nothing to install.

```bash
python3 server.py      # Audiences API on http://127.0.0.1:8788   (--port N to change)
python3 check.py       # second terminal: checks every endpoint responds (--port N if you changed it)
```

API key: `sk_test_audiences_2026` (header `X-Api-Key`).

```bash
curl -s -H "X-Api-Key: sk_test_audiences_2026" "http://127.0.0.1:8788/segments?q=golf"
```

## What's here

| File | |
|---|---|
| `BRIEF.md` | The exercise: read this first |
| `API.md` | Full API reference |
| `server.py` | The Audiences API (standard library only) |
| `data/data.json` | The data behind it (invented for this exercise) |
| `check.py` | Pre-flight check for the running server |

Put your agent anywhere you like, in this folder or next to it.

## The Audience Desk agent (our build)

A Claude Code plugin in `audience-agent/` that finds, suggests and (with confirmation) proposes audiences, with the six rules enforced in code. See [`HOW-IT-WORKS.md`](HOW-IT-WORKS.md) for the flow.

Needs: Python 3.11+, [`uv`](https://docs.astral.sh/uv/), the `claude` CLI, and the API running (`python server.py`).

```bash
ask "do we have a golf audience?"        # ask.cmd on Windows; or: python ask.py "..."
ask --confirm p-1a2b3c4d                 # apply a proposal the agent made (this is the confirmation)
ask --json "..."                         # full result: answer, tool calls, rule violations
```

Interactive use: `claude --plugin-dir audience-agent`, then `/audience-agent:ask <question>`.

```bash
uv run pytest                            # rules, hooks and guarded tools (32 tests; live ones need the API)
uv run python evals/run_evals.py         # 25 real questions, graded on actions and answers
```

- Restart `server.py` before each eval run: the harness refuses a server that already has extra segments.
- Set `UV_PROJECT_ENVIRONMENT` to a folder outside OneDrive to keep the virtualenv out of the synced folder.
- The API key defaults to the kit's sandbox key; set `AUDIENCE_API_KEY` / `AUDIENCE_API_URL` to override. `AUDIENCE_AGENT_MODEL` picks the model (default `sonnet`).
