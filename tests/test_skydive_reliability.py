"""Fork: reliability guards (skydive/guard.py), AX-first planning
(skydive/ax_first.py) and their hooks in the brain. No screen, no model."""

import asyncio

from freefall.decide.fake import FakeDecider
from freefall.elements import ElementStore, ElementTable
from freefall.skydive import guard
from freefall.skydive.ax_first import AxFirstPolicy, TEXT_ONLY_NOTE
from freefall.types import Frame
from test_brain import DISPLAY, make

EL = {
    1: {"n": 1, "role": "AXSearchField", "title": "Search", "x": 40, "y": 120, "w": 600, "h": 40},
    2: {"n": 2, "role": "AXButton", "title": "Search", "x": 660, "y": 120, "w": 120, "h": 40},
    3: {"n": 3, "role": "AXLink", "title": "Pricing", "x": 40, "y": 300, "w": 100, "h": 20},
    4: {"n": 4, "role": "AXButton", "title": "Send", "x": 900, "y": 700, "w": 80, "h": 30},
}


def table(els=EL, seq=1):
    return ElementTable("t%d" % seq, seq, 1280, 831, dict(els))


# ---------------------------------------------------------------- takeover


def test_takeover_trips_past_five_points_and_stays_tripped():
    pos = [(100.0, 100.0)]
    g = guard.TakeoverGuard(lambda: pos[0])
    g.settle()
    pos[0] = (103.0, 103.0)  # 4.2 points: drift, not a takeover
    assert not g.moved()
    pos[0] = (106.0, 100.0)
    assert g.moved()
    pos[0] = (100.0, 100.0)
    assert g.moved()  # a takeover is not undone by moving back


def test_takeover_limits_follow_opensky():
    assert guard.LIMITS == {"sensitive": 5.0, "standard": 10.0, "controller": 16.0}


def test_brain_stops_when_the_user_moves_the_pointer():
    brain, provider, backend, _ = make(["click 10 10\n", "click 20 20\n", 'done "x"\n'], dry_run=False, early_done_threshold=None)
    pos = [(5.0, 5.0)]
    from freefall.skydive.guard import TakeoverGuard

    brain.takeover = TakeoverGuard(lambda: pos[0])
    stream = provider.stream

    def grab(messages, **kw):
        if len(provider.calls) == 1:
            pos[0] = (400.0, 400.0)  # the user grabs the mouse while the model plans turn 2
        return stream(messages, **kw)

    provider.stream = grab
    result = asyncio.run(brain.run("two clicks"))
    downs = sum(e.kind == "mouse_down" for e in backend.posted)
    assert downs == 1 and result.status == "stopped"
    assert guard.TAKEOVER in (result.summary or "")


# ---------------------------------------------------------- target re-check


def test_target_still_there_compares_role_name_and_place():
    a = EL[4]
    assert guard.target_still_there([a], [dict(a)])
    assert not guard.target_still_there([a], [dict(a, title="Delete")])
    assert not guard.target_still_there([a], [dict(a, x=a["x"] + 40)])
    assert not guard.target_still_there([a], [None])
    assert guard.target_still_there([], [])


def test_an_approved_click_whose_target_moved_is_refused():
    approved = []

    async def confirm(cmd, verdict):
        # While the user reads the prompt, the app swaps Send for Delete.
        brain.elements.put(table({**EL, 4: dict(EL[4], title="Delete all")}, seq=2))
        approved.append(cmd.raw)
        return True

    brain, provider, backend, _ = make(["press #4\n", 'done "x"\n'], dry_run=False, decider=FakeDecider({"risk": 4}))
    brain.elements = ElementStore()
    brain.elements.put(table())
    brain.gate.live, brain.gate.confirm = True, confirm
    result = asyncio.run(brain.run("send it"))
    assert approved == ["press #4"]
    assert not [e for e in backend.posted if e.kind == "mouse_down"]
    assert result.status == "stopped" and guard.TARGET_CHANGED in result.summary


