"""Per-run bridge from the streaming planner to an acknowledging client."""

import base64
import math
import os
import uuid
from contextlib import suppress
from io import BytesIO

from PIL import Image
from .. import draw
from ..act.quartz import DryRunBackend
from ..act.executor import Executor, ExecResult
from ..brain.loop import STOPPED_BEFORE_SEND, Brain, secure_element
from ..clock import ActionTiming
from ..commands import quote, COORD_VERBS, ELEMENT_REF_VERBS, GUIDE_VERBS, MUTATING, Command, command_element, describe_command, element_name, parse_line
from ..elements import _clean_text, app_name
from ..platforms import resolve_platform
from ..act.keys import normalize_key
from ..safety.gate import MODIFIER_KEYS, SafetyGate, _unside
from ..skydive.guard import FOCUS_FIRST, HARD_STOP_SECRET, PASSWORD_REFUSED, SECRET_NAMED, password_refused
from ..tasks.routines import Recording


def target(cmd, frame):
    if cmd.verb in ELEMENT_REF_VERBS:
        el = cmd.args["element"]
        return dict(x=el["x"] + el["w"] // 2, y=el["y"] + el["h"] // 2, display=frame.meta.get("display", 0))
    if cmd.verb not in COORD_VERBS:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


CLIPBOARD_NOTICE = "I copied a picture to your clipboard. It replaced what you had copied before."

# Windows Drive types one character per SendInput call with a 15 ms pause
# (keys.rs TYPE_GAP_MS, public #939, #1129): 1,000 characters take about 15 s,
# inside the 30 s the brain waits for a command. A longer line is refused here
# before it gets a command id, and the model is told to split it.
WINDOWS_DRIVE_TYPE_CHARS = 1_000


def type_too_long(cmd: Command, mode: str, platform: str | None) -> str | None:
    """The refusal for a Windows Drive `type` line over
    WINDOWS_DRIVE_TYPE_CHARS characters, else None."""
    if cmd.verb != "type" or mode != "drive" or resolve_platform(platform) != "windows":
        return None
    n = len(cmd.args.get("text", ""))
    if n <= WINDOWS_DRIVE_TYPE_CHARS:
        return None
    return (
        f"type of {n} characters refused: Windows Drive types at most {WINDOWS_DRIVE_TYPE_CHARS} "
        f"characters in one type line. Nothing was typed. Split the text into type lines of at most "
        f"{WINDOWS_DRIVE_TYPE_CHARS} characters each."
    )


def crop_png(frame, a):
    """`copy X Y W H`: that region of `frame` as a base64 PNG with its size,
    clipped to the frame, or None when nothing of it is inside."""
    try:
        img = Image.open(BytesIO(frame.jpeg))
        box = (max(0, a["x"]), max(0, a["y"]), min(img.width, a["x"] + a["w"]), min(img.height, a["y"] + a["h"]))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return None
        crop = img.crop(box).convert("RGB")
        buf = BytesIO()
        crop.save(buf, "PNG")
    except Exception:
        return None
    return dict(png=base64.b64encode(buf.getvalue()).decode("ascii"), width=crop.width, height=crop.height)


# Coordinate lines that post no input and read the turn's own frame (the
# brain crops inspect's zoom from it before the client runs the line): a
# screen that changed since cannot make them act on the wrong thing.
READS_ITS_FRAME = frozenset({"inspect"})


def stale(cmd, frame, latest, now, scoped=False):
    if cmd.verb in ELEMENT_REF_VERBS:
        return False  # the client re-reads the element itself before acting
    if cmd.verb in READS_ITS_FRAME:
        return False  # posts no input; its zoom comes from the turn's own frame (public #938)
    point = target(cmd, frame)
    if not point or latest is frame or now - frame.t <= 1.5:
        return False
    if (frame.width, frame.height, frame.meta.get("display")) != (
        latest.width,
        latest.height,
        latest.meta.get("display"),
    ):
        return True
    if scoped and cmd.verb == "scroll":
        # Fork: a scroll needs no unchanged picture under the pointer (a page that loads or animates).
        # This client checks that it still lands in the window the frame showed, right before it posts.
        return False
    if frame.jpeg == latest.jpeg:
        return False
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)

    def pixels(f):
        with Image.open(BytesIO(f.jpeg)) as im:
            return im.crop(box).tobytes()

    return pixels(frame) != pixels(latest)


def _reported_name(name: str) -> str:
    """A client's held-key name as the gate names it: mouse_left -> mouse,
    ctrl -> control, alt -> option, win -> cmd, rightctrl -> control. A name
    normalize_key does not know stays as sent, lowercased."""
    k = name.strip().lower()
    if k.startswith("mouse"):
        return "mouse"
    return _unside(normalize_key(k) or k)


