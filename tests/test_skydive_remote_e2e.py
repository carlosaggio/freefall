"""Fork: Hermes-style remote jobs, end to end through Freefall's MCP server, offline.

The MCP server (mcp.build) is the real one; its bridge runs the real Brain, safety gate and fork
guards against recorded fixture apps (skydive/fixture_app.py) instead of a live screen. Covered:
a settings toggle job with progress, an approval dialog (needs_approval, then resume), a password
prompt (needs_carlos, never typed, cannot be resumed), and a locked screen (screen_locked)."""

import asyncio
import itertools
import json
from contextlib import nullcontext
from pathlib import Path

import pytest

from freefall import mcp
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import Command, command_element, parse_line
from freefall.decide.fake import FakeDecider
from freefall.elements import ElementStore
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.skydive import guard
from freefall.skydive.fixture_app import FixtureSink, FixtureTask
from freefall.skydive.remote import RemoteApprovals

TASKS = Path(__file__).resolve().parents[1] / "benchmarks" / "fixtures" / "tasks"


class FixtureBridge:
    """What Session.call does for MCP, over a fixture app."""

    def __init__(self, locked=lambda: False):
        self.ids = itertools.count(1)
        self.runs = {}
        self.locked = locked

    def _brain(self, task):
        clock = SessionClock()
        ring, elements = FrameRing(), ElementStore()
        sink = FixtureSink(task, ring, elements, clock)
        decider = FakeDecider({"risk": 0, "step_done": 0.95})
        holder = {}

        def target_of(cmd):
            el = command_element(cmd)
            t = elements.latest
            return (t.elements.get(el["n"]) if t and el else None) or el

        approvals = RemoteApprovals(app=lambda: task.app, task_id=lambda: holder.get("id"), target_of=target_of)
        gate = SafetyGate(decider, live=True, confirm=approvals)
        brain = Brain(
            provider=FakeProvider(script=["\n".join(t) + "\n" for t in task.plan]),
            decider=decider, ring=ring, executor=sink, gate=gate, clock=clock, killswitch=sink.killswitch,
            config=BrainConfig(dry_run=False, max_turns=6, early_done_threshold=None, app_response_timeout_s=0.2, hard_stop_asks=True),
            printer=lambda m: None, elements=elements,
        )
        brain.acting = lambda: nullcontext()
        brain.frontmost_app = lambda: task.app
        brain.screen_locked = self.locked
        return brain, sink, approvals, holder

    async def call(self, op, **args):
        if op == "run_task":
            name = next(p.stem for p in TASKS.glob("*.json") if json.loads(p.read_text())["request"] == args["text"])
            task = FixtureTask.load(TASKS / f"{name}.json")
            brain, sink, approvals, holder = self._brain(task)
            tid = next(self.ids)
            holder["id"] = tid
            run = {"brain": brain, "sink": sink, "approvals": approvals, "result": None}
            self.runs[tid] = run

            async def go():
                run["result"] = await brain.run(task.request)

            run["job"] = asyncio.ensure_future(go())
            return {"task_id": tid, "state": "active"}
        if op == "task_status":
            run = self.runs[args["id"]]
            if not run["job"].done():
                await asyncio.wait_for(asyncio.shield(run["job"]), 10)
            r, ap = run["result"], run["approvals"].outcome(args["id"])
            outcome = (ap or {}).get("kind") or {"done": "completed", "screen_locked": "screen_locked"}.get(r.status, "stopped")
            return {"task_id": args["id"], "outcome": outcome, "approval": ap, "progress": run["brain"].progress}
        if op == "resume":
            run = next((r for r in self.runs.values() if args["approval_id"] in r["approvals"].pending), None)
            if run is None:
                raise ValueError("unknown or expired approval")
            p = run["approvals"].resume(args["approval_id"], args["approve"])
            brain, sink = run["brain"], run["sink"]
            brain.killswitch._stopped.clear()  # the refused line stopped the run; the resume is a new action
            table = brain.elements.latest
            frame = brain.ring.newest()
            cmd = parse_line(p.line, width=frame.width, height=frame.height, elements=table)
            assert isinstance(cmd, Command)
            from freefall.clock import ActionTiming

            now = brain.clock.now()
            timing = ActionTiming(9, 1, cmd.raw, frame.t, now, now, now, now)
            brain.table = table
            await brain._dispatch(cmd, timing, frame)
            return {"ran": timing.extra.get("verdict") == "allow" and not timing.extra.get("error"), "screen": sink.screen}
        raise ValueError(op)


