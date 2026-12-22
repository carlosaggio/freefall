"""Fork (carlos/drive-privacy-typing-uitest): does a link of the tested site answer? For the ui-test report.

Only an address the ui-test hands over: http or https, on the site under test, without a query, and never a
payment, sign-in, sign-out or deleting link (skydive/ui_test.py decides that). One HEAD request, or a GET when
the server does not take HEAD; no cookies, no sign-in, nothing of the body is read. A redirect is followed on
the same host only, so nothing outside the site is ever asked. Certificates are always checked.
"""

from __future__ import annotations

import http.client
import ssl
from urllib.parse import urljoin, urlsplit

TIMEOUT_S = 4.0
FINISH_S = 5.0  # how long the end of a test waits for answers still out
MAX_LINKS = 60  # per test
AT_ONCE = 6
MAX_REDIRECTS = 3


def _ask(method: str, url: str) -> tuple[int, str | None]:
    u = urlsplit(url)
    if u.scheme == "https":
        conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=TIMEOUT_S, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=TIMEOUT_S)
    try:
        conn.request(method, u.path or "/", headers={"User-Agent": "Freefall-ui-test", "Accept": "*/*"})
        reply = conn.getresponse()
        return reply.status, reply.getheader("Location")
    finally:
        conn.close()


def status_of(url: str) -> int | None:
    """The HTTP status `url` ends on, or None when nothing answered (or its certificate is not valid)."""
    host = urlsplit(url).netloc
    status = None
    try:
        for _ in range(MAX_REDIRECTS + 1):
            status, to = _ask("HEAD", url)
            if status in (405, 501):
                status, to = _ask("GET", url)
            if status not in (301, 302, 303, 307, 308) or not to:
                return status
            onward = urljoin(url, to)
            if (
                urlsplit(onward).netloc != host
                or urlsplit(onward).scheme not in ("http", "https")
                or urlsplit(onward).query
            ):
                return status  # it leads on, to a place this check does not visit
            url = onward
        return status
    except (OSError, http.client.HTTPException, ValueError):
        return None


def broken(status: int) -> bool:
    return status in (404, 410) or status >= 500