class WireGate(SafetyGate):
    def __init__(self, session, decider):
        self.s = session
        cfg = session.cfg
        live = session.mode != "dry-run"
        super().__init__(
            decider,
            live=live,
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            # risk_check = "off" only applies to dry runs. In background and
            # drive mode, sends, deletes, purchases, payments and credentials
            # are always risk-checked, whatever the config file says; they ask
            # first unless the user turned confirmations off in the app.
            mode=cfg.risk_check if not live else "mutating",
            # Fork: approval = "refuse" keeps every confirmation in force so it can be refused (never
            # turned into an allow by the app's confirmations switch).
            confirmations=getattr(session, "confirmations", True) or getattr(cfg, "approval", "app") in ("refuse", "hermes"),
            platform=getattr(session, "platform", None),
            fast_path=cfg.risk_fast_path,
            # Fork (carlos/drive-10x): the second fast tier only in Drive, where acts_first would run
            # these steps anyway; the model is asked only where a confirmation could result.
            fast_press=session.mode == "drive" and bool(getattr(cfg, "risk_fast_press", False)),
        )

        self.held = session.held
        self.line = session.typed_line
        self.lands_on = None  # fork: the named control the line being finalized presses, set by the brain

    def reported_held(self) -> set[str]:
        """Keys the client says are down (client.state `held`), named as the
        gate names them (mouse_left is the mouse). The Windows and Linux
        clients send ctrl, alt and win, the gate's rules say control, option
        and cmd, so each name goes through normalize_key and loses its side
        (rightctrl is control). A report the gate cannot read counts as every
        modifier held."""
        names = self.s.state.get("held") or []
        if not isinstance(names, list) or not all(isinstance(k, str) for k in names):
            return set(MODIFIER_KEYS)
        return {_reported_name(k) for k in names}

    # The gate's own held set holds only keys it approved; the client
    # reports what is really down. After a desync (a reconnect with cmd
    # still down, the set cleared on Paused or Listening) either can miss a
    # key, so a key either one holds counts: `press delete` under a reported
    # cmd asks like `press cmd+delete`.
    def held_keys(self, held=()):
        return super().held_keys(set(held) | self.reported_held())

    def mouse_held(self, held=()):
        return super().mouse_held(set(held) | self.reported_held())

    async def ask(self, cmd, verdict):
        s = self.s
        if s.mode == "drive" and getattr(s.cfg, "drive_acts_first", True) and self._acts_first(cmd, verdict):
            # Fork (skydive/act_first.py): Drive acts first, like Skydive; only
            # irreversible or protected steps still wait for an answer.
            verdict.reason += " (Drive acts first)"
            return True
        if getattr(s.cfg, "approval", "app") == "hermes":
            # Fork (skydive/remote.py): the MCP caller decides; nothing is asked on screen.
            from ..skydive.remote import RemoteApprovals

            if s.remote is None:
                from ..skydive.remote import element_at

                def active():
                    t = s.tasks.active()
                    return t.id if t is not None else None

                def table():
                    t = getattr(getattr(s, "elements", None), "latest", None)
                    return t.elements if t is not None else None

                s.remote = RemoteApprovals(
                    app=lambda: s.state.get("frontmost_app"),
                    task_id=active,
                    target_of=lambda cmd: element_at(table(), cmd),
                    table=table,
                )
            return await s.remote(cmd, verdict)
        if getattr(s.cfg, "approval", "app") == "refuse":
            # Fork: nothing ever asks. What the gate would confirm (send, delete, pay, credentials,
            # quit) is refused quietly; the reason goes into the task result.
            verdict.reason += " (refused without asking: approval is off)"
            return False
        if getattr(s.cfg, "approval", "app") == "remote":
            # Fork: one-time code through the approval channel (skydive/approver.py).
            from ..skydive.approver import approver_for

            await s.label("Waiting for approval")
            try:
                return await approver_for(s)(cmd, verdict)
            finally:
                await s.label("Working")
        key = uuid.uuid4().hex
        await s.label("Waiting for you")
        # A floor on the target names what the line lands on: `press space
        # (button "Delete selected")`, `press #2 (button "OK" in dialog ...)`.
        target = (
            verdict.reason.removeprefix("target is ")
            if verdict.reason.startswith("target is ")
            else (verdict.reason if verdict.reason.startswith("the focused element") else "")
        )
        what = f"{cmd.raw} ({target})" if target else describe_command(cmd)
        approved = await s.request(
            key,
            "confirm.request",
            60,
            confirm_id=key,
            cmd_id=s.cmd_id,
            summary=what + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
            countdown_s=60,
        )
        await s.label("Working")
        return approved is True

    def _acts_first(self, cmd, verdict) -> bool:
        from ..commands import element_describe
        from ..skydive.act_first import acts_first
        from ..skydive.remote import element_at

        s = self.s
        table = getattr(getattr(s, "elements", None), "latest", None)
        try:
            el = element_at(table.elements if table is not None else None, cmd)
        except Exception:
            el = None
        task = s.tasks.active() if getattr(s, "tasks", None) is not None else None
        return acts_first(
            cmd.raw,
            verdict.reason,
            getattr(task, "title", "") or "",
            self.lands_on or (element_describe(el) if el else ""),
            getattr(verdict, "backend", "") or "",
        )

    async def finalize(self, cmd, v):
        v = self.ordered_verdict(cmd, v)
        s = self.s
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            risk=v.risk,
            reason=v.reason,
        )
        return await super().finalize(cmd, v)


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = (
        "The Demo model is scripted and runs in dry-run only. "
        "Switch to Dry-run, or pick a real model for Background or Drive."
    )

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


# How the apps name each keyed vendor (Settings > Models).
VENDOR_NAMES = {
    "openrouter": "OpenRouter",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
    "vercel": "Vercel AI Gateway",
    "typesafe": "Typesafe",
}


class MissingKey(ValueError):
    """The chosen model needs an API key that is not set (code `missing_key`).

    The message leads with "No key for <provider>." so it survives the Mac
    overlay's 40 characters."""

    def __init__(self, vendor: str, env: str, platform: str | None = None):
        """`platform`: the client's, from session.create (the Mac app sends none)."""
        self.vendor, self.env = vendor, env
        name = VENDOR_NAMES.get(vendor, vendor)
        if os.environ.get("FREEFALL_APP_KEYS") is not None:
            # Freefall.app started this brain (cli.APP_KEYS_ENV) and strips
            # inherited keys from it: a variable would never reach it.
            super().__init__(f"No key for {name}. Paste it in Settings > Models.")
        elif platform == "windows":
            # The Windows client has no settings screen. The brain keeps the
            # user's environment, and setx keeps the key for every later start.
            super().__init__(f"No key for {name}. Run setx {env} <your key> in a terminal, then start Freefall again.")
        elif platform == "linux":
            super().__init__(f"No key for {name}. Run export {env}=<your key>, then start Freefall from that terminal.")
        else:
            super().__init__(f"No key for {name}. Add it in Settings > Models, or export {env}=<your key>.")


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


