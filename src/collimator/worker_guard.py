"""Pool workers that exit when the process that started them is gone."""

from __future__ import annotations

import os
import threading
import time

_POLL_SECONDS = 5.0


def exit_with_parent() -> None:
    """Call first in a pool worker's initializer.

    A stopped run's pool workers are reparented, not stopped: on 2026-12-04, 119
    of them left by killed scoring runs held 125 GiB and kept the nightly waiting
    for memory for two hours. PR_SET_PDEATHSIG fires when the *thread* that
    started a worker exits, which pools do routinely, so the worker polls for a
    new parent instead.
    """
    parent = os.getppid()

    def watch() -> None:
        while True:
            time.sleep(_POLL_SECONDS)
            if os.getppid() != parent:
                os._exit(1)

    threading.Thread(target=watch, name="exit-with-parent", daemon=True).start()
