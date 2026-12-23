"""Fork (carlos/drive-settings-recovery-shots): save a run's step screenshots to disk, for UI testing.

Asked for with `screenshots` on a task (MCP `freefall_run_task(..., screenshots=...)`, the control
socket's `run_task`, or `freefall run --screenshots`): `true` or "" for the default folder
(~/Pictures/Freefall), or a folder of your own. Each run gets its own subfolder `<run-id>`:

    001-open-calculator.png
    002-type-12-7.png
    003-press-return.png
    final.png
    run.json      every step: number, action, outcome, screenshot path; the task, status and summary
    summary.md    the same as a table, for reading

The picture of a step is the screen just after it (the first frame after the client acknowledged it,
waited for at most AFTER_WAIT_S), else the newest one. Only the screen the app already sends the brain
is saved: password fields are masked by the client before a frame leaves it. Files are written only
inside the run's own new folder, under the home folder or the system temporary folder.

Run folders older than KEEP_DAYS are removed (`prune`): only folders this module made (its marker file, or
a run.json that names the folder), only the files it writes, and the folder only once it is empty.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from PIL import Image

DEFAULT_ROOT = "~/Pictures/Freefall"
AFTER_WAIT_S = 0.6  # how long a step waits for the screen after it, before the newest frame is used
MAX_STEPS = 500  # pictures per run; later steps are listed without one
KEEP_DAYS = 7
MARKER = ".freefall-run"  # holds the run id; written when the folder is made, until run.json is there
RUN_NAME = re.compile(r"(\d{8}-\d{6})(?:-task\d+)?(?:-\d+)?")
# The only files a run folder gets from Freefall; anything else in it is somebody's and stays.
OWN_FILES = re.compile(
    r"\d{3,}-[a-z0-9-]+\.png|final\.png|run\.json|summary\.md|feedback\.(?:json|md)|finding-F\d+(?:-retest)?\.png|by-hand-H\d+\.png"
    + r"|" + re.escape(MARKER)
)
NO_PICTURE = frozenset({"wait", "note", "say", "task", "point", "label", "read"})


class ShotsError(ValueError):
    pass


def _allowed_roots() -> list[Path]:
    return [Path.home().resolve(), Path(tempfile.gettempdir()).resolve(), Path("/private/tmp").resolve()]


def resolve_root(spec) -> Path:
    """The folder runs go in: `spec` True, None-like or "" -> DEFAULT_ROOT; else an absolute or ~ path.
    Raises ShotsError for anything outside the home or temporary folder, or not a folder."""
    if spec is True or spec is None or (isinstance(spec, str) and not spec.strip()):
        text = DEFAULT_ROOT
    elif isinstance(spec, str):
        text = spec.strip()
    else:
        raise ShotsError("screenshots: true, or a folder path")
    if "\0" in text or len(text) > 1024:
        raise ShotsError("screenshots: invalid folder")
    path = Path(os.path.expanduser(text))
    if not path.is_absolute():
        raise ShotsError("screenshots: use an absolute folder (or ~/...)")
    resolved = path.resolve()
    if not any(resolved == r or r in resolved.parents for r in _allowed_roots()):
        raise ShotsError("screenshots: the folder must be inside your home folder or the temporary folder")
    if resolved.exists() and not resolved.is_dir():
        raise ShotsError("screenshots: that path is a file, not a folder")
    return resolved


def _ours(folder: Path) -> bool:
    """Freefall made this folder: its marker, or (runs before the marker) its run.json, names it."""
    try:
        marker = folder / MARKER
        if marker.is_file() and not marker.is_symlink():
            return marker.read_text(encoding="utf-8").strip() == folder.name
        run = folder / "run.json"
        if run.is_symlink() or not run.is_file() or run.stat().st_size > 20_000_000:
            return False
        data = json.loads(run.read_text(encoding="utf-8"))
        return isinstance(data, dict) and data.get("run_id") == folder.name and isinstance(data.get("steps"), list)
    except (OSError, ValueError):
        return False


def prune(root: Path, *, days: float = KEEP_DAYS, now: float | None = None) -> list[str]:
    """Delete Freefall's own run folders in `root` older than `days`. Returns their names. Never follows
    a link, never touches another file or folder, never raises."""
    now = now if now is not None else time.time()
    gone = []
    try:
        entries = [e for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return gone
    for e in entries:
        m = RUN_NAME.fullmatch(e.name)
        if m is None:
            continue
        folder = Path(e.path)
        try:
            made = time.mktime(time.strptime(m[1], "%Y%m%d-%H%M%S"))
            if max(made, e.stat(follow_symlinks=False).st_mtime) > now - days * 86400 or not _ours(folder):
                continue
            files = list(os.scandir(folder))
            for f in sorted(files, key=lambda f: f.name in (MARKER, "run.json")):  # the proof goes last
                if f.is_file(follow_symlinks=False) and OWN_FILES.fullmatch(f.name):
                    os.unlink(f.path)
            os.rmdir(folder)  # refuses when somebody else's file is still there
            gone.append(e.name)
        except (OSError, ValueError, OverflowError):
            continue
    return gone


async def prune_forever(every_s: float = 6 * 3600) -> None:
    """The brain's housekeeping of the default folder, at start and every few hours."""
    while True:
        with suppress(Exception):
            await asyncio.to_thread(prune, resolve_root(True))
        await asyncio.sleep(every_s)


