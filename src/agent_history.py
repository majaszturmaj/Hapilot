"""The chat's model-side history kept within the model's window (engine v3, 0.4.8).

Every turn of a v3 chat sends the whole earlier conversation (the SDK's messages) back to the model, including every
tool result and every file body the agent wrote. On the pilot (2026-11-24) a chat with three jobs (a LaTeX document,
a Word document, a read of two spreadsheet texts) reached 68,828 tokens against llama-server's 65,536 and failed, and
each later message in that chat failed the same way.

Before a turn starts, ``fit_history`` shortens the history when its estimate passes half of the model's input budget
(the window minus the reply reserve): the oldest parts of the conversation are collapsed first, until the estimate is
down to a quarter. A collapsed part keeps what the user wrote and the agent's final answer, and drops the tool calls,
tool results and reasoning in between; a short Polish note added to the user's message names the tools and files used,
so the agent can read a file again when it needs it (restorable compression: the files stay in the chat's /praca). The
latest part stays whole unless the history does not fit otherwise; ``force`` collapses every part (the engine's second
attempt after an overflow).

The shortened history goes into the turn and comes back with the turn's messages, so it is what the chat keeps: the
next turn starts from it and the cached prompt prefix stays the same until the history grows past the threshold
again. The full earlier conversation of each turn stays in that turn's run folder (``messages_in.json``,
``messages_out.json``, the trace).

Message shapes (SDK 0.2.0): ``{"id", "role", "content": [blocks], "ts", …}``; blocks ``text`` {text}, ``thinking``
{thinking}, ``tool_use`` {id, name, input}, ``tool_result`` {tool_use_id, name, content}. Plain functions, unit-tested.
"""

from __future__ import annotations

import json
import math
from typing import Optional

CHARS_PER_TOKEN = 3.5  # pilot chat of 2026-11-24: 3.4–4.1 characters of message JSON per prompt token
HIGH_SHARE = 0.5  # shorten when the history passes this share of the input budget …
LOW_SHARE = 0.25  # … down to this share
MAX_PATHS = 8
MAX_PATH_CHARS = 160
NOTE_PREFIX = "[Hapilot: skrót wcześniejszej części rozmowy]"


def estimate_tokens(messages: list) -> int:
    """A cautious token estimate of messages from their JSON size."""
    if not messages:
        return 0
    return math.ceil(len(json.dumps(messages, ensure_ascii=False)) / CHARS_PER_TOKEN)


def input_budget(context_window: int, max_output: int) -> int:
    """The tokens a request may use: the window minus what the reply may need."""
    return max(1024, int(context_window) - max(0, int(max_output)))


def _blocks(message: dict) -> list:
    content = message.get("content")
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return []


def is_prompt(message: dict) -> bool:
    """A message the user wrote (not a tool result): a part of the conversation starts here."""
    if message.get("role") != "user":
        return False
    blocks = _blocks(message)
    return any(b.get("type") == "text" for b in blocks) and not any(b.get("type") == "tool_result" for b in blocks)


def parts(messages: list) -> list[tuple[int, int]]:
    """[start, end) of each part: a user's message and everything up to the next one."""
    starts = [i for i, m in enumerate(messages) if isinstance(m, dict) and is_prompt(m)]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    return [(s, e) for s, e in zip(starts, starts[1:] + [len(messages)]) if e > s]