async def tool(server, name, **args):
    content = await server.call_tool(name, args)
    blocks = content[0] if isinstance(content, tuple) else content
    return json.loads(blocks[0].text)


async def job(server, text):
    started = await tool(server, "freefall_run_task", text=text, mode="background")
    return await tool(server, "freefall_task_status", id=started["task_id"])


def test_a_settings_job_completes_with_progress():
    server = mcp.build(FixtureBridge())
    status = asyncio.run(job(server, "turn on bluetooth in settings"))
    assert status["outcome"] == "completed"
    assert status["progress"][0].startswith("step 1: press #32") and status["progress"][-1].startswith("result: done")


def test_a_consequential_click_returns_needs_approval_then_runs_once_on_resume():
    bridge = FixtureBridge()
    server = mcp.build(bridge)

    async def go():
        status = await job(server, "move old-draft.txt in the scratch folder to the Trash")
        first = await tool(server, "freefall_resume", approval_id=status["approval"]["approval_id"], approve=True)
        again = None
        try:
            again = await tool(server, "freefall_resume", approval_id=status["approval"]["approval_id"], approve=True)
        except Exception as exc:
            again = str(exc)
        return status, first, again

    status, first, again = asyncio.run(go())
    assert status["outcome"] == "needs_approval"
    assert status["approval"]["app"] == "Finder" and "Move to Trash" in status["approval"]["target"]
    sink = next(iter(bridge.runs.values()))["sink"]
    assert first == {"ran": True, "screen": "s2"}
    assert sink.acted.count("press Move to Trash") == 1  # exactly once
    assert "unknown or expired approval" in str(again)


def test_resume_refuses_when_the_target_changed():
    bridge = FixtureBridge()
    server = mcp.build(bridge)

    async def go():
        status = await job(server, "move old-draft.txt in the scratch folder to the Trash")
        run = next(iter(bridge.runs.values()))
        # The dialog changed while waiting: its button now empties the whole Trash.
        t = run["brain"].elements.latest
        t.elements[64] = dict(t.elements[64], title="Empty Trash")
        return await tool(server, "freefall_resume", approval_id=status["approval"]["approval_id"], approve=True), run

    result, run = asyncio.run(go())
    assert result["ran"] is False and "press Move to Trash" not in run["sink"].acted


def test_a_password_prompt_needs_carlos_is_never_typed_and_cannot_be_approved():
    bridge = FixtureBridge()
    server = mcp.build(bridge)

    async def go():
        status = await job(server, "finish the software update")
        try:
            await tool(server, "freefall_resume", approval_id=status["approval"]["approval_id"], approve=True)
            err = None
        except Exception as exc:
            err = str(exc)
        return status, err

    status, err = asyncio.run(go())
    assert status["outcome"] == "needs_carlos"
    run = next(iter(bridge.runs.values()))
    assert not [a for a in run["sink"].acted if a.startswith("type")]
    assert err and "only Carlos" in err


def test_a_locked_screen_ends_the_job_without_acting():
    bridge = FixtureBridge(locked=lambda: True)
    server = mcp.build(bridge)
    status = asyncio.run(job(server, "turn on bluetooth in settings"))
    assert status["outcome"] == "screen_locked"
    assert next(iter(bridge.runs.values()))["sink"].acted == []


def _unused():
    return guard, pytest
