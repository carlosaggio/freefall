"""A recorded app for tests and the dry-run benchmark: no screen, no input.

Fork addition (carlos/skydive-grade). A fixture task (JSON) holds screens,
each a recorded JPEG frame and its accessibility element table, and the
transitions between them: which element action leads from one screen to the
next. `FixtureSink` stands in for the client: it acknowledges commands, looks
the target up, moves to the next screen and pushes that screen's frame and
table, as the Freefall app does after an action. Nothing is posted to the OS.

The JPEG frames under benchmarks/fixtures/tasks/frames/ were rendered once by
scripts/bench_tasks.py --record (PIL drawings of the element boxes), so they
are stable bytes, not live screenshots.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..act.events import HeldState
from ..act.executor import ExecResult
from ..commands import command_element, element_name
from ..elements import ElementTable
from ..safety.killswitch import KillSwitch
from ..types import Frame

W, H = 1280, 800


@dataclass
class FixtureTask:
    name: str
    request: str
    start: str
    screens: dict[str, list[dict]]
    transitions: list[dict]
    plan: list[list[str]]  # the lines a planner writes, one list per turn
    batched: list[list[str]] = field(default_factory=list)  # the same task when told to batch
    frames_dir: Path | None = None
    app: str = "Finder"  # the app in front while this fixture runs

    @classmethod
    def load(cls, path: str | Path) -> "FixtureTask":
        p = Path(path)
        d = json.loads(p.read_text(encoding="utf-8"))
        return cls(
            d["name"],
            d["request"],
            d["start"],
            d["screens"],
            d["transitions"],
            d["plan"],
            d.get("batched", []),
            p.parent / "frames",
            d.get("app", "Finder"),
        )

    def jpeg(self, screen: str) -> bytes:
        if self.frames_dir is not None:
            f = self.frames_dir / f"{self.name}-{screen}.jpg"
            if f.exists():
                return f.read_bytes()
        return render(self.screens[screen])


def render(elements: list[dict]) -> bytes:
    from io import BytesIO

    from PIL import Image, ImageDraw

    im = Image.new("RGB", (W, H), (246, 246, 248))
    d = ImageDraw.Draw(im)
    for el in elements:
        box = (el["x"], el["y"], el["x"] + el["w"], el["y"] + el["h"])
        d.rectangle(box, outline=(60, 60, 60), fill=(255, 255, 255) if "Field" in el["role"] else (220, 230, 245))
        d.text((el["x"] + 6, el["y"] + 6), (el.get("value") or element_name(el))[:40], fill=(0, 0, 0))
    buf = BytesIO()
    im.save(buf, "JPEG", quality=70)
    return buf.getvalue()


class FixtureSink:
    """CommandSink over a FixtureTask. `ring` and `elements` are the brain's
    FrameRing and ElementStore; `clock` its SessionClock."""

    def __init__(self, task: FixtureTask, ring, elements, clock, react_s: float = 0.0):
        self.task = task
        self.ring = ring
        self.elements = elements
        self.clock = clock
        self.react_s = react_s
        self.held = HeldState()
        self.killswitch = KillSwitch()
        self.screen = task.start
        self.acted: list[str] = []
        self.values: dict[str, str] = {}
        self.show(self.screen)

    def show(self, screen: str) -> None:
        self.screen = screen
        els = [dict(e, **({"value": self.values[element_name(e)]} if element_name(e) in self.values else {}))
               for e in self.task.screens[screen]]
        f = Frame(self.task.jpeg(screen) + str(len(self.acted)).encode(), W, H, self.clock.now())
        f = self.ring.push(f)
        table = ElementTable(f"{screen}-{f.seq}", f.seq, W, H, {e["n"]: e for e in els})
        self.elements.put(table)

    def _target(self, cmd) -> str:
        el = command_element(cmd)
        if el is not None:
            return element_name(el)
        if "x" in cmd.args:
            for e in self.task.screens[self.screen]:
                if e["x"] <= cmd.args["x"] < e["x"] + e["w"] and e["y"] <= cmd.args["y"] < e["y"] + e["h"]:
                    return element_name(e)
        return ""

    async def execute(self, cmd, frame) -> ExecResult:
        import asyncio

        res = ExecResult(cmd, posted_t=self.clock.now())
        verb = cmd.verb.removeprefix("el_")
        if verb in ("done", "say", "note", "task", "wait", "inspect", "answer"):
            return res
        target = self._target(cmd)
        self.acted.append(f"{verb} {target}".strip())
        if verb == "type":
            self.values[target] = cmd.args.get("text", "")
        nxt = next(
            (
                t["to"]
                for t in self.task.transitions
                if t["from"] == self.screen and t["verb"] == verb and t["target"] == target
            ),
            None,
        )
        if self.react_s:
            await asyncio.sleep(self.react_s)
        if nxt is not None or verb == "type":
            self.show(nxt or self.screen)  # typing changes the field's value: a new frame and table
        return res

    def release_all(self):
        return []