def _paths(value, found: list) -> None:
    """File paths named in a tool call's input (``path``, ``file_name``, ``files``)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("path", "file_name") and isinstance(item, str) and item.strip():
                found.append(item.strip())
            elif key == "files" and isinstance(item, list):
                for f in item:
                    if isinstance(f, str) and f.strip():
                        found.append(f.strip())
                    elif isinstance(f, dict):
                        _paths(f, found)
            elif isinstance(item, (dict, list)):
                _paths(item, found)
    elif isinstance(value, list):
        for item in value:
            _paths(item, found)


def _note(tools: dict, paths: list, chars: int) -> str:
    used = ", ".join(f"{name} ×{n}" for name, n in sorted(tools.items(), key=lambda kv: (-kv[1], kv[0])))
    unique = list(dict.fromkeys(p if len(p) <= MAX_PATH_CHARS else p[:MAX_PATH_CHARS] + "…" for p in paths))
    lines = [f"{NOTE_PREFIX} Szczegóły pracy z tej części rozmowy (wywołania narzędzi, ich wyniki i notatki robocze, "
             f"ok. {chars} znaków) usunięto z historii, żeby rozmowa mieściła się w pamięci modelu."]
    if used:
        lines.append(f"Użyte narzędzia: {used}.")
    if unique:
        shown = ", ".join(unique[:MAX_PATHS]) + (f" (i {len(unique) - MAX_PATHS} innych)" if len(unique) > MAX_PATHS else "")
        lines.append(f"Pliki: {shown}.")
    lines.append("Jeśli treść jest znów potrzebna, odczytaj plik ponownie albo uruchom narzędzie jeszcze raz.")
    return " ".join(lines)


WORK = ("tool_use", "tool_result", "thinking", "reasoning", "redacted_thinking")


def collapse(part: list) -> list:
    """One part of the conversation without its tool work: the user's message with a note of the tools and files
    used (in the user's message, so the model does not learn to write such notes itself), and the agent's last answer
    (its text only; none when the turn ended without one). A part without tool work or reasoning comes back as is."""
    if not any(b.get("type") in WORK for m in part for b in _blocks(m)):
        return list(part)
    tools: dict[str, int] = {}
    paths: list[str] = []
    for m in part:
        for b in _blocks(m):
            if b.get("type") == "tool_use":
                name = str(b.get("name") or "narzędzie")
                tools[name] = tools.get(name, 0) + 1
                _paths(b.get("input"), paths)
    prompt = part[0] if is_prompt(part[0]) else None
    last = next((m for m in reversed(part) if m.get("role") == "assistant"), None)
    texts = [b for b in _blocks(last) if b.get("type") == "text" and str(b.get("text") or "").strip()] if last else []
    answer = {**last, "content": texts} if texts else None
    kept_chars = sum(len(json.dumps(m, ensure_ascii=False)) for m in (prompt, answer) if m is not None)
    note = {"type": "text", "text": _note(tools, paths, max(0, len(json.dumps(part, ensure_ascii=False)) - kept_chars))}
    if prompt is not None:
        user = {**prompt, "content": [b for b in _blocks(prompt) if not str(b.get("text", "")).startswith(NOTE_PREFIX)]
                + [note]}
    else:  # a history that does not start with the user's message (not seen in practice)
        user = {"id": f"{part[0].get('id') or 'hapilot'}-skrot", "role": "user", "content": [note]}
        if "ts" in part[0]:
            user["ts"] = part[0]["ts"]
    return [user] + ([answer] if answer else [])


def fit_history(messages: Optional[list], context_window: int, max_output: int, *,
                force: bool = False) -> tuple[list, dict]:
    """The history to send with the next turn, and what was done: {"before", "after", "budget", "collapsed"} (token
    estimates; ``collapsed`` = parts shortened). Below the threshold the history comes back unchanged."""
    messages = [m for m in (messages or []) if isinstance(m, dict)]
    budget = input_budget(context_window, max_output)
    before = estimate_tokens(messages)
    info = {"before": before, "after": before, "budget": budget, "collapsed": 0}
    if not messages or (not force and before <= budget * HIGH_SHARE):
        return messages, info
    spans = parts(messages)
    pieces = [messages[s:e] for s, e in spans]
    target = 0 if force else budget * LOW_SHARE
    order = list(range(len(pieces) - 1)) + [len(pieces) - 1]  # oldest first, the latest part last
    for n, i in enumerate(order):
        if n == len(order) - 1 and not force and estimate_tokens([m for p in pieces for m in p]) <= budget * HIGH_SHARE:
            break  # the latest part stays whole when the rest is enough
        shorter = collapse(pieces[i])
        if shorter != pieces[i]:
            pieces[i] = shorter
            info["collapsed"] += 1
        if not force and estimate_tokens([m for p in pieces for m in p]) <= target:
            break
    result = [m for p in pieces for m in p]
    info["after"] = estimate_tokens(result)
    return result, info
