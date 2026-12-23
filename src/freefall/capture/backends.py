"""Screen grab backends. Each returns a PIL image already at the target size.

- ScreenCaptureKit (macOS 14+): SCScreenshotManager with an SCContentFilter
  that can exclude apps by bundle id. The GPU scales to the target size, so a
  5K display costs about the same as a 1280 px one.
- mss: portable fallback (CGWindowListCreateImage on macOS). Scales on CPU.
"""

from __future__ import annotations

import sys
import threading
import time

from PIL import Image

from ..types import DisplayGeometry
from .gate import downscale, fit_size


class CaptureError(RuntimeError):
    pass


def _cgimage_to_pil(cgimage) -> Image.Image:
    import Quartz as Q

    w = Q.CGImageGetWidth(cgimage)
    h = Q.CGImageGetHeight(cgimage)
    bpr = Q.CGImageGetBytesPerRow(cgimage)
    data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(cgimage))
    img = Image.frombuffer("RGBA", (w, h), bytes(data), "raw", "BGRA", bpr, 1)
    return img.convert("RGB")


def _wait(fn, timeout: float = 5.0):
    """Call an ObjC API that takes a completion handler; block for its result."""
    done = threading.Event()
    box: dict = {}

    def handler(*args):
        box["args"] = args
        done.set()

    fn(handler)
    if not done.wait(timeout):
        raise CaptureError("ScreenCaptureKit timed out")
    return box["args"]


class SCKBackend:
    name = "screencapturekit"
    pin_display = False  # a filter with few windows is cropped to them and scaled up unless told not to

    def __init__(self, exclude_bundle_ids: list[str] | None = None, shows_cursor: bool = True):
        import ScreenCaptureKit  # noqa: F401  (import check)

        self.exclude = set(exclude_bundle_ids or [])
        self.shows_cursor = shows_cursor
        self._filter = None
        self._filter_display: int | None = None
        self._filter_at = 0.0

    def _content(self):
        import ScreenCaptureKit as SCK

        content, error = _wait(
            lambda h: (
                SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                    False, True, h
                )
            )
        )
        if content is None:
            raise CaptureError(f"no shareable content (Screen Recording permission?): {error}")
        return content

    def _get_filter(self, display: DisplayGeometry):
        import ScreenCaptureKit as SCK

        now = time.monotonic()
        if self._filter is not None and self._filter_display == display.display_id and now - self._filter_at < 5.0:
            return self._filter
        content = self._content()
        sc_display = next((d for d in content.displays() if int(d.displayID()) == display.display_id), None)
        if sc_display is None:
            raise CaptureError(f"display {display.display_id} not shareable")
        apps = [a for a in content.applications() if a.bundleIdentifier() in self.exclude]
        self._filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
            sc_display, apps, []
        )
        self._filter_display = display.display_id
        self._filter_at = now
        return self._filter

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        import ScreenCaptureKit as SCK

        filt = self._get_filter(display)
        w, h = fit_size(int(display.width_pt * display.scale), int(display.height_pt * display.scale), max_edge)
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(w)
        cfg.setHeight_(h)
        cfg.setShowsCursor_(self.shows_cursor)
        cfg.setScalesToFit_(True)
        if self.pin_display:
            import Quartz as Q

            cfg.setSourceRect_(Q.CGRectMake(0, 0, display.width_pt, display.height_pt))
        image, error = _wait(
            lambda hnd: SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(filt, cfg, hnd)
        )
        if image is None:
            raise CaptureError(f"capture failed: {error}")
        return _cgimage_to_pil(image)


class MSSBackend:
    name = "mss"

    def __init__(self) -> None:
        import mss

        # mss objects are thread-affine on Windows (capture runs on the
        # Capturer thread), so create one per grab instead of sharing it.
        self._mss = mss.MSS

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        region = {
            "left": int(display.x),
            "top": int(display.y),
            "width": int(display.width_pt),
            "height": int(display.height_pt),
        }
        with self._mss() as sct:
            shot = sct.grab(region)
        # ScreenShot.bgra copies the whole buffer. Pillow can read raw directly
        # and still give us an independent RGB image.
        pixels = getattr(shot, "raw", None)
        if pixels is None:
            pixels = shot.bgra
        img = Image.frombytes("RGB", shot.size, pixels, "raw", "BGRX")
        return downscale(img, max_edge)


