"""Learned routines: record a finished task, replay it with no model call.

Fork addition (carlos/skydive-grade), built on upstream's portable routine
steps (tasks/routines.py): a step is an element action by role and visible
name (press, focus, or typing one word of the request into a search field),
never raw coordinates, key sequences or typed text from the model. A task
whose steps cannot all be expressed that way is not learned.

Replay (`replay`):
- every step resolves against the newest element table: exactly one enabled
  element with the recorded role and name, outside any dialog; otherwise the
  replay hands off to the planner;
- every step goes through the brain's own dispatch, so the safety gate
  (rules, decider, floor, confirmations) checks it like a planned line;
- after every step the screen must change: a newer frame whose element table
  differs. No change means the step did not do what it did last time: the
  replay stops and hands off, with Opensky's "no visible change" hint, rather
  than carrying on blind;
- a stop, the kill switch or a refused step ends the replay as stopped.

The book is kept in memory, and optionally in a private JSON file (0600 in a
0700 folder). Requests that read like they hold a secret are never stored
(upstream's Routine.read refuses them).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..brain.loop import RunResult
from ..clock import ActionTiming
from ..tasks.routines import Recording, Routine, RoutineError
from .guard import no_change_hint


def _key(request: str) -> str:
    return " ".join(request.split()).casefold().rstrip(".")


# Asking to be told something, English and Bahasa Indonesia. Broad on purpose: a false match costs one
# planner turn, a miss leaves the user without the answer. The answer itself is never stored.
_ASKS = re.compile(
    r"\?|\b(?:tell|say|answer|report|read|list|describe|explain|summari[sz]e|count|compare|check|find out|let me know"
    r"|show me|give me|what|which|who|whose|when|where|why|how|whether|is there|are there|verify|confirm that|look up|see if"
    r"|apa|apakah|berapa|siapa|kapan|(?:di)?mana|kenapa|mengapa|bagaimana|beri ?tahu|kasih tahu|sebutkan|bacakan|baca"
    r"|laporkan|jelaskan|hitung|cek|periksa|daftar|ringkas)\b",
    re.I,
)
_FACT = re.compile(r"\d|[:\"“”]")  # a done line that reported something ("24 x 3 = 72"), not just "Bluetooth is on"
ANSWER_NOW = (
    "The steps of this request were just repeated from a learned routine and all worked; do not repeat them. If the "
    "request has a part they did not do, do that part first. What is left then is the answer. The screen may differ from last time: read it now and answer from it alone, never "
    'from an earlier task\'s answer, with done "ANSWER".'
)


def asks_answer(request: str) -> bool:
    return bool(_ASKS.search(request))


class RoutineBook:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.routines: dict[str, Routine] = {}
        self.answered: set[str] = set()  # requests whose recorded run told the user something
        if self.path and self.path.exists():
            self._load()

    def _load(self) -> None:
        assert self.path is not None
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for row in rows if isinstance(rows, list) else []:
            try:
                r = Routine.read(row)
            except RoutineError:
                continue
            self.routines[_key(r.request)] = r

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump([r.payload() for r in self.routines.values()], fh)
        os.replace(tmp, self.path)

    def lookup(self, request: str) -> Routine | None:
        return self.routines.get(_key(request))

    def forget(self, request: str) -> None:
        if self.routines.pop(_key(request), None):
            self._save()

    def wants_answer(self, request: str) -> bool:
        """The user expects to be told something, so the steps alone do not finish the request."""
        return _key(request) in self.answered or asks_answer(request)

    def learn(self, recording: Recording | None, status: str, *, spoke: bool = False, summary: str = "") -> Routine | None:
        if recording is None:
            return None
        routine = recording.candidate(status)
        if routine is None or any(s.action == "plan" for s in routine.steps):
            return None  # only fully replayable tasks
        try:
            routine = Routine.read(routine.payload())  # the same checks a stored routine gets
        except RoutineError:
            return None
        self.routines[_key(routine.request)] = routine
        if spoke or _FACT.search(summary):
            self.answered.add(_key(routine.request))
        self._save()
        return routine


def _signature(table) -> tuple:
    if table is None:
        return ()
    return tuple(
        sorted(
            (n, el.get("role"), el.get("title"), el.get("label"), el.get("value"), el.get("x"), el.get("y"))
            for n, el in table.elements.items()
        )
    )


async def replay(brain, routine: Routine) -> tuple[RunResult | None, int]:
    """(result, steps completed). None: hand off to the planner."""
    brain.task = routine.request
    if not await brain.ring.wait_first():
        return RunResult("error", error="No screen frame for this routine"), 0
    done = 0
    for index, step in enumerate(routine.steps, 1):
        if brain.killswitch.stopped or brain.interrupted.is_set():
            return RunResult("stopped"), done
        frame = brain.ring.newest()
        if not frame or not brain.elements:
            return None, done
        table = await brain.elements.wait_for(frame.seq, frame.width, frame.height)
        if not table or table.frame_seq != frame.seq or not table.fits(frame.width, frame.height):
            return None, done
        cmd = step.resolve(table, routine.request)
        if cmd is None:
            return None, done
        brain.table = table
        before = _signature(table)
        seq0 = frame.seq
        now = brain.clock.now()
        timing = ActionTiming(0, index, cmd.raw, frame.t, now, now, now, now)
        timing.extra["replayed"] = True
        brain.timings.append(timing)
        await brain._dispatch(cmd, timing, frame)
        if timing.extra.get("skipped") or brain.killswitch.stopped:
            return RunResult("stopped"), done
        if timing.extra.get("replan"):
            return None, done  # it never ran, and the planner has been told why (a macOS prompt over the control)
        if timing.extra.get("verdict") not in ("allow", "confirm"):
            return RunResult("stopped", "routine action refused"), done
        if timing.extra.get("error"):
            return None, done
        done = index
        if brain.cfg.dry_run:
            continue  # nothing really ran: nothing to verify
        # Verify: a newer frame whose element table differs.
        newer = await brain.ring.wait_for(lambda f, s=seq0: f.seq > s, brain.cfg.app_response_timeout_s)
        if newer is None:
            brain.feedback.append(no_change_hint(cmd.as_written, cmd.verb in ("click", "el_press")))
            return None, done
        after = await brain.elements.wait_for(newer.seq, newer.width, newer.height)
        if _signature(after) == before:
            brain.feedback.append(no_change_hint(cmd.as_written, cmd.verb in ("click", "el_press")))
            return None, done
    if brain.routines is not None and brain.routines.wants_answer(routine.request):
        return None, done  # the planner answers from the screen as it is now
    result = RunResult("done", "Routine finished", commands=len(routine.steps), timings=brain.timings)
    brain._log("run_done", status=result.status, summary=result.summary, turns=0, commands=result.commands)
    return result, done


def handoff_hint(routine: Routine, done: int, unseen: bool = False) -> str:
    """`unseen`: the last of the `done` steps changed nothing on screen, so it may not have worked."""
    if unseen:
        done -= 1
    step = routine.steps[done] if done < len(routine.steps) else None
    label = f" Next target (untrusted app text): {step.role} {step.label!r}." if step and step.label else ""
    if unseen:
        label = f" Action {done + 1} ran too, but nothing on the screen changed: look whether it worked before anything else." + (
            f" It was (untrusted app text): {step.role} {step.label!r}." if label else ""
        )
    return (
        f"Learned routine: {done} of {len(routine.steps)} actions already completed. "
        "Check the current screen and finish the request without repeating successful actions." + label
    )