def test_an_approved_click_on_an_unchanged_target_runs():
    async def confirm(cmd, verdict):
        brain.elements.put(table(seq=2))  # a fresh table, same contents
        return True

    brain, provider, backend, _ = make(["press #4\n", 'done "x"\n'], dry_run=False, decider=FakeDecider({"risk": 4}))
    brain.elements = ElementStore()
    brain.elements.put(table())
    brain.gate.live, brain.gate.confirm = True, confirm
    asyncio.run(brain.run("send it"))
    # It went on to the executor (this test client has no AX, so the executor names that).
    assert brain.confirmed == ["press #4 (error: element commands need a client with an element table)"]


# ------------------------------------------------ no visible change + retry


def test_no_visible_change_tells_the_model_in_opensky_words():
    brain, provider, backend, _ = make(
        ["click 10 10\n", 'done "x"\n'],
        dry_run=False,
        app_response_timeout_s=0.01,
        decider=FakeDecider({"risk": 0, "step_done": 0.9}),
        early_done_threshold=None,
    )
    asyncio.run(brain.run("click it"))
    told = provider.calls[1]["messages"][1].content
    assert "No visible change near the click (click 10 10)" in told
    assert "Do not repeat the click or assume it worked." in told


def test_one_bounded_retry_then_stop():
    brain, provider, backend, _ = make(
        ["click 10 10\n", "click 50 50\n", "click 10 10\n", "click 10 10\n", 'done "x"\n'],
        dry_run=False,
        app_response_timeout_s=0.01,
        decider=FakeDecider({"risk": 0, "step_done": 0.1}),
        early_done_threshold=None,
        max_turns=6,
    )
    result = asyncio.run(brain.run("click it"))
    downs = sum(e.kind == "mouse_down" for e in backend.posted)
    assert downs == 3  # 10,10 once, 50,50, 10,10 retried once; the third copy never ran
    assert result.status == "stopped" and guard.RETRY_SPENT in result.summary


def test_retry_budget():
    b = guard.RetryBudget()
    assert b.allows("x")
    b.record_no_change("x")
    assert b.allows("x")
    b.record_no_change("x")
    assert not b.allows("x")
    b.record_change("x")
    assert b.allows("x")


# ------------------------------------------------------------------ AX-first


def test_policy_needs_an_image_only_when_the_table_is_not_enough():
    p = AxFirstPolicy(refresh_every=4)
    t = table()
    assert p.needs_image(turn=2, task="search cats", table=t) == (False, "the element table names the targets")
    assert p.needs_image(turn=2, task="search cats", table=None)[0]
    assert p.needs_image(turn=2, task="click this", table=t)[0]
    assert p.needs_image(turn=2, task="search cats", table=table({1: EL[1]}))[0]
    assert p.needs_image(turn=2, task="search cats", table=t, feedback=["click 1 1 failed: x"])[0]
    assert p.needs_image(turn=5, task="search cats", table=t)[1] == "periodic check"
    assert p.needs_image(turn=2, task="search cats", table=t, zooms_pending=True)[0]
    trunc = table()
    trunc.truncated = True
    assert p.needs_image(turn=2, task="search cats", table=trunc)[0]


def test_brain_plans_on_text_when_ax_first_is_on():
    brain, provider, _, _ = make(['done "x"\n'], ax_first=True, verify_done=False)
    brain.elements = ElementStore()
    brain.elements.put(table(seq=brain.ring.newest().seq))
    asyncio.run(brain.run("search cats"))
    assert provider.calls[0]["images"] == 0
    assert TEXT_ONLY_NOTE in provider.calls[0]["messages"][1].content


def test_brain_still_sends_the_frame_with_ax_first_off():
    brain, provider, _, _ = make(['done "x"\n'], verify_done=False)
    brain.elements = ElementStore()
    brain.elements.put(table(seq=brain.ring.newest().seq))
    asyncio.run(brain.run("search cats"))
    assert provider.calls[0]["images"] == 1


