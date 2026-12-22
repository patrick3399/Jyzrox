"""Open-file usage of the worker process.

At the soft RLIMIT_NOFILE every job that opens a file or socket fails with
"[Errno 24] Too many open files" until a restart, so usage is watched like memory.
"""

import os
import resource
from typing import NamedTuple


class OpenFiles(NamedTuple):
    used: int
    limit: int


def sample() -> OpenFiles | None:
    """Return current usage, or None when it cannot be read or has no limit."""
    try:
        used = len(os.listdir("/proc/self/fd")) - 1  # listing opens one descriptor itself
        limit = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    except OSError:
        return None
    if limit <= 0 or limit == resource.RLIM_INFINITY:
        return None
    return OpenFiles(used=used, limit=limit)
