"""Fork: Drive behaves like Skydive. The brain brings the task's app forward itself, Return and
Space in an ordinary field run, and only two hard stops hold whatever the confirmation setting:
credentials and macOS permission/authentication prompts. No screen, no model."""

import asyncio

from freefall.act.executor import ExecResult
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.skydive import guard
from test_brain import make

FINDER_TASK = "Open Finder, go to the folder ~/dev/ed-platform/docs/research and tell me the name of the most recently modified file there."
GO_FIELD = {"role": "AXTextField", "title": "Go to Folder", "owner": "Finder"}


class Desk:
    """A fake Mac: which app is in front, and what the client reports as focused."""

    def __init__(self, brain, front="Google Chrome", stuck_opens=0, focus_after_front=GO_FIELD):
        self.front, self.stuck, self.focus_after = front, stuck_opens, focus_after_front
        self.opens = []
        run = brain.executor.execute

        async def execute(cmd, frame):
            if cmd.verb == "open":
                self.opens.append(cmd.args["text"])
                if self.stuck > 0:
                    self.stuck -= 1  # opened, but another window stays on top
                else:
                    self.front = guard.app_of(cmd.args["text"])
                return ExecResult(cmd, posted_t=brain.clock.now())
            return await run(cmd, frame)

        brain.executor.execute = execute
        brain.frontmost_app = lambda: self.front
        brain.client_focus = lambda: self.focus_after if self.front == "Finder" else None


def _refusing(brain):
    async def no(cmd, verdict):
        return False

    brain.gate.live, brain.gate.confirm = True, no


def test_recorded_finder_newest_file_task_passes_offline_in_drive():
    # The mini run of 21 Dec (s_518a…), replayed in Drive: the folder opens but Chrome stays on top, the
    # model asks for Finder to be brought forward, then Go to Folder + Return. No confirmation is answered.
    script = [
        'open "~/dev/ed-platform/docs/research"\npress cmd+2\n',
        'say "Finder is hidden behind Chrome. Please bring the research folder window to the front so I can read the filenames and dates."\n',
        'press cmd+shift+g\ntype "~/dev/ed-platform/docs/research"\npress return\nwait 350\npress cmd+2\npress ctrl+cmd+5\n',
        'done "The newest file is 2026-12-21-freefall-audit-and-plan.md (read in the picture)"\n',
    ]
    brain, provider, backend, _ = make(script, dry_run=False, early_done_threshold=None, max_turns=8,
                                       decider=FakeDecider({"risk": 0, "step_done": 0.95}))
    desk = Desk(brain, stuck_opens=2)
    _refusing(brain)
    result = asyncio.run(brain.run(FINDER_TASK))
    assert result.status == "done", (result.status, result.summary, brain.confirmed)
    assert desk.front == "Finder"
    assert any(c.startswith("press return (ok") for c in brain.confirmed), brain.confirmed
    assert desk.opens[-1] == "Finder"  # the brain brought Finder forward itself
    assert any(e.kind == "unicode" for e in backend.posted)


def test_drive_never_hands_a_bring_forward_question_back_while_it_can_act():
    script = ['open "Calculator"\n', 'say "Calculator is behind another window. Please bring it to the front."\n',
              'type "12*34"\n', 'done "408 (read in the picture)"\n']
    brain, provider, backend, _ = make(script, dry_run=False, early_done_threshold=None, max_turns=6,
                                       decider=FakeDecider({"risk": 0, "step_done": 0.95}))
    desk = Desk(brain, front="Finder", stuck_opens=1, focus_after_front=None)
    result = asyncio.run(brain.run("compute 12*34 in Calculator"))
    assert result.status == "done"
    assert desk.front == "Calculator" and desk.opens.count("Calculator") >= 2
    assert "Never ask the user to bring" in provider.calls[2]["messages"][1].content


def test_another_app_coming_forward_in_drive_is_brought_back_not_refused():
    brain, provider, backend, _ = make(["click 10 10\n", 'done "x"\n'], dry_run=False, early_done_threshold=None)
    fronts = iter(["Finder", "Google Chrome"])
    state = {"front": None}

    def front():
        return state["front"] or next(fronts, "Google Chrome")

    run = brain.executor.execute

    async def execute(cmd, frame):
        if cmd.verb == "open":
            state["front"] = cmd.args["text"]
            return ExecResult(cmd, posted_t=brain.clock.now())
        return await run(cmd, frame)

    brain.executor.execute, brain.frontmost_app = execute, front
    asyncio.run(brain.run("list files"))
    assert state["front"] == "Finder"
    assert [e for e in backend.posted if e.kind == "mouse_down"]


def _cmd(line):
    return parse_line(line)


def test_the_hard_stop_is_credentials_only():
    secure = {"role": "AXSecureTextField", "title": "Password"}
    assert guard.hard_stop(_cmd('type "hunter2"'), "Safari", [secure]) == guard.HARD_STOP_SECRET
    assert guard.hard_stop(_cmd('type "123456"'), "Safari", [{"role": "AXTextField", "title": "Verification code"}]) == guard.HARD_STOP_SECRET
    # carlos/drive-10x (Carlos, 22 Dec 2026): Drive answers macOS permission and authentication prompts.
    assert guard.hard_stop(_cmd("click 10 10"), "SecurityAgent", []) is None
    assert guard.hard_stop(_cmd("press return"), "UserNotificationCenter", []) is None
    # Ordinary navigation runs.
    assert guard.hard_stop(_cmd('type "~/dev"'), "Finder", [GO_FIELD]) is None
    assert guard.hard_stop(_cmd("press return"), "Finder", [GO_FIELD]) is None
    assert guard.hard_stop(_cmd('type "carlos@example.com"'), "Mail", [{"role": "AXTextField", "title": "To:"}]) is None
    assert guard.hard_stop(_cmd("click 10 10"), "System Settings", []) is None


def test_typing_a_password_is_denied_even_when_confirmations_are_off():
    brain, provider, backend, _ = make(['type "hunter2"\n', 'done "x"\n'], dry_run=False, early_done_threshold=None,
                                       decider=FakeDecider({"risk": 0, "step_done": 0.95}))
    brain.frontmost_app = lambda: "Safari"
    brain.client_focus = lambda: {"role": "AXSecureTextField", "title": "Password"}

    async def yes(cmd, verdict):
        return True

    brain.gate.live, brain.gate.confirm = True, yes
    asyncio.run(brain.run("log in"))
    assert not any(e.kind == "unicode" for e in backend.posted)
    assert any("never types credentials" in c for c in brain.confirmed)


def test_bundled_app_default_is_the_apps_own_confirmation():
    from freefall import config

    assert dict(config.FORK_APP_DEFAULTS)["approval"] == "app"