class WireSink(Executor):
    def __init__(self, session, scripted=False):
        super().__init__(DryRunBackend(), session.clock)
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted
        self.clipboard_said = False
        # The brain's stop check (SessionBrain sets it): asked again after the
        # last await before a line is posted.
        self.stopping = lambda: False
        self.releasing = lambda: False

    async def execute(self, cmd, frame):
        s = self.s
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if s.mode == "guide" and cmd.verb not in GUIDE_VERBS:
            # The brain refuses these first; this holds even if a caller skips it.
            return ExecResult(cmd, error="guide_mode: Guide never acts")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb == "task":
            await s.publish_tasks()
        if s.local:
            s.sent_cmd_id = s.cmd_id  # runs here, in the brain: not withdrawn
            res = await super().execute(cmd, frame)
            if cmd.verb == "scroll" and res.error is None:
                s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
            return res
        s.validate_mode(s.mode)
        scoped = s.mode == "drive" and "capture.scoped" in getattr(s, "capabilities", ())
        if stale(cmd, frame, s.ring.newest(), s.clock.now(), scoped=scoped):
            return ExecResult(cmd, error="stale_target")
        if cmd.verb == "inspect":
            await s.emit("ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200)
        line = cmd.raw
        if cmd.verb == "open" and s.mode == "drive" and resolve_platform(getattr(s, "platform", None)) == "macos":
            from ..skydive.settings_panes import wire_open

            # Fork: `open "System Settings > Desktop & Dock"` goes to the Mac client as the pane's URL.
            if (pane := wire_open(cmd.args.get("text", ""))) is not None:
                line = f"open {quote(pane)}"
        item = dict(
            cmd_id=s.cmd_id,
            line=line,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode=s.mode,
        )
        if point := target(cmd, frame):
            item["target"] = point
        if cmd.args.get("prompt"):
            item["prompt"] = cmd.args["prompt"]  # fork: this macOS prompt, and no other, may be answered
        if cmd.verb == "copy":
            # The picture is cut from the frame the model looked at, so it is
            # exactly what it asked for and nothing the client did not send.
            image = crop_png(frame, cmd.args)
            if image is None:
                return ExecResult(cmd, error="bad_command: nothing to copy in that region")
            item["image"] = image
        if cmd.verb in ELEMENT_REF_VERBS:
            if cmd.args.get("table") is None:
                return ExecResult(cmd, error="no element table")
            # The client resolves #N in this table and re-reads the element.
            item["element"] = dict(table=cmd.args["table"], n=cmd.args["el"])
            if cmd.args.get("ax_only"):
                # The line took the gate's fast path: no click or keys at the
                # element's centre if AX focus fails (ax_focus_failed).
                item["ax_only"] = True
        if s.cmd_id == s.sent_cmd_id:
            # Fork: this id already went out, for the `open` that brought the task's app back or for a first
            # try. The client runs an id once and drops it after that without a word.
            s.serial += 1
            s.cmd_id = item["cmd_id"] = f"c_{s.serial:012d}"
        decided = s.clock.now()
        await s.label("Working")
        if self.stopping():
            # A stop or interrupt landed while the label went out: post nothing.
            return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
        if cmd.verb != "release" and not self.releasing() and s.frame_hold(frame) is not None:
            # A hold can arrive during the gate, confirmation or label. Even
            # after recovery this line still belongs to its pre-hold frame.
            return ExecResult(cmd, error=s.held_message())
        s.sent_cmd_id = s.cmd_id
        reply = await s.request(s.cmd_id, "computer.commands", 30, cmds=[item])
        if not reply or reply.get("ok") is not True:
            return ExecResult(cmd, error=(reply or {}).get("error") or "no acknowledgement")
        if cmd.verb in MUTATING:
            acked = s.clock.now()
            s.acted.append((acked, cmd.verb, cmd.raw))
            s.action_times.append(
                dict(
                    line=cmd.raw,
                    frame_t=frame.t,
                    decided_t=decided,
                    posted_t=client_to_session(reply.get("at"), s.ring.newest()),
                    acked_t=acked,
                )
            )
        if cmd.verb == "copy" and s.mode != "dry-run" and not self.clipboard_said:
            # The picture replaced whatever the user had copied: say so, once per task.
            self.clipboard_said = True
            await s.emit("say", text=CLIPBOARD_NOTICE)
        if cmd.verb == "scroll":  # "again" / "a little more" repeat it (instant.py)
            s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
        at = reply.get("at")
        client_t = (
            float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) else None
        )
        result = ExecResult(cmd, posted_t=s.clock.now(), posted_client_t=client_t)
        observed = reply.get("observed")
        if cmd.verb == "open" and isinstance(observed, dict) and observed.get("open") in OPEN_KINDS:
            result.opened_kind = observed["open"]
        if cmd.verb == "open" and s.mode == "drive" and isinstance(observed, dict):
            if display := app_name(observed.get("opened_app")):
                result.opened_app = display
        if s.mode == "drive" and isinstance(observed, dict) and observed.get("selected") == "nothing":
            result.selected_nothing = True
        if s.mode == "drive" and isinstance(observed, dict) and isinstance(now := observed.get("field"), str):
            was, chars = observed.get("field_before"), str(observed.get("field_chars"))
            result.field, result.field_before = now[:4000], was[:4000] if isinstance(was, str) else None
            result.field_chars = int(chars) if chars.isdecimal() and len(chars) < 12 else None
        return result


