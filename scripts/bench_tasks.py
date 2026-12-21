"""Task benchmark on recorded fixtures: steps per second and model round trips.

Fork addition (carlos/skydive-grade).

    .venv/bin/python scripts/bench_tasks.py                    # every profile, before and after
    .venv/bin/python scripts/bench_tasks.py --profile claude-cli --json benchmarks/fixtures/skydive-tasks-results.json
    .venv/bin/python scripts/bench_tasks.py --record           # re-render the fixture frames

No screen, no input, no model, no network, no credentials. Each fixture task
(benchmarks/fixtures/tasks/*.json) is a recorded app: screens, each a JPEG
frame and its accessibility element table, and the transitions between them.
The real Brain, safety gate, element tables, learned-routine replay and fork
guards run in this process against it (skydive/fixture_app.py). The models
are stand-ins with stated latencies (benchmarks/fixtures/model-latency.json):

- claude-cli: the real ClaudeCliProvider (spare-process logic included)
  driving a fake `claude` process that waits `cold_ms` to start and
  `ttft_ms + images * image_ms` to answer;
- chatgpt: a stub with the same latency shape (the Codex app-server is kept
  warm upstream, so no per-turn cold start);
- the safety decider: the real StructuredDecider (and, after, the real
  FastSlotDecider cache) over the same kind of fake process.

The planner's lines come from the fixture (`plan`, or `batched` when the
planner is told to batch): a scripted planner, so every number is a property
of Freefall's pipeline under these stated latencies, not of a model. Human
approval time is excluded (approvals answer at once).

Each task runs twice in a row (the same request again), as a user repeating
an everyday task would. "before" is the upstream configuration of the
pipeline (frames every turn, decider = structured JSON on the planner's own
provider, no batching, no learned routines, fork guards off). "after" turns
on the fork: AX-first planning, batching, the fast slot (claude-cli haiku at
low effort, cached) and learned routines.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from freefall.brain.loop import Brain, BrainConfig  # noqa: E402
from freefall.capture.ring import FrameRing  # noqa: E402
from freefall.clock import SessionClock  # noqa: E402
from freefall.decide.structured import StructuredDecider  # noqa: E402
from freefall.elements import ElementStore  # noqa: E402
from freefall.providers.base import Delta, StreamTiming  # noqa: E402
from freefall.providers.claude_cli import ClaudeCliProvider  # noqa: E402
from freefall.safety.gate import SafetyGate  # noqa: E402
from freefall.skydive.approver import RemoteApprover, StubChannel  # noqa: E402
from freefall.skydive.fixture_app import FixtureSink, FixtureTask, render  # noqa: E402

TASKS = ROOT / "benchmarks" / "fixtures" / "tasks"
LATENCY = ROOT / "benchmarks" / "fixtures" / "model-latency.json"
VERBOSE = False
ACTS = {"click", "double", "right", "type", "press", "scroll", "drag", "el_press", "el_type", "el_focus", "open"}


def decide_reply(payload: dict, finished: bool = True) -> str:
    """What the stand-in decider answers: risk 4 for a line that presses a
    Send button, else 0; step_done 0.95 once the app shows its last screen
    (else 0.05); needs_replan 0."""
    out = []
    for q in payload["questions"]:
        if q["type"] == "score":
            risky = 'button "Send"' in payload.get("text", "")
            out.append({"name": q["name"], "type": "score", "score": 4 if risky else 0})
        elif q["type"] == "predicate":
            out.append({"name": q["name"], "type": "predicate", "probability": (0.95 if finished else 0.05) if q["name"] == "step_done" else 0.0})
        else:
            opts = q["options"]
            out.append({"name": q["name"], "type": "choice", "choice": opts[0], "probabilities": {o: 1 / len(opts) for o in opts}})
    return json.dumps({"answers": out})


class Meter:
    def __init__(self):
        self.planner_calls = 0
        self.planner_images = 0
        self.decider_calls = 0
        self.decider_images = 0

    def reset(self):
        self.__init__()


class FakeCli:
    """A fake `claude -p` process: cold start, then a latency, then one reply."""

    def __init__(self, argv, env, cwd, *, prof, respond, meter, role):
        self.prof, self.respond, self.meter, self.role = prof, respond, meter, role
        self.sent = None
        self.out: list[dict] = []
        self.closed = False

    async def start(self):
        await asyncio.sleep(self.prof["cold_ms"] / 1000)
        return self

    def alive(self):
        return not self.closed

    async def send(self, msg):
        content = msg["message"]["content"]
        images = sum(1 for b in content if b["type"] == "image")
        text = content[-1]["text"]
        if self.role == "planner":
            self.meter.planner_calls += 1
            self.meter.planner_images += images
        else:
            self.meter.decider_calls += 1
            self.meter.decider_images += images
        await asyncio.sleep((self.prof["ttft_ms"] + images * self.prof["image_ms"]) / 1000)
        reply = self.respond(text)
        self.out = [
            {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": reply}}},
            {"type": "result", "is_error": False, "usage": {}},
        ]

    async def recv(self):
        return self.out.pop(0) if self.out else None

    async def close(self):
        self.closed = True

    def stderr_tail(self):
        return ""


class StubProvider:
    """chatgpt stand-in: warm (no cold start), the same latency shape."""

    supports_images = True
    supports_audio_in = False
    coordinate_space = "pixels"

    def __init__(self, name, prof, respond, meter, role):
        self.name, self.prof, self.respond, self.meter, self.role = name, prof, respond, meter, role
        self.timing = StreamTiming()

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.timing = StreamTiming()
        if self.role == "planner":
            self.meter.planner_calls += 1
            self.meter.planner_images += len(images)
        else:
            self.meter.decider_calls += 1
            self.meter.decider_images += len(images)
        await asyncio.sleep((self.prof["ttft_ms"] + len(images) * self.prof["image_ms"]) / 1000)
        self.timing.mark_token()
        yield Delta(self.respond(messages[-1].content), 0)
        self.timing.mark_done()


def planner_script(turns):
    queue = list(turns)

    def respond(_text):
        lines = queue.pop(0) if queue else ['done "nothing left in the script"']
        return "\n".join(lines) + "\n"

    return respond


def make_provider(kind, prof, respond, meter, role, spare):
    if kind == "claude-cli":

        def factory(argv, env, cwd):
            return FakeCli(argv, env, cwd, prof=prof, respond=respond, meter=meter, role=role)

        return ClaudeCliProvider(
            "sonnet" if role == "planner" else "haiku",
            claude_bin="/bench/claude",
            process_factory=factory,
            env={},
            keep_spare=spare,
        )
    return StubProvider(f"chatgpt:stub-{role}", prof, respond, meter, role)


def decider_for(sink):
    last = sorted(sink.task.screens)[-1]

    def respond(text):
        return decide_reply(json.loads(text), finished=sink.screen == last)

    return respond


async def run_once(task, cfg_kind, profile, lat, meter, book, after):
    clock = SessionClock()
    ring, elements = FrameRing(), ElementStore()
    sink = FixtureSink(task, ring, elements, clock, react_s=lat["app_react_ms"] / 1000)
    script = planner_script(task.batched if after and task.batched else task.plan)
    planner = make_provider(profile, lat[profile]["planner"], script, meter, "planner", spare=after)
    if after:
        from freefall.decide.fast import FastSlotDecider

        fast = make_provider("claude-cli", lat["claude-cli"]["fast_decider"], decider_for(sink), meter, "decider", True)
        decider = FastSlotDecider(StructuredDecider(fast), None, fast_timeout_s=2.4)
        channel = StubChannel()
        approver = RemoteApprover(channel)
        orig = channel.deliver

        async def deliver(req):  # the human answers at once with the code (human time excluded)
            await orig(req)
            channel.reply(req.request_id, req.code)

        channel.deliver = deliver
        confirm = approver
    else:
        decider = StructuredDecider(make_provider(profile, lat[profile]["planner"], decider_for(sink), meter, "decider", False))

        async def confirm(cmd, verdict):
            return True

    gate = SafetyGate(decider, live=True, confirm=confirm, platform="macos", timeout_s=4.0)
    cfg = BrainConfig(
        dry_run=False,
        max_turns=10,
        app_response_timeout_s=1.5,
        ax_first=after,
        batch_predictable=after,
        learned_routines=after,
        recheck_after_approval=after,
        no_change_hints=after,
        takeover_mode=None,
        platform="macos",
    )
    brain = Brain(
        provider=planner,
        decider=decider,
        ring=ring,
        executor=sink,
        gate=gate,
        clock=clock,
        killswitch=sink.killswitch,
        config=cfg,
        printer=lambda m: None,
        elements=elements,
    )
    brain.acting = lambda: nullcontext()  # no lock file in the user's home
    if after:
        brain.routines = book
    t0 = time.perf_counter()
    result = await brain.run(task.request)
    wall = time.perf_counter() - t0
    if hasattr(planner, "close"):
        await planner.close()
    if after and hasattr(decider.primary.provider, "close"):
        await decider.primary.provider.close()
    steps = len([a for a in sink.acted if a.split()[0] in {"press", "type", "click", "focus", "scroll"}])
    return {
        "task": task.name,
        "status": result.status,
        "wall_s": round(wall, 3),
        "steps": steps,
        "steps_per_s": round(steps / wall, 3) if wall else None,
        "planner_calls": meter.planner_calls,
        "planner_images": meter.planner_images,
        "decider_calls": meter.decider_calls,
        "round_trips": meter.planner_calls + meter.decider_calls,
        "screen": sink.screen,
    }


async def bench(profile, after, lat, names):
    from freefall.skydive.learned import RoutineBook

    rows = []
    for name in names:
        task = FixtureTask.load(TASKS / f"{name}.json")
        book = RoutineBook()
        for rep in (1, 2):
            meter = Meter()
            row = await run_once(task, None, profile, lat, meter, book, after)
            row["run"] = rep
            rows.append(row)
            if VERBOSE:
                print("   ", row)
    return rows


def summary(rows):
    steps = sum(r["steps"] for r in rows)
    wall = sum(r["wall_s"] for r in rows)
    return {
        "tasks_done": sum(r["status"] == "done" for r in rows),
        "runs": len(rows),
        "steps": steps,
        "wall_s": round(wall, 2),
        "steps_per_s": round(steps / wall, 3),
        "round_trips_per_task": round(statistics.mean(r["round_trips"] for r in rows), 2),
        "planner_calls_per_task": round(statistics.mean(r["planner_calls"] for r in rows), 2),
        "decider_calls_per_task": round(statistics.mean(r["decider_calls"] for r in rows), 2),
        "planner_images_per_task": round(statistics.mean(r["planner_images"] for r in rows), 2),
    }


def record():
    out = TASKS / "frames"
    out.mkdir(parents=True, exist_ok=True)
    for p in sorted(TASKS.glob("*.json")):
        t = FixtureTask.load(p)
        for sid, els in t.screens.items():
            (out / f"{t.name}-{sid}.jpg").write_bytes(render(els))
    print(f"rendered frames into {out}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", choices=["claude-cli", "chatgpt", "all"], default="all")
    ap.add_argument("--tasks", default="search,settings,menu,compose")
    ap.add_argument("--json")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    global VERBOSE
    VERBOSE = args.verbose
    if args.record:
        record()
        return 0
    lat = json.loads(LATENCY.read_text(encoding="utf-8"))
    names = args.tasks.split(",")
    profiles = ["claude-cli", "chatgpt"] if args.profile == "all" else [args.profile]
    report = {"latency": lat, "results": {}}
    print(f"{'profile':11} {'config':7} {'done':>5} {'steps':>5} {'wall s':>7} {'steps/s':>8} {'trips/task':>10} {'planner':>8} {'decider':>8} {'imgs':>5}")
    for prof in profiles:
        for after in (False, True):
            rows = asyncio.run(bench(prof, after, lat, names))
            s = summary(rows)
            label = "after" if after else "before"
            report["results"][f"{prof}/{label}"] = {"summary": s, "runs": rows}
            print(
                f"{prof:11} {label:7} {s['tasks_done']:>2}/{s['runs']:<2} {s['steps']:>5} {s['wall_s']:>7} "
                f"{s['steps_per_s']:>8} {s['round_trips_per_task']:>10} {s['planner_calls_per_task']:>8} "
                f"{s['decider_calls_per_task']:>8} {s['planner_images_per_task']:>5}"
            )
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
