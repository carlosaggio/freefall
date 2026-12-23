"""Drive: a number in the answer counts only once the app has shown it (skydive/done_check.py).

Live, 23 Dec 2026: asked for two sums, a run did the first and wrote done with both results. The done turn did
not act, so nothing looked, and the half run was learned and replayed three times."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from freefall.brain.prompt import DRIVE_HINT
from freefall.commands import parse_line
from freefall.skydive import done_check
from freefall.skydive.learned import ANSWER_NOW

from brain_host import as_brain_host
from test_background_recovery import planner
from test_drive_element_recovery import H, W, _drive_session, frame
from test_server import ack, send

TASK = "In Calculator compute 1234*5678, then 99*88"
FIRST = ['press #2 "1"', 'press #3 "="']
SECOND = ['press #4 "9"', 'press #3 "="']
BOTH = 'done "1234 × 5678 = 7,006,652 and 99 × 88 = 8,712"'
ONE, TWO = "1.234×5.678 7.006.652", "99×88 8.712"


def calc(monkeypatch, tmp_path, turns, shows, *, task=TASK, times=1, named=True):
    """`shows[i]`: what the display says after the i-th line that acts (the last one stays). `named=False`: an app
    whose keys have no names, so every turn gets the picture."""
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, turns, seen)

    def table(seq, value):
        els = [dict(role="AXStaticText", value=value)] + [
            dict(role="AXButton", title=t if named else "") for t in "1=9+"
        ]
        els = [dict(e, n=i, x=10 * i, y=10, w=8, h=8) for i, e in enumerate(els, 1)]
        return dict(table=f"t{seq}", frame_seq=seq, frame=[W, H], elements=els)

    async def go():
        runs, seq = [], 17
        async with _drive_session() as (ws, s):
            s.cfg.provider, s.cfg.drive_allowed = "openrouter:test/planner", True
            await send(ws, "ax.elements", **table(17, ""))
            await asyncio.sleep(0.05)
            for _ in range(times):
                left, value = list(shows), ""
                d = await s.call("run_task", text=task, mode="drive", screenshots=str(tmp_path))
                async with asyncio.timeout(20):
                    while True:
                        e = json.loads(await ws.recv())
                        if e["type"] == "computer.commands":
                            c = e["data"]["cmds"][0]
                            await ack(ws, c)
                            if c["line"].startswith("done"):
                                continue
                            value = left.pop(0) if left else value
                            seq += 1
                            await ws.send(frame(seq, (seq * 37 % 255,) * 3))
                            await send(ws, "media.frame.meta", seq=seq, display=7)
                            await send(ws, "ax.elements", **table(seq, value))
                        elif e["type"] == "task.updated" and e["data"].get("state") in ("done", "stopped"):
                            break
                runs.append(json.loads(open(d["screenshots"] + "/run.json").read()))
            return runs, s.routine_book

    runs, book = asyncio.run(go())
    return runs, [c for _, c in seen], book


@pytest.mark.parametrize("last", [[BOTH], ['press #5 "+"', BOTH]])
def test_a_sum_that_was_never_done_is_no_success(monkeypatch, tmp_path, last):
    [r], told, book = calc(monkeypatch, tmp_path, [FIRST, last, [BOTH]], ["1.234", ONE])
    assert len(told) == 3 and "has not shown 8,712 in this task" in told[2] and "7,006,652 or" not in told[2]
    assert r["status"] == "unverified" and "8,712: this number was not read from the screen" in str(r)
    assert book.lookup(TASK) is None


def test_told_what_is_missing_it_does_the_rest(monkeypatch, tmp_path):
    [r], told, book = calc(monkeypatch, tmp_path, [FIRST, [BOTH], [*SECOND, BOTH]], ["1.234", ONE, "99", TWO])
    assert r["status"] == "done" and len(told) == 3
    assert len(book.lookup(TASK).steps) == 4


def test_a_result_cleared_later_still_counts(monkeypatch, tmp_path):
    turns = [FIRST, SECOND, ['press #5 "+"'], [BOTH]]
    [r], told, _ = calc(monkeypatch, tmp_path, turns, ["1.234", ONE, "99", TWO, "0"])
    assert r["status"] == "done" and len(told) == 4


def test_a_result_seen_between_the_lines_of_one_turn_counts(monkeypatch, tmp_path):
    [r], told, _ = calc(monkeypatch, tmp_path, [[*FIRST, *SECOND, BOTH]], ["1.234", ONE, "99", TWO])
    assert r["status"] == "done" and len(told) == 1


def test_a_part_left_out_of_the_answer_gets_one_more_turn_and_is_not_learned(monkeypatch, tmp_path):
    half = 'done "1234 × 5678 = 7,006,652"'
    [r], told, book = calc(monkeypatch, tmp_path, [FIRST, [half], [half]], ["1.234", ONE])
    assert len(told) == 3 and "could not see 99 or 88" in told[2] and "do not repeat anything already done" in told[2]
    assert book.lookup(TASK) is None


def test_a_result_only_the_picture_shows(monkeypatch, tmp_path):
    says = 'done "12 × 7 = 84 (read in the picture)"'
    task = "In Calculator compute 12*7"
    [r], told, book = calc(monkeypatch, tmp_path, [FIRST, ['done "84"'], [says]], [""], task=task, named=False)
    assert r["status"] == "done" and "read in the picture" in r["summary"] and "read in the picture" in told[2]
    assert book is None or book.lookup(task) is None


def test_an_app_that_shows_no_text_ends_unverified(monkeypatch, tmp_path):
    [r], _, _ = calc(
        monkeypatch, tmp_path, [FIRST, ['done "84"']], [""], task="In Calculator compute 12*7", named=False
    )
    assert r["status"] == "unverified"


def test_without_a_picture_nothing_was_read_in_it(monkeypatch, tmp_path):
    says = 'done "84 (read in the picture)"'
    [r], told, _ = calc(monkeypatch, tmp_path, [FIRST, [says], [says]], ["1", "2"], task="In Calculator compute 12*7")
    assert "no screenshot" in told[1] and "has not shown 84" in told[2]


def test_a_learned_half_is_forgotten(monkeypatch, tmp_path):
    from freefall.skydive.learned import RoutineBook
    from freefall.tasks.routines import Routine, Step

    half = Routine(TASK, "Calculator", (Step("press", "AXButton", "1"), Step("press", "AXButton", "=")))
    monkeypatch.setattr(RoutineBook, "lookup", lambda self, request: self.routines.get("x"))
    forgot = []
    monkeypatch.setattr(RoutineBook, "forget", lambda self, request: forgot.append(request))
    init = RoutineBook.__init__

    def with_half(self, *a):
        init(self, *a)
        self.routines["x"] = half
        self.answered.add(" ".join(TASK.split()).casefold())

    monkeypatch.setattr(RoutineBook, "__init__", with_half)
    [r], told, _ = calc(monkeypatch, tmp_path, [[BOTH], [*SECOND, BOTH]], ["1.234", ONE, "99", TWO])
    assert ANSWER_NOW in told[0] and "do that part first" in ANSWER_NOW
    assert r["status"] == "done" and forgot == [TASK]


# ------------------------------------------------------------------ the rule
def table(*values):
    return SimpleNamespace(elements={i: dict(role="AXStaticText", value=v) for i, v in enumerate(values)})


@pytest.mark.parametrize(
    "answer, shown, missing",
    [
        ("7,006,652", "7.006.652", []),
        ("7 006 652", "7\u00a0006\u00a0652", []),
        ("7006652", "7'006'652", []),
        ("rooms 12 and 34", "rooms 12 34", []),
        ("at 07:30", "at 7:30", []),
        ("652", "7.006.652", ["652"]),
        ("84 and 85", "84", ["85"]),
        ("3 of 5", "", []),
    ],
)
def test_numbers_are_compared_whole_whatever_their_separators(answer, shown, missing):
    seen = done_check.Seen()
    seen.table(table(shown))
    assert seen.missing(answer, "x") == missing


def test_what_a_task_left_out():
    seen = done_check.Seen()
    assert seen.left_out("compute 1234*5678 and 99*88") == []  # nothing seen at all says nothing
    seen.line(parse_line('type "1234*5678"'))
    assert seen.left_out("compute 1234*5678 and 99*88") == ["99", "88"]
    assert seen.left_out("open http://127.0.0.1:3978/a and type 1234") == []


def test_the_prompt_asks_for_results_the_app_has_shown():
    assert "only once the app has shown it" in DRIVE_HINT and "every part of the task" in DRIVE_HINT
    assert "a sum you can work out" not in DRIVE_HINT