# Client refusals the planner can work around. Nothing was posted for any of
# them, so another turn is safe. A safety denial, a failed post or anything
# unknown still stops the task, and so does every refusal in Drive mode, where
# the real pointer and keyboard are in play.
# What a client's `observed.open` may say an `open` opened (docs/PROTOCOL.md).
def not_shown_because(app, frames, before, front, held) -> str:
    """Fork: why no picture after frame `before` shows `app`. `front`: the app the client says is in front; `held`: why
    it sends no pictures. Another app is never named: the task did not ask about it."""
    from ..skydive.task_apps import same

    if held:
        return held
    new = [f.meta for f in frames if f.seq > before and f.meta.get("meta_received")]
    if not new:
        return "no picture of the screen came after it was opened"
    if new[-1].get("app"):
        return "another app's window is in front"
    if new[-1].get("windows") != 0:
        return "its window came without the name of an app"
    return "it is in front but shows no window on this desktop" if same(front, app) else "another app is in front"


OPEN_KINDS = frozenset({"app", "folder", "url", "draft"})

RECOVERY_HINTS = {
    "no_target_app": 'no app is receiving input yet. Write open "App name" for the app you need, or click '
    "inside one of its windows first; system-wide shortcuts such as Spotlight do not work here.",
    "open_not_found": "no app or folder has that name on this computer. Use the exact app name, or do the job "
    "in an app that is already open.",
    "off_target_app": "this session is limited to one app, so another app or a folder cannot be opened. Do the "
    "task inside the shared app, or tell the user with say what you need them to share.",
    "element_disabled": "that element is disabled right now. Look at the screenshot for what must happen first.",
    "off_target_element": "that element is not in the app you are working in. Use the elements listed this turn.",
    "background_focus": "focusing that element would bring its app to the front, which Background mode never "
    "does. Click it by its position, or type into it with type #N; if it really needs focus, say so with say "
    "and ask the user to switch to Drive mode.",
}
MAX_RECOVERIES = 2  # refusals in a row before the task stops
FOCUS_REPORT_LAG_S = 1.2  # a client.state this long after a focus move reflects it


def _cmd_serial(cmd_id) -> int:
    """c_000000000012 -> 12; 0 for anything else (no command run yet)."""
    if isinstance(cmd_id, str) and cmd_id.startswith("c_") and cmd_id[2:].isdigit() and len(cmd_id) <= 24:
        return int(cmd_id[2:])
    return 0


# Fork: in Drive, the client refusals that posted nothing and say only that the
# line could not run as written (no app taking input, no such app, a disabled
# element) are feedback too, as in Background: the planner tries
# another way instead of the task ending on its first misstep. Safety denials
# (a gate "deny", a declined confirmation) carry no client error and still stop
# the task; Background-only refusals stay fail-closed in Drive.
# off_target_element stays out: the macOS client can return it after `type #N`
# already clicked the element (Executor.typeIntoElement), so it may have posted.
DRIVE_RECOVERABLE = frozenset({"no_target_app", "open_not_found", "element_disabled"})


def recoverable(error, mode):
    """The planner hint for a client refusal it may recover from, else None."""
    if not isinstance(error, str):
        return None
    code = error.split(":")[0].strip()
    if mode in ("background", "dry-run") or (mode == "drive" and code in DRIVE_RECOVERABLE):
        return RECOVERY_HINTS.get(code)
    return None


# Fork (carlos/drive-settings-recovery-shots): an element line (press #N, type #N, focus #N) that the
# client could not run in Drive. The client re-reads the element right before acting and posts nothing
# for any of these: the element changed or went away since the table, its number belongs to a table the
# client no longer holds, it took no AX focus on the fast path, or the click fallback had no frame or a
# covered centre. Live (Mac mini, build e3ef421, 22 Dec): a `press #7` on a System Settings switch failed
# and the whole task stopped at 191 s. Now the planner hears why, gets a fresh table and tries again, up
# to MAX_ELEMENT_RECOVERIES times in a row. off_target_element stays out (macOS `type #N` can return it
# after a real click), and safety denials carry no client error, so both still end the step.
ELEMENT_HINTS = {
    "stale_target": "that element changed or is gone since the list you used (numbers are renumbered every "
    "turn). Use this turn's Elements list; if the control is not listed, scroll or inspect to find it.",
    "ax_focus_failed": "that element did not take accessibility focus. Try press #N on it again from this "
    "turn's list, or click its position.",
    "no_frame_mapping": "the screen moved while the element was pressed. Use this turn's list and try again.",
    "off_target_window": "the element's centre is covered or off the window. Bring the window forward with "
    'open "App name", scroll the control into view, or use another element.',
}
MAX_ELEMENT_RECOVERIES = 3  # failed element lines in a row before the task stops


def element_recoverable(error, mode, verb):
    """The planner hint for a Drive element line the client refused before acting, else None."""
    if mode != "drive" or verb not in ELEMENT_REF_VERBS or not isinstance(error, str):
        return None
    return ELEMENT_HINTS.get(error.split(":")[0].strip())


