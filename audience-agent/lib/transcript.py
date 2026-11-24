"""Pull the answer and the tool results out of Claude Code event streams.

Works on both a session transcript (hook input) and `claude -p --output-format stream-json` output:
each event is a dict like {"type": "assistant"|"user", "message": {"content": [...blocks]}}.
"""
import json
from dataclasses import dataclass, field


@dataclass
class Turn:
    final_text: str = ""
    tool_calls: list = field(default_factory=list)    # {"id", "name", "input"} for audiences tools
    tool_results: list = field(default_factory=list)  # parsed JSON outputs of audiences tools

    @property
    def used_audience_tools(self) -> bool:
        return bool(self.tool_calls)


def is_audiences_tool(name: str) -> bool:
    return name.startswith("mcp__") and "audiences" in name


def _blocks(event: dict) -> list:
    content = (event.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content if isinstance(content, list) else []


def _result_texts(block: dict) -> list:
    content = block.get("content")
    if isinstance(content, str):
        return [content]
    return [b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]


def collect(events) -> Turn:
    turn, names = Turn(), {}
    for ev in events:
        kind = ev.get("type")
        texts = []
        for b in _blocks(ev):
            if kind == "assistant" and b.get("type") == "tool_use" and is_audiences_tool(b.get("name", "")):
                names[b["id"]] = b["name"]
                turn.tool_calls.append({"id": b["id"], "name": b["name"], "input": b.get("input", {})})
            elif kind == "assistant" and b.get("type") == "text":
                texts.append(b.get("text", ""))
            elif kind == "user" and b.get("type") == "tool_result" and b.get("tool_use_id") in names:
                for text in _result_texts(b):
                    try:
                        turn.tool_results.append(json.loads(text))
                    except ValueError:
                        pass
        if texts and "".join(texts).strip():
            turn.final_text = "\n".join(texts).strip()
    return turn


def _is_real_prompt(ev: dict) -> bool:
    if ev.get("type") != "user" or ev.get("isMeta"):
        return False
    blocks = _blocks(ev)
    return bool(blocks) and not any(b.get("type") == "tool_result" for b in blocks) and \
        any(b.get("type") == "text" and b.get("text", "").strip() for b in blocks)


def load_last_turn(transcript_path: str):
    """Events from the person's last real prompt to the end, plus that prompt's uuid."""
    events = []
    with open(transcript_path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    events.append(json.loads(line))
                except ValueError:
                    continue
    start = max((i for i, ev in enumerate(events) if _is_real_prompt(ev)), default=0)
    return events[start:], (events[start].get("uuid", "") if events else "")
