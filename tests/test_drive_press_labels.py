"""A press carries the label the planner means, and a learned routine holds no slips.

Live, 23 Dec 2026, Calculator: the planner pressed #8 and #18 where it meant "4" (#11). The numbers were
the same in every table; it had counted on from 1, 2, 3 = #15, #16, #17. One run's slip and its repair
(delete, delete, clear) were then learned and replayed three times."""

import asyncio

import pytest

from freefall.brain.prompt import ELEMENT_PROMPT
from freefall.commands import Command, LineParser, Rejected, parse_line
from freefall.elements import parse_table
from freefall.skydive.learned import RoutineBook
from freefall.tasks.routines import Recording

KEYS = [
    (4, "All Clear"),
    (7, "7"),
    (8, "8"),
    (10, "Multiply"),
    (11, "4"),
    (12, "5"),
    (15, "1"),
    (16, "2"),
    (17, "3"),
    (18, "Add"),
]


def table(*extra):
    els = [dict(n=n, role="AXButton", label=t, x=n, y=n, w=5, h=5) for n, t in KEYS]
    return parse_table(dict(table="t", frame_seq=1, frame=[99, 99], elements=[*els, *extra]))


def parse(line, *extra):
    return parse_line(line, width=99, height=99, elements=table(*extra))


@pytest.mark.parametrize("line", ['press #8 "4"', 'press #18 "4"', 'press #11 "4"', 'click #11 "4"', 'press #99 "4"'])
def test_the_label_decides(line):
    cmd = parse(line)
    assert (
        isinstance(cmd, Command)
        and cmd.raw == "press #11"
        and cmd.args["el"] == 11
        and cmd.args["element"]["label"] == "4"
    )


def test_a_label_no_or_two_controls_have_presses_nothing_and_ends_the_reply():
    twin = dict(n=30, role="AXButton", label="4", x=60, y=60, w=5, h=5)
    for line, extra in (('press #8 "9"', ()), ('press #8 "4"', (twin,))):
        got = parse(line, *extra)
        assert isinstance(got, Rejected) and '"8"' in got.reason
    assert parse('press #30 "4"', twin).args["el"] == 30  # the number tells the two apart


@pytest.mark.parametrize("line", ["press #11", 'press #4 "all clear"', 'press #4 "All Clear button"', 'focus #7 "7"'])
def test_no_label_or_a_loose_one_keeps_the_number(line):
    assert parse(line).args["el"] == int(line.split("#")[1].split()[0])


def test_the_client_never_gets_the_label_and_the_planner_sees_what_ran():
    cmd = parse('press #8 "4"')
    assert cmd.raw == "press #11" and cmd.as_written == 'press #11 "4"'


def test_a_whole_sum_is_pressed_as_meant():
    text = "".join(f'press #{n} "{t}"\n' for n, t in [(15, "1"), (16, "2"), (17, "3"), (18, "4"), (10, "Multiply")])
    got = [c for line in text.splitlines(True) for c in LineParser(width=99, height=99, elements=table()).feed(line)]
    assert [c.raw for c in got] == ["press #15", "press #16", "press #17", "press #11", "press #10"]


def test_the_planner_is_asked_for_the_label():
    assert 'press #N "label"' in ELEMENT_PROMPT


# ----------------------------------------------------------------- routines
def record(*names):
    t = table(
        dict(n=3, role="AXButton", label="Delete", x=3, y=3, w=5, h=5),
        dict(n=22, role="AXButton", label="Equals", x=22, y=22, w=5, h=5),
    )
    by = {el["label"]: n for n, el in t.elements.items()}
    rec = Recording("In Calculator work out 12 times 5", "Calculator")
    for name in names:
        rec.acknowledge(parse_line(f"press #{by[name]}", width=99, height=99, elements=t))
    return RoutineBook().learn(rec, "done")


def test_a_clean_run_is_learned():
    assert record("All Clear", "1", "2", "Multiply", "5", "Equals") is not None


def test_a_run_that_repaired_a_slip_is_not_learned():
    assert record("All Clear", "1", "2", "3", "Delete", "Multiply", "5", "Equals") is None
    assert record("All Clear", "1", "8", "All Clear", "1", "2", "Multiply", "5", "Equals") is None


@pytest.mark.parametrize("line", ["press delete", "press backspace", "press cmd+z"])
def test_a_repair_with_a_key_is_not_learned(line):
    rec = Recording("In Calculator work out 12 times 5", "Calculator")
    rec.acknowledge(parse("press #15"))
    rec.acknowledge(parse_line(line))
    assert RoutineBook().learn(rec, "done") is None


@pytest.mark.parametrize("turns", [["press #1", "press #2"], ["press #1", "inspect 1 1 20 20", "press #2"]])
def test_a_failed_line_or_a_look_in_between_is_not_learned(turns):
    """A line that failed and was done another way, and an answer read before the last step."""
    from test_brain import make
    from freefall.elements import ElementStore

    ok = len(turns) == 2
    for fail in [False, True] if ok else [False]:
        brain, _, backend, _ = make(
            ["\n".join(turns) + "\n", 'done "x"\n'],
            dry_run=False,
            max_turns=4,
            verify_done=False,
            learned_routines=True,
        )
        brain.elements = ElementStore()
        els = [dict(n=n, role="AXButton", title=f"B{n}", x=20 * n, y=20, w=9, h=9) for n in (1, 2)]
        f = brain.ring.newest()
        size = [f.width, f.height] if f else [1280, 800]
        brain.elements.put(parse_table(dict(table="t", frame_seq=1, frame=size, elements=els)))
        brain.routines = RoutineBook()
        run, seen = brain.executor.execute, []

        async def execute(cmd, frame, fail=fail, run=run, seen=seen):
            from freefall.act.executor import ExecResult

            seen.append(cmd.raw)
            return ExecResult(cmd, error="stale_target" if fail and len(seen) == 1 else None)

        brain.executor.execute = execute
        brain._stop_on_refused = lambda *a: None
        asyncio.run(brain.run("press both"))
        assert (brain.routines.lookup("press both") is not None) is (ok and not fail), seen