# Fork (carlos/drive-privacy-typing-uitest), Drive only. hidden_window: the line would have landed in a
# window the picture does not show, so nothing was posted. The two *_unverified codes mean the client did
# act and could not see the result: the planner looks first and never simply writes the line again.
DRIVE_LOOK_HINTS = {
    "hidden_window": "another window is over that point, and Drive only acts in the window the screenshot shows. "
    'Bring the app you need forward with open "App name", then use the new screenshot.',
    "type_unverified": "the text was typed, but the field does not show it. It may be there partly or in another "
    "form: look at the field first. If it is wrong, take back only what was typed (press cmd+z, then look), then "
    "type the whole text once. Never type it again on top, and send nothing before the text is right.",
    "type_joined": "the text was typed, but directly against text that was already there (such as the -- line of a "
    "signature). Look at the field. Take back only what was typed (press cmd+z, then look), put the caret in the empty "
    "line at the top (press cmd+up), then type the whole text once. Keep the text that was there, and send nothing "
    "before the text is right.",
    "caret_unplaced": "the message holds only a signature and the caret could not be put above it, so nothing was "
    "typed. Click the empty line at the top of the message, then type the text once.",
    "select_all_unverified": "nothing is selected in this field, so do not type or press backspace as if it were. To clear it: "
    "press cmd+down, then press backspace once for every character it holds, all in one turn. Never press Return and send nothing.",
    "press_unverified": "the press may already have worked. Look at the screen first, and press again only if "
    "nothing happened. Never press Send again.",
}
# cmd+a selected nothing, in a text of several lines or cells. No word on how to delete it: it may be a whole note.
NOTHING_SELECTED = "cmd+a selected nothing here; nothing was deleted"
DRIVE_LOOK_HINTS["select_all_nothing"] = NOTHING_SELECTED
MAX_UNVERIFIED_TYPES = 3  # times one text may come back unverified before the task stops


def drive_look(error, mode):
    if mode != "drive" or not isinstance(error, str):
        return None
    if password_refused(error) == "unchecked":
        return FOCUS_FIRST
    return DRIVE_LOOK_HINTS.get(error.split(":")[0].strip())


def client_to_session(at, frame):
    """A client-clock time on the session clock, offset by the newest frame
    (its client timestamp vs when it reached the brain; on loopback the
    upload time, a few ms, is the error). None without both."""
    client_ts = frame.meta.get("client_ts") if frame is not None else None
    if not isinstance(at, (int, float)) or not isinstance(client_ts, (int, float)):
        return None
    return at + (frame.t - client_ts)


