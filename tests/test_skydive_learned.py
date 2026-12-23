"""Fork: learned routines (skydive/learned.py) on a recorded fixture app.
The second run of the same request makes no planner call, each replayed step
is gated and verified, and a changed app hands off to the planner."""

import asyncio
import json
from contextlib import nullcontext
from pathlib import Path

from freefall.act.executor import ExecResult
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.decide.fake import FakeDecider
from freefall.elements import ElementStore
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.skydive.ax_first import PROBLEM
from freefall.skydive.fixture_app import FixtureSink, FixtureTask
from freefall.skydive.learned import ANSWER_NOW, RoutineBook, asks_answer

TASKS = Path(__file__).resolve().parents[1] / "benchmarks" / "fixtures" / "tasks"


def run(task, book, *, script=None, confirm=None, decider=None, mutate=None, errors=None):
    clock = SessionClock()
    ring, elements = FrameRing(), ElementStore()
    if mutate:
        mutate(task)
    sink = FixtureSink(task, ring, elements, clock)
    if errors:
        execute = sink.execute

        async def refusing(cmd, frame):
            error = errors.get(cmd.raw)
            return ExecResult(cmd, error=error) if error else await execute(cmd, frame)

        sink.execute = refusing
    provider = FakeProvider(script=script or ["\n".join(t) + "\n" for t in task.plan])
    decider = decider or FakeDecider({"risk": 0, "step_done": 0.95})
    gate = SafetyGate(decider, live=True, confirm=confirm)
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=sink,
        gate=gate,
        clock=clock,
        killswitch=sink.killswitch,
        config=BrainConfig(dry_run=False, max_turns=8, learned_routines=True, early_done_threshold=None,
                           app_response_timeout_s=0.3),
        printer=lambda m: None,
        elements=elements,
    )
    brain.acting = lambda: nullcontext()
    brain.routines = book
    result = asyncio.run(brain.run(task.request))
    return result, provider, sink, decider


def test_second_run_replays_with_no_planner_call():
    book = RoutineBook()
    task = FixtureTask.load(TASKS / "search.json")
    r1, p1, s1, _ = run(task, book)
    assert r1.status == "done" and len(p1.calls) == 4 and book.lookup(task.request)
    r2, p2, s2, d2 = run(FixtureTask.load(TASKS / "search.json"), book)
    assert r2.status == "done" and r2.summary == "Routine finished"
    assert len(p2.calls) == 0
    assert s2.acted == s1.acted and s2.screen == "s2"


def test_typing_into_a_non_search_field_is_never_learned():
    book = RoutineBook()
    task = FixtureTask.load(TASKS / "compose.json")
    r1, *_ = run(task, book, confirm=lambda c, v: asyncio.sleep(0, True))
    assert r1.status == "done" and book.lookup(task.request) is None


def test_a_changed_app_hands_off_to_the_planner():
    book = RoutineBook()
    run(FixtureTask.load(TASKS / "settings.json"), book)

    def rename(task):  # the app renamed the Bluetooth sidebar button
        for el in task.screens["s0"]:
            if el["title"] == "Bluetooth":
                el["title"] = "Bluetooth & Devices"

    task = FixtureTask.load(TASKS / "settings.json")
    r2, p2, s2, _ = run(task, book, mutate=rename, script=["press #32\n", "press #36\n", 'done "on"\n'])
    assert len(p2.calls) >= 1  # the planner took over
    told = "\n".join(m.content for m in p2.calls[0]["messages"])
    assert "Learned routine: 0 of 2 actions already completed" in told


def test_a_replayed_step_is_still_gated():
    book = RoutineBook()
    task = FixtureTask.load(TASKS / "menu.json")
    run(task, book)
    asked = []

    async def no(cmd, verdict):
        asked.append(cmd.raw)
        return False

    r2, p2, s2, _ = run(FixtureTask.load(TASKS / "menu.json"), book, confirm=no, decider=FakeDecider({"risk": 4}))
    assert asked == ["press #40"] and r2.status == "stopped" and s2.acted == []


def test_a_prompt_over_the_button_of_a_learned_task_goes_to_the_planner():
    """Live run on 6592999: the second run of a task replayed `press #12` under a prompt and ended as "routine action refused"."""
    book = RoutineBook()
    run(FixtureTask.load(TASKS / "menu.json"), book)
    asks = "prompt_covers: \u201cMarkerApp\u201d would like to access files in your Documents folder."
    task = FixtureTask.load(TASKS / "menu.json")
    r2, p2, s2, _ = run(task, book, script=["press #40\n"] * 3, errors={"press #40": asks})
    assert r2.status == "stopped" and "MarkerApp" in r2.summary and "covers" in r2.summary, r2
    told = "\n".join(m.content for m in p2.calls[0]["messages"])
    assert "covers all of that control" in told and "nothing on the screen changed" not in told and s2.acted == []


