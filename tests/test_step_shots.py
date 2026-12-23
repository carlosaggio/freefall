"""Step screenshots on disk for UI testing (skydive/shots.py).

A task started with `screenshots` (MCP freefall_run_task, the control socket's run_task, or
`freefall run --screenshots`) saves each step's screenshot as a PNG named by its number and action,
the final screen, and run.json plus summary.md listing every step's action, outcome and picture.
"""

import asyncio
import json
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from freefall.skydive.shots import DEFAULT_ROOT, ShotsError, StepShots, resolve_root, slug
from freefall.types import Frame

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import HEADER, ack, client, send, until


def jpeg(color="white", size=(64, 48)):
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


# ------------------------------------------------------------------ folders and names
def test_default_folder_is_pictures_freefall():
    assert resolve_root(True) == Path(DEFAULT_ROOT).expanduser().resolve()
    assert resolve_root("") == resolve_root(True)


def test_a_chosen_folder_in_home_or_tmp(tmp_path):
    assert resolve_root(str(tmp_path)) == tmp_path.resolve()
    assert resolve_root("~/Pictures/FreefallTests") == (Path.home() / "Pictures/FreefallTests").resolve()


@pytest.mark.parametrize("bad", ["/etc", "/System/Library", "relative/dir", "~/../../etc", 3, "a\0b"])
def test_folders_outside_home_and_tmp_are_refused(bad):
    with pytest.raises(ShotsError):
        resolve_root(bad)


def test_a_file_is_not_a_folder(tmp_path):
    f = tmp_path / "x.png"
    f.write_bytes(b"")
    with pytest.raises(ShotsError):
        resolve_root(str(f))


def test_slugs():
    assert slug('open "Calculator"') == "open-calculator"
    assert slug("press #7", "Automatically hide and show the Dock") == "press-7-automatically-hide-and-show-the-dock"
    assert slug('type "../../etc/passwd"') == "type-etc-passwd"  # never a path
    assert slug("!!!") == "step"
    assert len(slug("x" * 200)) <= 48


# ------------------------------------------------------------------ the record
def test_steps_pictures_and_summary(tmp_path):
    async def run():
        shots = StepShots.create(str(tmp_path), task="compute 12*7", mode="drive", task_id=5, now=0)
        f = Frame(jpeg=jpeg(), width=64, height=48, t=1.0)
        n1, n2, n3 = shots.next_n(), shots.next_n(), shots.next_n()
        # Pictures may land out of order; numbers are taken when each step ends.
        await shots.record('type "12*7"', "ok", f, n=n2)
        await shots.record('open "Calculator"', "ok", f, n=n1)
        await shots.record('done "84"', "ok", f, n=n3)
        await shots.record("wait 500", "ok", f)  # no picture for a wait
        await shots.record("press #3", "failed: stale_target", None, label="Equals")
        return await shots.finish("done", "84", f), shots

    folder, shots = asyncio.run(run())
    assert folder.parent == tmp_path.resolve() and folder.name.endswith("-task5")
    names = sorted(p.name for p in folder.iterdir())
    assert names == [
        "001-open-calculator.png",
        "002-type-12-7.png",
        "003-done-84.png",
        "final.png",
        "run.json",
        "summary.md",
    ]
    with Image.open(folder / "001-open-calculator.png") as im:
        assert im.format == "PNG" and im.size == (64, 48)
    data = json.loads((folder / "run.json").read_text())
    assert data["status"] == "done" and data["task"] == "compute 12*7" and data["mode"] == "drive"
    assert [s["action"] for s in data["steps"]] == [
        'open "Calculator"',
        'type "12*7"',
        'done "84"',
        "wait 500",
        "press #3",
    ]
    assert data["steps"][0]["screenshot"] == str(folder / "001-open-calculator.png")
    assert data["steps"][3]["screenshot"] is None and data["steps"][4]["outcome"] == "failed: stale_target"
    md = (folder / "summary.md").read_text()
    assert '| 1 | `open "Calculator"` |  | ok | [001-open-calculator.png](001-open-calculator.png) |' in md
    assert "failed: stale_target" in md and "final.png" in md