def test_the_gate_still_sees_the_frame_on_a_text_only_turn():
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain, provider, _, _ = make(["press #2\n", 'done "x"\n'], decider=decider, ax_first=True, verify_done=False)
    brain.elements = ElementStore()
    brain.elements.put(table(seq=brain.ring.newest().seq))
    brain.gate.fast_path = False
    asyncio.run(brain.run("search cats"))
    assert provider.calls[0]["images"] == 0
    risk_calls = [c for c in decider.calls if "risk" in c["questions"]]
    assert risk_calls and all(c["images"] == 1 for c in risk_calls)


def test_batching_note_reaches_the_planner_only_when_on():
    from freefall.brain.loop import BATCH_NOTE

    on, p_on, _, _ = make(['done "x"\n'], batch_predictable=True, verify_done=False)
    off, p_off, _, _ = make(['done "x"\n'], verify_done=False)
    asyncio.run(on.run("x"))
    asyncio.run(off.run("x"))
    assert BATCH_NOTE in p_on.calls[0]["messages"][0].content
    assert BATCH_NOTE not in p_off.calls[0]["messages"][0].content


def _unused():
    return Frame, DISPLAY


def test_a_line_after_open_waits_for_the_app_to_show():
    import time as _t

    brain, provider, backend, _ = make(['open "Calculator"\nclick 10 10\n', 'done "x"\n'], dry_run=False, early_done_threshold=None)
    run = brain.executor.execute
    seen = {}

    async def execute(cmd, frame):
        if cmd.verb == "open":
            from freefall.act.executor import ExecResult

            async def show():
                await asyncio.sleep(0.3)
                brain.ring.push(Frame(b"\xff\xd8calc", 1280, 831, brain.clock.now(), display=DISPLAY))

            asyncio.ensure_future(show())
            seen["open"] = _t.monotonic()
            return ExecResult(cmd, posted_t=brain.clock.now())
        seen.setdefault("click", _t.monotonic())
        return await run(cmd, frame)

    brain.executor.execute = execute
    asyncio.run(brain.run("open Calculator"))
    assert seen["click"] - seen["open"] >= 0.25  # waited for the window, not the full 1.5 s cap
    assert seen["click"] - seen["open"] < 1.4


def test_background_bring_forward_question_gets_one_more_turn():
    # The recorded live run (21 Dec): open, then "bring it to the front", then the task ended with nothing done.
    script = [
        'open "Calculator"\n',
        'say "Calculator opened behind the other windows. Please bring it to the front so I can click its buttons."\n',
        'type "12*34"\npress return\n',
        'done "12 x 34 = 408"\n',
    ]
    brain, provider, backend, _ = make(script, dry_run=False, background=True, early_done_threshold=None, max_turns=6,
                                       decider=FakeDecider({"risk": 0, "step_done": 0.95}))
    result = asyncio.run(brain.run("open Calculator and compute 12 times 34"))
    assert result.status == "done"
    assert any(e.kind == "unicode" for e in backend.posted)
    told = provider.calls[2]["messages"][1].content
    assert "in Background mode it stays behind on purpose" in told


def test_outside_background_a_question_still_hands_over():
    brain, provider, backend, _ = make(['say "Please bring it to the front."\n', 'done "x"\n'], dry_run=False)
    assert asyncio.run(brain.run("x")).status == "asked"


# ---------------------------------------------------------------- batch of 21 Dec, from the clean mini run


def test_another_app_coming_forward_while_planning_stops_as_user_takeover():
    from freefall.skydive import guard as g

    brain, provider, backend, _ = make(["click 10 10\n", 'done "x"\n'], dry_run=False, early_done_threshold=None)
    fronts = iter(["Finder", "Google Chrome"])  # turn start reads Finder; the user brings Chrome forward
    brain.frontmost_app = lambda: next(fronts, "Google Chrome")
    result = asyncio.run(brain.run("list files"))
    assert result.status == "stopped" and g.FRONT_TAKEOVER in result.summary
    assert not [e for e in backend.posted if e.kind == "mouse_down"]


def test_the_same_app_in_front_runs_normally():
    brain, provider, backend, _ = make(["click 10 10\n", 'done "x"\n'], dry_run=False, early_done_threshold=None)
    brain.frontmost_app = lambda: "Finder"
    asyncio.run(brain.run("list files"))
    assert [e for e in backend.posted if e.kind == "mouse_down"]