class SessionBrain(Brain):
    recording: Recording | None = None
    _recoveries = 0
    _element_recoveries = 0  # Drive element lines refused in a row (element_recoverable)
    _unverified = None  # text -> times the client typed it and could not read it back
    stops_on_refused_line = False  # _dispatch below stops or recovers on each line

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if isinstance(self.executor, WireSink):
            self.executor.stopping = self._stopping
            self.executor.releasing = lambda: self._releasing

    def frontmost_app(self):
        """The client's last report (client.state); None in Private mode when
        another app is in front, or before the first report."""
        name = self.executor.s.state.get("frontmost_app")
        return name if isinstance(name, str) else None

    def notes_app(self):
        """The target app when the session has one (input goes only there),
        else the app the client reports in front."""
        return self.executor.s.target_app or self.frontmost_app()

    def clicks_keep_app(self):
        """Keys go to the target's process whatever a click hits: Background
        mode with a target app, or Private capture (Drive posts keys to the
        target's pid there). In Drive with Screen capture, or without a
        target, keys follow the app in front or the app last pointed at, and a
        click on a covered part of a window moves them."""
        s = self.executor.s
        return bool(s.target_app) and (s.mode == "background" or bool(s.private_capture))

    async def front_bundle(self):
        """The bundle id the client reports for the app input goes to
        (client.state `frontmost_bundle`: in Private mode the target's, only
        while it is in front). Trusted only from a report whose focus was read
        after the last command this session sent finished (`after_cmd` is that
        command): an older one may name Notes while a scroll since sent keys
        to Slack (a move or scroll does not mark focus as moved). No report
        that fresh: None, and Return asks."""
        s = self.executor.s
        bundle = s.state.get("frontmost_bundle")
        if not isinstance(bundle, str) or len(bundle) > 255 or self.client_focus() is None:
            return None
        focus = s.state.get("ax_focus")
        if not isinstance(focus, dict) or _cmd_serial(focus.get("after_cmd")) != s.serial:
            return None
        return bundle

    def _note_focus_moved(self):
        # Kept on the session, not this brain: each task (and each Insert)
        # gets a new brain, and the client's report may predate any of them.
        super()._note_focus_moved()
        s = self.executor.s
        s.focus_moved_t = self._focus_moved_t
        s.focus_moved_serial = s.serial

    def client_focus(self):
        """The focused element of the target app (the frontmost app without
        one) from the client's last client.state `ax_focus`: {role, title,
        context?}, where context is the title and text of the dialog around
        it. Untrusted app text, read only by the safety gate.

        None when the report may predate the last line that moved focus.
        `after_cmd` names the last command the client had run when it started
        reading focus; a focus-moving line with a later id makes the report
        stale however recently it arrived (a slow read reports old focus).
        A report without `after_cmd` counts only before any line moved focus.
        Also, a report counts only once it arrived FOCUS_REPORT_LAG_S after
        that line ran, unless the client says it had `settled` when it was read
        (fork: a client reports only changes, so nothing may arrive later)."""
        s = self.executor.s
        f = s.state.get("ax_focus")
        if not isinstance(f, dict):
            return None
        lag = 0.0 if f.get("settled") is True else FOCUS_REPORT_LAG_S
        if getattr(s, "state_t", 0.0) < getattr(s, "focus_moved_t", 0.0) + lag:
            return None
        after = _cmd_serial(f.get("after_cmd"))
        if after < getattr(s, "focus_moved_serial", 0) or after > s.serial:
            # Older than the last focus move, or naming a command this
            # session never sent (c_999999999999): not a report to trust.
            return None
        role, title, context, around = (_clean_text(f.get(k)) for k in ("role", "title", "context", "around"))
        if not role:
            return None
        el = {"role": role[:64]}
        if title:
            el["title"] = title
        if context:
            el["dialog"] = context
        if around and not title:
            el["ancestor"] = around  # fork: where the nameless control is, as in the element table; no name of its own
        return el

    async def _start_in_app(self, task):
        """Fork, Drive with scoped pictures: a task that names an installed app starts there (a UI test on
        its web address), so the window that was in front before is never sent to the model."""
        from ..skydive import scope
        from ..skydive.task_apps import PROMPTS, same, same_site

        s, apps = self.executor.s, self.apps
        url = scope.first_url(task) if self.ui_test is not None else None
        app = None if url else scope.named_app(task)
        what = url or app
        if await apps.raw.wait_first(timeout=5.0) is None:
            return None  # no frames: _run says so
        frame = await apps.newest()
        shown = frame.meta.get("app")
        if what is None or (app and same(shown, app)):
            # No name: the app in front is the task's. A macOS prompt lies over that app and is not it.
            first = shown or (self.frontmost_app() if frame.meta.get("windows") == 0 else None)
            apps.own(first if (first or "").casefold() not in PROMPTS else None)
            apps.start()
            return None
        self.task = task
        cmd = parse_line(f"open {quote(what)}")
        before, now = frame.seq, self.clock.now()
        timing = ActionTiming(0, 0, cmd.raw, frame.t, now, now, now, now)
        self.timings.append(timing)
        await self._dispatch(cmd, timing, apps.view(frame))
        # A refused line also interrupts, so the failure is read before any stop.
        if self.killswitch.stopped and not timing.extra.get("error"):
            return None  # the user's stop: _run ends before it looks at a picture
        if timing.extra.get("verdict") not in ("allow", "confirm") or timing.extra.get("error"):
            code, _, detail = (timing.extra.get("error") or "").partition(": ")
            detail = f" ({_clean_text(detail)})" if code == "open_failed" and detail else ""
            return f"could not bring {what} to the front{detail}, so nothing on the screen was looked at"
        opened, elsewhere = self._opened, False

        def shows(f):
            nonlocal elsewhere
            name = f.meta.get("app")
            if f.seq <= before or not name:
                return False
            if url is None:
                return same(name, app) or same(name, opened)
            # The page itself has to say so: the browser may still show the one it had, somebody's mail.
            table = s.elements.latest
            if table is None or table.app != name or table.frame_seq < f.seq or not table.page:
                return False
            right = same_site(table.page.get("url"), url)
            elsewhere = elsewhere or not right
            return right

        wait = scope.WAIT_S if url is None else scope.PAGE_WAIT_S
        shown = await apps.raw.wait_for(shows, wait, poll=0.05)
        if shown is None:
            if url is not None:
                other = "; a different address showed up (another site or port, perhaps a redirect)" if elsewhere else ""
                return f"{what} did not show within {wait:.0f} s{other}, so nothing on the screen was looked at"
            held = getattr(s, "frames_held", None)
            why = not_shown_because(app, apps.raw.latest(1 << 16), before, self.frontmost_app(), held and held[0])
            return f"{what} did not come to the front ({why}), so nothing on the screen was looked at"
        apps.own(shown.meta["app"])
        apps.start(shown.seq)
        apps.raw.drop_before(shown.seq)
        s.fresh_after = max(s.fresh_after or 0.0, shown.t - 1e-6)
        return None

    def _scope_to_task(self):
        super()._scope_to_task()
        self.executor.s.task_apps = self.apps  # freefall_observe sees no more than the task (session.call)

    async def _dispatch(self, cmd, timing, frame, assessment=None, plan=None):
        if cmd.verb in ("point", "read") or self.refuses(cmd):
            # Not sent to the client: the pointer lane returns lines, and each
            # one comes back through this method (cmd id, gate, client ack).
            # Guide mode refuses acting lines before they get a command id.
            return await Brain._dispatch(self, cmd, timing, frame, assessment, plan)
        s = self.executor.s
        if (self.interrupted.is_set() or self.killswitch.stopped) and not self._releasing:
            self._not_run(cmd)
            if assessment:
                assessment.cancel()
            return
        if self._selected_nothing and cmd.verb in MUTATING:
            self._selected_nothing = False
            if cmd.verb != "type":  # a backspace would take what was never selected
                self._not_run(cmd)
                if assessment:
                    assessment.cancel()
                self._done_summary, self._refused_turn = None, True
                self.feedback.append(f"{NOTHING_SELECTED}. {cmd.raw} and the rest of that turn did not run")
                self.interrupt("nothing selected")
                return
        if self.refuses_draw(cmd, timing, assessment):
            return  # over a limit or not drawable on this client: no command id, the run goes on
        if self.skips_past_stroke_limit(cmd, timing, assessment):
            return  # past this turn's mouse-drawing limit: no command id, the run goes on next turn
        if self.refuses_long_type(cmd, timing, assessment):
            return  # too long for Windows Drive: no command id, the model splits it next turn
        if not s.local:
            self.executor.held.keys = list(s.state.get("held", []))
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        # Where the line will act, so the overlay can fly there while the gate
        # decides (feedback only: nothing is posted before the gate allows it,
        # and a denied or stopped line never reaches the client).
        preview = target(cmd, frame) if cmd.verb in MUTATING and cmd.verb != "copy" and s.mode != "guide" else None
        cmd_id = s.cmd_id
        if preview:
            await s.emit("computer.safety.started", cmd_id=cmd_id, target=preview, frame_seq=frame.seq)
        else:
            await s.emit("computer.safety.started", cmd_id=cmd_id)
        try:
            await super()._dispatch(cmd, timing, frame, assessment, plan)
        finally:
            if preview and s.sent_cmd_id != s.cmd_id:
                # It showed where it would act but never went out (blocked,
                # declined, stale target, repeat guard, stopped): the client
                # takes the overlay back instead of leaving it on that target.
                with suppress(Exception):
                    await s.emit("computer.safety.finished", cmd_id=cmd_id, withdrawn=True)
        timing.extra["cmd_id"] = s.cmd_id
        await self.report(timing)
        if timing.extra.get("repeat_skipped") or timing.extra.get("skipped") or timing.extra.get("replan"):
            # The repeat guard skipped it, or a stop landed while it was gated
            # and it was never sent: the stop or interrupt already in force
            # decides what happens next.
            return
        error = timing.extra.get("error")
        if error and (cmd.verb in draw.ALL_DRAW_VERBS or cmd.verb in READS_ITS_FRAME):
            # A drawing the client could not show (over a password field, too
            # many on screen, drawing paused), or an inspect the client failed:
            # the model gets the feedback line, nothing was acted on, the run
            # goes on. Interrupting here dropped the turn's `done` (public #938).
            return
        if (what := password_refused(error)) is not None and not (
            what == "unchecked" and self._element_recoveries < MAX_ELEMENT_RECOVERIES
        ):
            self._password_field(cmd, frame, what)
            return
        if error or timing.extra.get("verdict") == "deny":
            self._done_summary = None
            # A previous click may have succeeded. Its screen cannot verify the refused step.
            self._refused_turn = True
            self.interrupt("command rejected")
            element_hint = (
                element_recoverable(error, s.mode, cmd.verb) if timing.extra.get("verdict") != "deny" else None
            )
            if element_hint is None and timing.extra.get("verdict") != "deny":
                element_hint = drive_look(error, s.mode)
                if element_hint and error.startswith(("type_unverified", "type_joined", "caret_unplaced")):
                    self._unverified = self._unverified or {}
                    text = cmd.args.get("text", "")
                    self._unverified[text] = self._unverified.get(text, 0) + 1
                    if self._unverified[text] >= MAX_UNVERIFIED_TYPES:
                        self.killswitch.trigger("the text could not be typed into that field")
                        return
            if element_hint is not None:
                if self._element_recoveries >= MAX_ELEMENT_RECOVERIES:
                    self.killswitch.trigger(self._did_not_run(cmd, timing))
                    return
                # Nothing was posted: tell the planner, wait for a fresh frame (its table comes with it)
                # and let it replan.
                self._element_recoveries += 1
                code = error.split(":")[0]
                if code == "select_all_unverified":
                    code = _clean_text(error)
                ran = "ran but is not confirmed" if error.split(":")[0].endswith(("_unverified", "_joined")) else "did not run"
                self.feedback.append(
                    f"{NOTHING_SELECTED}. The rest of that turn did not run"
                    if code == "select_all_nothing"
                    else f"{cmd.raw} {ran} ({code}): {element_hint}"
                )
                self._log("element_recovery", line=cmd.raw, error=error.split(":")[0], n=self._element_recoveries)
                if error.startswith("stale_target") and not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
                return
            if error == "stale_target":
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            elif (hint := recoverable(error, s.mode)) and self._recoveries < MAX_RECOVERIES:
                # The client refused the line and posted nothing: tell the
                # planner why and let it try another way on the next turn.
                self._recoveries += 1
                self.feedback.append(f"{cmd.raw} did not run ({error.split(':')[0]}): {hint}")
            else:
                self.killswitch.trigger(self._did_not_run(cmd, timing))
        elif cmd.verb == "note":
            await s.publish_tasks()
        elif cmd.verb in MUTATING:
            self._recoveries = self._element_recoveries = 0
            if self.recording is not None and timing.extra.get("verdict") in ("allow", "confirm"):
                hit = None
                if cmd.verb in COORD_VERBS:
                    x, y = ("x1", "y1") if cmd.verb == "drag" else ("x", "y")
                    hit = self._hit(cmd.args[x], cmd.args[y])
                self.recording.acknowledge(cmd, hit)

    def _control(self, cmd) -> str:
        """The name of the control a line acts on, "" when it has none. Never the text a line types."""
        el = command_element(cmd) or self._pays(cmd)
        if el is None and cmd.verb in ("type", "paste", "press"):
            el = self.client_focus()
        elif el is None:
            el = next(iter(self._elements_under(cmd)), None)
        return (element_name(el) or cmd.label or "")[:80] if el else ""

    def _did_not_run(self, cmd, timing) -> str:
        """Fork: what the person is told when a refused or failed line ends the task: which control, and why."""
        from ..skydive.act_first import PAY_REASON, payment_control

        name, reason, error = self._control(cmd), timing.extra.get("reason") or "", timing.extra.get("error")
        typing = cmd.verb in ("type", "el_type", "paste")
        if HARD_STOP_SECRET in reason:
            return SECRET_NAMED.format(field=f'the field "{name}"' if name else "that field")
        els = [el for el in (self._pays(cmd), command_element(cmd)) if el]
        if not error and not typing and (reason.startswith(PAY_REASON) or payment_control(els)):
            return f'{quote(name) if name else "that control"} pays or orders, so it was not pressed. Press it yourself if you want that'
        line = {"el_type": "typing", "type": "typing", "paste": "pasting"}.get(cmd.verb, cmd.verb.removeprefix("el_"))
        what = f"{line} {'into ' if typing else ''}{quote(name)}" if name else line if typing else cmd.as_written[:80]
        return f"{what.strip()} {'failed' if error else 'was refused'}: {_clean_text(str(error or reason)) or 'no reason given'}"

    def _password_field(self, cmd, frame, what):
        """Fork: the Mac app found a password field where the text would go. The task ends with a plain message; a
        UI test lists the field for a person and carries on, unless another app keeps the keyboard."""
        from ..skydive.ui_test import REFUSED_STOP

        self._done_summary = None
        self._refused_turn = True
        self.interrupt("command rejected")
        if self.ui_test is None or what in ("other_app", "unchecked"):
            name = self._control(cmd) if what == "named" else ""
            self.killswitch.trigger(SECRET_NAMED.format(field=f'the field "{name}"') if name else PASSWORD_REFUSED[what])
            return
        el = command_element(cmd)
        if el is None:
            secure = [e for e in (self.table.elements.values() if self.table else ()) if secure_element(e)]
            el = secure[0] if len(secure) == 1 else {"role": "AXSecureTextField", "title": "a password field"}
        self.feedback.append(f"{cmd.as_written} did not run: {self.ui_test.refuse(cmd, el, HARD_STOP_SECRET, frame.jpeg)}.")
        if self.ui_test.refused.spent():
            self.killswitch.trigger(REFUSED_STOP)

    def refuses_long_type(self, cmd, timing, assessment) -> bool:
        """A Windows Drive `type` line over WINDOWS_DRIVE_TYPE_CHARS is refused
        before it gets a command id or reaches the gate. The rest of the turn
        is skipped (a Return after it must not submit half a text) and the
        model is told to split the line; refused too often in a row, the task
        stops, as for a client refusal."""
        s = self.executor.s
        why = type_too_long(cmd, s.mode, s.platform)
        if why is None:
            return False
        self._not_run(cmd)
        if assessment is not None:
            assessment.cancel()
        timing.dispatched_t = self.clock.now()
        timing.extra["verdict"] = "deny"
        timing.extra["type_too_long"] = True
        self.confirmed.append(f"type ({len(cmd.args['text'])} characters) (refused: too long for Windows Drive)")
        self.print(f"  REFUSED type of {len(cmd.args['text'])} characters: over {WINDOWS_DRIVE_TYPE_CHARS}")
        self._log("type_too_long", chars=len(cmd.args["text"]))
        self._finish_timing(timing)
        self._done_summary = None
        self._refused_turn = True
        self.interrupt("command rejected")
        if self._recoveries < MAX_RECOVERIES:
            self._recoveries += 1
            self.feedback.append(why)
        else:
            self.killswitch.trigger("the text is too long to type here in one piece")
        return True

    async def report(self, timing):
        cmd_id = timing.extra.get("cmd_id")
        if cmd_id is None:
            # Refused in the brain before it got a command id (a system
            # shortcut in Background mode, guide mode, a drawing past its
            # limit): the client never ran it, so there is nothing to time.
            # Outside dry-run such a line still gets an app-response watcher,
            # and report_updates used to crash the task here (public #1226).
            return
        c = timing.clocks()
        await self.executor.s.emit(
            "clock.report",
            cmd_id=cmd_id,
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _turn(self, turn):
        result = await super()._turn(turn)
        await self.report_updates()
        return result

    async def run(self, task):
        try:
            result = await super().run(task)
        finally:
            # Fork (skydive/remote.py): approvals armed for this task end with it.
            s = self.executor.s
            remote = getattr(s, "remote", None)
            if remote is not None:
                active = s.tasks.active()
                remote.end_task(active.id if active is not None else None)
        await self.report_updates()
        return result

    async def raw(self, lines):
        frame = self.ring.newest()
        if not frame or not lines:
            raise ValueError("need a frame and at least one command")
        # The table read for this frame, as a planner turn waits for it
        # (BrainLoop._turn): the client sends it just after the frame.
        table = await self.elements.wait_for(frame.seq, frame.width, frame.height) if self.elements else None
        commands = [parse_line(line, width=frame.width, height=frame.height, elements=table) for line in lines]
        if any(not isinstance(c, Command) or "\n" in line or "\r" in line for c, line in zip(commands, lines)):
            raise ValueError("invalid command batch")
        self.task = "Direct commands"
        # Keys an earlier act holds down turn these lines into chords, as in a turn.
        self._planned_held = set(self.gate.held)
        with self.acting():
            try:
                for i, cmd in enumerate(commands, 1):
                    if self.elements:
                        # The gate names what a pixel click lands on from this
                        # table (`_plan`, then the name and dialog floors). A
                        # direct command has no task words for the offline
                        # decider to score, so without it a click on Send ran
                        # as an ordinary click (public #1573). Each line reads
                        # the table for the newest frame: an earlier line of
                        # the batch may have opened a dialog.
                        newest = self.ring.newest() or frame
                        self.table = await self.elements.wait_for(newest.seq, frame.width, frame.height)
                    t = self.clock.now()
                    await self._dispatch(cmd, ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t), frame)
                    last = self.timings[-1].extra
                    if self.interrupted.is_set() or last["verdict"] == "deny" and not last.get("soft"):
                        break
            finally:
                # MCP act, Live act and Insert end here, and the caller then goes
                # back to Listening: never leave the mouse button down.
                await self._let_go_bounded("direct commands ended")
        return self.confirmed

    async def _release_after_stalled_move(self):
        """The move back stalled: send `release mouse` without waiting for
        its acknowledgement. The client runs lines in order, so the button
        goes up after the move, where it went down."""
        s = self.executor.s
        frame = self.ring.newest()
        if s.local or frame is None:
            return
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        item = dict(cmd_id=s.cmd_id, line="release mouse", seq=frame.seq, frame_seq=frame.seq, mode=s.mode)
        await s.emit("computer.commands", cmds=[item])
