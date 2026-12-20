"""Local Vite or a single hosted HTTPS origin behind Caddy."""
import os
from collections import OrderedDict, deque
from time import monotonic

site = os.getenv("VOICE_ORIGIN", "")
if site and not site.startswith("https://"):
    raise RuntimeError("VOICE_ORIGIN must be HTTPS")
windows = OrderedDict()


def allowed(headers):
    origin = headers.get("origin")
    if site:
        return origin == site
    return not origin or origin == "http://" + headers.get("host", "")


def admitted(headers, route):
    if not site:
        return True
    # Caddy overwrites this header on the private speech network.
    key = (headers.get("x-voice-client", "unknown"), route)
    now = monotonic()
    window = windows.setdefault(key, deque())
    windows.move_to_end(key)
    if len(windows) > 4096:
        windows.popitem(last=False)
    while window and now - window[0] >= 60:
        window.popleft()
    if len(window) >= (45 if route == "synthesize" else 12):
        return False
    window.append(now)
    return True