def test_each_run_gets_its_own_folder(tmp_path):
    a = StepShots.create(str(tmp_path), task="x", mode="drive", task_id=1, now=0)
    b = StepShots.create(str(tmp_path), task="x", mode="drive", task_id=1, now=0)
    assert a.folder != b.folder and a.folder.is_dir() and b.folder.is_dir()


# ------------------------------------------------------------------ end to end over run_task
def test_run_task_with_screenshots_saves_every_step(monkeypatch, tmp_path):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [['open "Calculator"', 'type "12*7"', "press return", 'done "84 (read in the picture)"']], seen)

    async def run():
        async with client("drive", platform="macos", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            s.cfg.drive_allowed = True
            started = await s.call(
                "run_task", text="In Calculator compute 12*7", mode="drive", screenshots=str(tmp_path)
            )
            folder = Path(started["screenshots"])
            seq = 18
            while True:
                c = (await until(ws, "computer.commands"))["cmds"][0]
                await ack(ws, c)
                await ws.send(HEADER.pack(1, 0.5, seq) + jpeg(("gray", "black", "white")[seq % 3], (128, 96)))
                await send(ws, "media.frame.meta", seq=seq, display=7)
                seq += 1
                if c["line"].startswith("done"):
                    break
            await until(ws, "task.updated", state="done")
            for _ in range(50):
                if (folder / "summary.md").exists():
                    break
                await asyncio.sleep(0.05)
            status = await s.call("task_status", id=started["task_id"])
            return folder, status

    folder, status = asyncio.run(run())
    assert status["screenshots"] == str(folder) and folder.parent == tmp_path.resolve()
    data = json.loads((folder / "run.json").read_text())
    actions = [s["action"] for s in data["steps"]]
    assert actions[:3] == ['open "Calculator"', 'type "12*7"', "press return"] and actions[-1].startswith("done")
    for step in data["steps"]:
        assert step["outcome"] == "ok" and step["screenshot"] and Path(step["screenshot"]).is_file()
    assert (folder / "final.png").is_file() and data["status"] == "done"


def test_run_task_refuses_a_folder_outside_home(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    planner(monkeypatch, [['done "ok"']], [])

    async def run():
        async with client("drive", platform="macos", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            s.cfg.drive_allowed = True
            with pytest.raises(ValueError, match="home folder"):
                await s.call("run_task", text="x", mode="drive", screenshots="/etc")
            assert s.tasks.list() == []

    asyncio.run(run())


def test_the_mcp_tool_passes_screenshots_on():
    from mcp.shared.memory import create_connected_server_and_client_session

    from freefall.mcp import build

    calls = []

    class Bridge:
        async def call(self, op, **args):
            calls.append((op, args))
            return dict(task_id=1, screenshots="/tmp/x")

        async def close(self):
            pass

    async def run():
        async with create_connected_server_and_client_session(build(Bridge())._mcp_server) as c:
            await c.call_tool("freefall_run_task", dict(text="test my app", screenshots=True))
            await c.call_tool("freefall_run_task", dict(text="test my app"))

    asyncio.run(run())
    assert calls[0] == ("run_task", dict(text="test my app", mode=None, provider=None, decider=None, screenshots=True))
    assert "screenshots" not in calls[1][1]


# ------------------------------------------------------------------ the CLI flag
def test_cli_flag(capsys):
    from freefall.cli import build_parser, cmd_run

    p = build_parser()
    assert p.parse_args(["run", "--text", "x", "--screenshots"]).screenshots == ""
    assert p.parse_args(["run", "--text", "x", "--screenshots", "~/shots"]).screenshots == "~/shots"
    assert p.parse_args(["run", "--text", "x"]).screenshots is None
    assert cmd_run(p.parse_args(["run", "--text", "x", "--screenshots", "/etc"])) == 2
    assert "home folder" in capsys.readouterr().err