def _refusing(brain):
    async def no(cmd, verdict):
        return False

    brain.gate.live, brain.gate.confirm = True, no


def test_recorded_go_to_folder_return_in_finder_is_allowed():
    # The clean mini run (21 Dec): open Finder, cmd+shift+g, type a path, Return refused as "focus unknown".
    script = ['open "Finder"\npress cmd+shift+g\ntype "~/dev/ed-platform/docs/research"\npress return\n', 'done "x"\n']
    brain, provider, backend, _ = make(script, dry_run=False, early_done_threshold=None)
    brain.frontmost_app = lambda: "Finder"
    _refusing(brain)
    brain.elements = ElementStore()
    brain.elements.put(ElementTable("g", 1, 1280, 831, {9: {"role": "AXTextField", "title": "Go to Folder", "x": 400, "y": 300, "w": 400, "h": 30}}))
    asyncio.run(brain.run("open Finder, go to ~/dev/ed-platform/docs/research"))
    assert any(c.startswith("press return (ok") for c in brain.confirmed)


def test_go_to_folder_return_without_the_sheet_in_ax_is_refused():
    script = ['open "Finder"\npress cmd+shift+g\ntype "~/dev/ed-platform/docs/research"\npress return\n', 'done "x"\n']
    brain, provider, backend, _ = make(script, dry_run=False, early_done_threshold=None)
    brain.frontmost_app = lambda: "Finder"
    _refusing(brain)
    asyncio.run(brain.run("open Finder, go to ~/dev/ed-platform/docs/research"))
    assert not any(c.startswith("press return (ok") for c in brain.confirmed)


def test_return_after_typing_a_message_is_still_refused():
    script = ['press cmd+shift+g\ntype "hello Bob, see you"\npress return\n', 'done "x"\n']
    brain, provider, backend, _ = make(script, dry_run=False, early_done_threshold=None)
    brain.frontmost_app = lambda: "Messages"
    _refusing(brain)
    asyncio.run(brain.run("say hello"))
    # Nothing that could send runs: the typing itself is refused with focus unknown, so Return never goes.
    assert not any(c.startswith(("press return (ok", "type \"hello Bob, see you\" (ok")) for c in brain.confirmed)


def test_return_is_judged_on_a_fresh_focus_report():
    script = ['type "cats"\npress return\n', 'done "x"\n']
    brain, provider, backend, _ = make(script, dry_run=False, early_done_threshold=None)
    _refusing(brain)
    reports = iter([None, None, {"role": "AXSearchField", "title": "Search"}])
    brain.client_focus = lambda: next(reports, {"role": "AXSearchField", "title": "Search"})
    asyncio.run(brain.run("search cats"))
    assert any(c.startswith("press return (ok") for c in brain.confirmed)


def test_return_on_a_fresh_send_button_focus_is_refused():
    script = ['press return\n', 'done "x"\n']
    brain, provider, backend, _ = make(script, dry_run=False, early_done_threshold=None)
    _refusing(brain)
    brain.client_focus = lambda: {"role": "AXButton", "title": "Send"}
    asyncio.run(brain.run("x"))
    assert any(c.startswith("press return (denied") for c in brain.confirmed)


def test_desktop_skills_reach_turn_one_by_the_task_app():
    from freefall.skydive.skills import SKILLS

    brain, provider, backend, _ = make(['done "x"\n'], verify_done=False)
    asyncio.run(brain.run("open Finder and list the files"))
    told = provider.calls[0]["messages"][1].content
    assert SKILLS["Finder"][0] in told and SKILLS["Safari"][0] not in told


def test_user_notes_still_reach_the_model_only_while_their_app_is_in_front():
    brain, provider, backend, _ = make(['done "x"\n'], verify_done=False)

    class Notes:
        def all(self):
            return {"Finder": ["my private Finder note"]}

        def for_app(self, name):
            return (name, self.all()[name]) if name in self.all() else None

    brain.app_notes = Notes()
    asyncio.run(brain.run("open Finder and list the files"))
    assert "my private Finder note" not in provider.calls[0]["messages"][1].content
