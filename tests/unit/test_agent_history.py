"""The v3 chat history fitted to the model's window (src/agent_history.py): parts of the conversation, collapsing a
part (user's message + note, agent's last answer), the thresholds, the latest part, force, idempotence. Message shapes
as the SDK 0.2.0 writes them (checked on the pilot's run folders: block keys only)."""

import json

from src.agent_history import (CHARS_PER_TOKEN, NOTE_PREFIX, collapse, estimate_tokens, fit_history, input_budget,
                               is_prompt, parts)


def user(text, i):
    return {"id": f"u{i}", "role": "user", "content": [{"type": "text", "text": text}], "ts": i}


def assistant(blocks, i):
    return {"id": f"a{i}", "role": "assistant", "content": blocks, "ts": i, "metrics": {"inputTokens": 1}}


def tool_use(name, input_, i):
    return {"type": "tool_use", "id": f"t{i}", "name": name, "input": input_}


def tool_result(content, name, i):
    return {"id": f"r{i}", "role": "user", "ts": i,
            "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "name": name, "content": content}]}


def turn(n, body_chars=2000, answer=True):
    """One job: the user's message, the agent writes a file and runs a command, then answers."""
    k = n * 10
    msgs = [
        user(f"Zadanie {n}", k),
        assistant([{"type": "thinking", "thinking": "myślę"},
                   tool_use("editor", {"path": f"/praca/wyniki/plik{n}.tex", "new_text": "x" * body_chars}, k + 1)],
                  k + 1),
        tool_result("Plik zapisany", "editor", k + 1),
        assistant([tool_use("read_files", {"files": [f"/praca/zalaczniki/dane{n}.txt"]}, k + 2)], k + 2),
        tool_result([{"query": f"/praca/zalaczniki/dane{n}.txt", "result": "y" * body_chars, "success": True}],
                    "read_files", k + 2),
    ]
    if answer:
        msgs.append(assistant([{"type": "text", "text": f"Gotowe: plik{n}.tex"}], k + 3))
    return msgs


def test_estimate_and_budget():
    msgs = turn(1)
    assert estimate_tokens(msgs) == -(-len(json.dumps(msgs, ensure_ascii=False)) // CHARS_PER_TOKEN)
    assert estimate_tokens([]) == 0
    assert input_budget(65536, 16000) == 49536
    assert input_budget(2000, 16000) == 1024


def test_parts_start_at_the_users_messages_not_at_tool_results():
    history = turn(1) + turn(2)
    assert [is_prompt(m) for m in history].count(True) == 2
    assert parts(history) == [(0, 6), (6, 12)]
    assert parts([assistant([{"type": "text", "text": "x"}], 0)] + turn(1)) == [(0, 1), (1, 7)]
    assert is_prompt({"role": "user", "content": "tekst"})


def test_collapse_keeps_the_question_and_the_answer_and_names_tools_and_files():
    short = collapse(turn(1))
    assert [m["role"] for m in short] == ["user", "assistant"]
    question, answer = short
    assert question["id"] == "u10" and question["content"][0]["text"] == "Zadanie 1"
    note = question["content"][-1]["text"]
    assert note.startswith(NOTE_PREFIX)
    assert "editor ×1" in note and "read_files ×1" in note
    assert "/praca/wyniki/plik1.tex" in note and "/praca/zalaczniki/dane1.txt" in note
    assert answer == {**turn(1)[-1], "content": [{"type": "text", "text": "Gotowe: plik1.tex"}]}
    assert "x" * 100 not in json.dumps(short) and "y" * 100 not in json.dumps(short)
    assert collapse(short) == short  # nothing left to collapse


def test_collapse_of_a_turn_without_an_answer_keeps_only_the_question():
    short = collapse(turn(1, answer=False))
    assert [m["id"] for m in short] == ["u10"]
    assert short[0]["content"][-1]["text"].startswith(NOTE_PREFIX)


def test_below_half_of_the_budget_nothing_changes():
    history = turn(1) + turn(2)
    out, info = fit_history(history, 65536, 16000)
    assert out == history
    assert info == {"before": estimate_tokens(history), "after": estimate_tokens(history), "budget": 49536,
                    "collapsed": 0}


def test_oldest_parts_go_first_down_to_a_quarter_and_the_latest_stays_whole():
    history = turn(1, 20000) + turn(2, 20000) + turn(3, 20000) + turn(4, 3000)
    budget = 49536
    assert estimate_tokens(history) > budget / 2
    out, info = fit_history(history, 65536, 16000)
    assert info["collapsed"] == 3 and info["after"] <= budget / 4 < info["before"]
    assert out[-6:] == turn(4, 3000)  # the latest part is untouched
    assert sum(1 for m in out if is_prompt(m)) == 4  # every question is kept
    # stable: the shortened history does not shrink again on the next turn
    again, info2 = fit_history(out, 65536, 16000)
    assert again == out and info2["collapsed"] == 0


def test_only_as_many_old_parts_as_needed():
    history = turn(1, 45000) + turn(2, 2000) + turn(3, 2000)
    assert estimate_tokens(history) > 49536 / 2
    out, info = fit_history(history, 65536, 16000)
    assert info["collapsed"] == 1
    assert out[2:] == turn(2, 2000) + turn(3, 2000)


def test_the_latest_part_is_collapsed_too_when_the_rest_is_not_enough():
    history = turn(1, 1000) + turn(2, 90000, answer=False)  # e.g. a turn that failed on a huge read
    out, info = fit_history(history, 65536, 16000)
    assert info["collapsed"] == 2 and info["after"] < 49536 / 2
    assert [m["id"] for m in out] == ["u10", "a13", "u20"]


def test_force_collapses_everything():
    history = turn(1) + turn(2)
    out, info = fit_history(history, 65536, 16000, force=True)
    assert info["collapsed"] == 2
    assert [m["role"] for m in out] == ["user", "assistant", "user", "assistant"]


def test_empty_and_odd_input():
    assert fit_history(None, 65536, 16000)[0] == []
    out, info = fit_history(["x", turn(1)[0]], 65536, 16000, force=True)
    assert out == [turn(1)[0]] and info["collapsed"] == 0