def front_windows(rows: list[dict], pid: int | None) -> list[tuple[int, float, float, float, float]]:
    """(number, x, y, w, h) of what a live CLI run may show: the front window of the app in front and the
    untitled windows of that app above it (menus, sheets, pop-ups). `rows` is the window list, front to
    back. Nothing when the app or its window is not known. The Mac app decides the same with more to go on
    (app/Sources/FreefallCore/DriveScope.swift)."""
    above = []
    for r in rows:
        x, y, w, h = r["rect"]
        if pid is None or r["pid"] != pid or r.get("alpha", 1) <= 0 or w < 1 or h < 1:
            continue
        if r["layer"] == 0 and r.get("title"):
            touching = [a for a in above if a[1] < x + w and x < a[1] + a[3] and a[2] < y + h and y < a[2] + a[4]]
            return [*touching, (r["number"], x, y, w, h)]
        if not r.get("title"):
            above.append((r["number"], x, y, w, h))
    return []


class FrontWindowBackend(SCKBackend):
    """Fork: `freefall run --live` acts for real, so, like Drive in the app, its pictures show only the front
    window and are black elsewhere, at the display's own size."""

    pin_display = True

    def __init__(self, front_pid=None, **kwargs):
        super().__init__(**kwargs)
        if front_pid is None:
            from ..act.focus import MacFrontApp

            front_pid = MacFrontApp().front_pid
        self.front_pid = front_pid

    @staticmethod
    def _rows() -> list[dict]:
        import Quartz as Q

        return [
            {
                "number": int(w[Q.kCGWindowNumber]),
                "pid": int(w[Q.kCGWindowOwnerPID]),
                "layer": int(w.get(Q.kCGWindowLayer, 0)),
                "alpha": float(w.get(Q.kCGWindowAlpha, 1)),
                "title": str(w.get(Q.kCGWindowName) or ""),
                "rect": tuple(float(w[Q.kCGWindowBounds][k]) for k in ("X", "Y", "Width", "Height")),
            }
            for w in Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID) or []
        ]

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        wins = front_windows(self._rows(), self.front_pid())
        size = fit_size(int(display.width_pt * display.scale), int(display.height_pt * display.scale), max_edge)
        black = Image.new("RGB", size)
        self._ids = {w[0] for w in wins}
        if not wins or self._get_filter(display) is None:
            return black
        shot = super().grab(display, max_edge)
        # Only windows still where they were: one that moved meanwhile waits for the next picture.
        sx, sy = shot.width / display.width_pt, shot.height / display.height_pt
        out = Image.new("RGB", shot.size)
        for _, x, y, w, h in wins:
            box = (
                max(0, int((x - display.x) * sx)),
                max(0, int((y - display.y) * sy)),
                min(shot.width, round((x + w - display.x) * sx)),
                min(shot.height, round((y + h - display.y) * sy)),
            )
            if box[2] > box[0] and box[3] > box[1]:
                out.paste(shot.crop(box), box[:2])
        return out

    def _get_filter(self, display: DisplayGeometry):
        import ScreenCaptureKit as SCK

        key = (display.display_id, frozenset(self._ids))
        if self._filter is not None and self._filter_display == key:
            return self._filter
        content = self._content()
        sc_display = next((d for d in content.displays() if int(d.displayID()) == display.display_id), None)
        if sc_display is None:
            raise CaptureError(f"display {display.display_id} not shareable")
        wins = [w for w in content.windows() if int(w.windowID()) in self._ids]
        if not wins:  # gone already; a filter with no window is an error
            self._filter = None
            return None
        self._filter = SCK.SCContentFilter.alloc().initWithDisplay_includingWindows_(sc_display, wins)
        self._filter_display = key
        return self._filter


def live_backend(prefer: str = "auto", exclude_bundle_ids: list[str] | None = None):
    """Capture for a run that acts. On a Mac only the front window; a backend that cannot do that is refused."""
    if sys.platform != "darwin":
        return make_backend(prefer, exclude_bundle_ids)
    if prefer not in ("auto", "sck", "screencapturekit"):
        raise CaptureError("a live run shows only the front window, which needs ScreenCaptureKit; leave --capture-backend out")
    return FrontWindowBackend()


def make_backend(prefer: str = "auto", exclude_bundle_ids: list[str] | None = None):
    errors = []
    if sys.platform == "win32":
        if exclude_bundle_ids:
            raise CaptureError("--exclude-app requires macOS. Windows captures the entire selected display.")
        if prefer in ("sck", "screencapturekit"):
            raise CaptureError("sck is macOS-only; use --capture-backend mss on Windows")
        if prefer == "auto":
            prefer = "mss"
    if prefer in ("auto", "sck", "screencapturekit"):
        try:
            return SCKBackend(exclude_bundle_ids)
        except Exception as exc:  # pyobjc missing or macOS < 14
            errors.append(f"sck: {exc}")
    if prefer in ("auto", "mss"):
        try:
            return MSSBackend()
        except Exception as exc:
            errors.append(f"mss: {exc}")
    raise CaptureError("; ".join(errors) or f"unknown capture backend {prefer}")