def test_a_step_that_changes_nothing_stops_the_replay():
    book = RoutineBook()
    run(FixtureTask.load(TASKS / "menu.json"), book)

    def dead(task):  # File no longer opens its menu
        task.transitions = [t for t in task.transitions if t["target"] != "File"]

    r2, p2, s2, _ = run(FixtureTask.load(TASKS / "menu.json"), book, mutate=dead, script=['done "gave up"\n'])
    told = "\n".join(m.content for m in p2.calls[0]["messages"])
    assert "No visible change near the click (press #40)" in told
    assert s2.acted.count("press File") == 1  # not repeated blind


def test_book_file_is_private(tmp_path):
    path = tmp_path / "d" / "learned.json"
    book = RoutineBook(path)
    run(FixtureTask.load(TASKS / "settings.json"), book)
    assert (path.stat().st_mode & 0o777) == 0o600
    assert RoutineBook(path).lookup("turn on bluetooth in settings") is not None
    assert json.loads(path.read_text())[0]["request"] == "turn on bluetooth in settings"


# ------------------------------------------------------------- a request that wants an answer
def ask(task, request):
    task.request = request
    return task


def test_a_question_replays_the_steps_and_is_answered_from_the_screen_now():
    book = RoutineBook()
    q = "Turn on bluetooth in settings and tell me its state"

    def load():
        return ask(FixtureTask.load(TASKS / "settings.json"), q)

    r1, _, s1, _ = run(load(), book)
    assert r1.status == "done" and book.lookup(q)
    r2, p2, s2, _ = run(load(), book, script=['done "It is on, seen now"\n'])
    assert r2.status == "done" and r2.summary == "It is on, seen now"
    assert len(p2.calls) == 1 and s2.acted == s1.acted  # the steps ran once, without the model
    told = "\n".join(m.content for m in p2.calls[0]["messages"])
    assert "read it now and answer from it alone" in told and "2 of 2 actions already completed" in told
    assert PROBLEM.search(ANSWER_NOW)  # skydive/ax_first.py: this turn gets a picture, not only the element list


def test_a_run_that_reported_something_is_never_just_finished():
    book = RoutineBook()
    task = FixtureTask.load(TASKS / "settings.json")
    task.plan[-1] = ['done "Bluetooth is on: 3 devices"']
    run(task, book)
    r2, p2, *_ = run(FixtureTask.load(TASKS / "settings.json"), book, script=['done "On: 4 devices"\n'])
    assert r2.summary == "On: 4 devices" and len(p2.calls) == 1


def test_what_asks_for_an_answer():
    for q in ("open Hours and tell me the first line", "what is on screen", "is it on?", "buka Menu dan sebutkan harganya"):
        assert asks_answer(q), q
    for q in ("turn on bluetooth in settings", "open the File menu and save", "search for cats"):
        assert not asks_answer(q), q


def test_a_repeated_request_is_not_shown_its_own_old_answer():
    from types import SimpleNamespace

    from test_server import client

    async def go():
        async with client("dry-run") as (_, s):
            s.memory = "on"
            for i, (title, answer) in enumerate([("Tell me the first line.", "OLD-LINE"), ("open Mail", "MAIL-DONE")]):
                s.remember(SimpleNamespace(id=i, title=title), answer)
            again = "\n".join(s.brain(planning=True, asked="tell me the  first line").hints)
            other = "\n".join(s.brain(planning=True, asked="read that again").hints)
            return again, other

    again, other = asyncio.run(go())
    assert "OLD-LINE" not in again and "MAIL-DONE" in again and "OLD-LINE" in other


def test_a_last_step_that_changed_nothing_is_not_said_to_have_worked():
    """F7: the planner was told "No visible change" and "all worked" about the same steps."""
    book = RoutineBook()
    q = "Turn on bluetooth in settings and tell me its state"
    run(ask(FixtureTask.load(TASKS / "settings.json"), q), book)
    task = ask(FixtureTask.load(TASKS / "settings.json"), q)

    def dead(t):
        t.transitions = t.transitions[:-1]

    r, p, *_ = run(task, book, mutate=dead, script=['done "It is off"\n'])
    told = "\n".join(m.content for m in p.calls[0]["messages"])
    assert "No visible change" in told
    assert "all worked" not in told and "2 of 2 actions already completed" not in told