def slug(line: str, extra: str = "", limit: int = 48) -> str:
    """A short file-name label for a command line: `press #7` + "Automatically hide" ->
    press-7-automatically-hide."""
    text = f"{line} {extra}".lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return (text[:limit].rstrip("-")) or "step"


@dataclass
class Step:
    n: int
    action: str
    outcome: str
    screenshot: str | None
    t: float
    # `press #N "label"` only, never on a password field: the line as the model wrote it, and whether its
    # label was "missing", "matched" or "re-resolved" (it found another number), or "refused".
    written: str | None = None
    label: str | None = None


@dataclass
class StepShots:
    folder: Path
    run_id: str
    task: str
    mode: str
    steps: list[Step] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    _pictures: int = 0
    _numbered: int = 0

    def next_n(self) -> int:
        """The next step's number, taken when the step ends (its picture may come a little later)."""
        self._numbered += 1
        return self._numbered

    @classmethod
    def create(cls, spec, *, task: str, mode: str, task_id=None, now: float | None = None) -> "StepShots":
        root = resolve_root(spec)
        prune(root)
        t = time.localtime(now if now is not None else time.time())
        run_id = time.strftime("%Y%m%d-%H%M%S", t) + (f"-task{task_id}" if task_id is not None else "")
        folder = root / run_id
        n = 1
        while folder.exists():  # never write into an earlier run's folder
            n += 1
            folder = root / f"{run_id}-{n}"
        folder.mkdir(parents=True, mode=0o700)
        run = cls(folder=folder, run_id=folder.name, task=task, mode=mode)
        run._write_text(MARKER, folder.name + "\n")
        return run

    def _write_png(self, name: str, jpeg: bytes) -> str | None:
        path = self.folder / name
        try:
            with Image.open(BytesIO(jpeg)) as im:
                buf = BytesIO()
                im.convert("RGB").save(buf, "PNG")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # never over an existing file
            with os.fdopen(fd, "wb") as f:
                f.write(buf.getvalue())
        except (OSError, ValueError):
            return None
        return str(path)

    async def record(
        self, line: str, outcome: str, frame=None, *, label: str = "", verb: str = "", n: int | None = None, written: tuple | None = None
    ) -> Step:
        """One step: its line, how it ended and, for an acting line, the picture of the screen."""
        n = n if n is not None else self.next_n()
        verb = verb or line.split(" ", 1)[0].lower()
        shot = None
        jpeg = getattr(frame, "jpeg", None)
        if jpeg and verb not in NO_PICTURE and self._pictures < MAX_STEPS:
            shot = await asyncio.to_thread(self._write_png, f"{n:03d}-{slug(line, label)}.png", jpeg)
            if shot:
                self._pictures += 1
        step = Step(n=n, action=line, outcome=outcome, screenshot=shot, t=round(time.time() - self.started, 3))
        step.written, step.label = written or (None, None)
        self.steps.append(step)
        self.steps.sort(key=lambda s: s.n)
        return step

    async def finish(self, status: str, summary: str = "", frame=None) -> Path:
        """The final picture, run.json and summary.md. Returns the run's folder."""
        final = None
        if getattr(frame, "jpeg", None):
            final = await asyncio.to_thread(self._write_png, "final.png", frame.jpeg)
        data = dict(
            run_id=self.run_id,
            task=self.task,
            mode=self.mode,
            status=status,
            summary=summary,
            seconds=round(time.time() - self.started, 3),
            folder=str(self.folder),
            final_screenshot=final,
            steps=[s.__dict__ for s in self.steps],
        )
        await asyncio.to_thread(self._write_text, "run.json", json.dumps(data, indent=2, ensure_ascii=False))
        await asyncio.to_thread(self._write_text, "summary.md", self.markdown(data))
        if (self.folder / "run.json").is_file():
            with suppress(OSError):
                (self.folder / MARKER).unlink()  # run.json names the folder from here on
        return self.folder

    def _write_text(self, name: str, text: str) -> None:
        path = self.folder / name
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass

    @staticmethod
    def markdown(data: dict) -> str:
        def cell(v) -> str:
            return str(v if v is not None else "").replace("|", "\\|").replace("\n", " ").replace("`", "'")

        lines = [
            f"# Freefall run {data['run_id']}",
            "",
            f"- Task: {cell(data['task'])}",
            f"- Mode: {data['mode']}",
            f"- Status: {data['status']}" + (f" ({cell(data['summary'])})" if data.get("summary") else ""),
            f"- Time: {data['seconds']} s",
            "",
            "| # | Action | As written | Outcome | Screenshot |",
            "|---|--------|------------|---------|------------|",
        ]
        for s in data["steps"]:
            shot = f"[{Path(s['screenshot']).name}]({Path(s['screenshot']).name})" if s.get("screenshot") else ""
            wrote = f"`{cell(s['written'])}` (label {s['label']})" if s.get("written") else ""
            lines.append(f"| {s['n']} | `{cell(s['action'])}` | {wrote} | {cell(s['outcome'])} | {shot} |")
        if data.get("final_screenshot"):
            lines += ["", "Final screen: [final.png](final.png)"]
        return "\n".join(lines) + "\n"
