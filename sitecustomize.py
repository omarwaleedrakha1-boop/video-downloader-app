"""Auto-imported by Python in the yt-dlp child process (PYTHONPATH points here).

Installing netguard at interpreter start means yt-dlp's own requests, its
redirect handling and its media fetches all go through the destination check.
Import failure is loud on purpose: a child that cannot load the guard must not
silently run unguarded. The app also proves the guard is live at startup.
"""

import netguard  # noqa: F401  (importing has the side effect of patching sockets)

if not getattr(netguard, "GUARD_ACTIVE", False):
    raise RuntimeError("netguard loaded but did not install its socket patches")
