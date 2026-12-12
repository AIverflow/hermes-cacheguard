"""The clock shown in cacheguard's short lines."""

from __future__ import annotations

import time


def _clock() -> str:
    """The time shown in the result line, on the clock of the machine running Hermes."""
    return time.strftime("%H:%M")
