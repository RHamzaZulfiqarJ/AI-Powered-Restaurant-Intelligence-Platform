"""Keep this process at full CPU speed on Windows (Module 4.1).

Windows 11 "power throttling" (EcoQoS) runs processes it considers in the background,
e.g. a console that is not the active window, on efficiency cores at low clock. On a
hybrid laptop CPU this made every CPU step of the pipeline about 3x slower part of
the time (face blurring 42 → 186 ms, tracking 2.5 → 10 ms), so the processing rate
depended on which window had focus. A video-analysis worker should not be throttled.

``SetProcessInformation(ProcessPowerThrottling)`` with the execution-speed bit in
``ControlMask`` and cleared in ``StateMask`` opts the process out (documented API;
Windows 10 1709+). Elsewhere this does nothing.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

logger = logging.getLogger(__name__)

PROCESS_POWER_THROTTLING = 4  # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
POWER_THROTTLING_CURRENT_VERSION = 1
POWER_THROTTLING_EXECUTION_SPEED = 0x1


class _ThrottlingState(ctypes.Structure):
    _fields_ = (
        ("Version", ctypes.c_ulong),
        ("ControlMask", ctypes.c_ulong),
        ("StateMask", ctypes.c_ulong),
    )


def disable_power_throttling() -> bool:
    """Opt this process out of Windows power throttling; ``True`` if it took effect."""
    if sys.platform != "win32":
        return False
    state = _ThrottlingState(POWER_THROTTLING_CURRENT_VERSION, POWER_THROTTLING_EXECUTION_SPEED, 0)
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # Declared types: the default int would cut the 64-bit pseudo-handle (-1) short.
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetProcessInformation.argtypes = (
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
        )  # fmt: skip
        kernel32.SetProcessInformation.restype = wintypes.BOOL
        ok = bool(
            kernel32.SetProcessInformation(
                kernel32.GetCurrentProcess(),
                PROCESS_POWER_THROTTLING,
                ctypes.byref(state),
                ctypes.sizeof(state),
            )
        )
    except (AttributeError, OSError) as exc:  # very old Windows: no such call
        logger.warning("cannot turn off power throttling: %s", exc)
        return False
    if not ok:
        logger.warning("cannot turn off power throttling (error %d)", ctypes.get_last_error())
    return ok
