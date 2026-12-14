#!/usr/bin/env python3
"""Keep the Codex model monitor alive across Codex restarts.

The monitor itself owns the Tk window and hides it when Codex is minimized,
closed, or behind another application.  This small supervisor is launched by
the Windows Startup shortcut so an unexpected monitor exit cannot leave the
overlay permanently missing.  A deliberate clean close is respected until
Codex has gone away and is started again.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
import logging
from logging.handlers import RotatingFileHandler


MONITOR_NAME = "codex_model_monitor.py"
RESTART_DELAY_SECONDS = 1.0
POLL_SECONDS = 1.0


def _monitor_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), MONITOR_NAME)


def _codex_present() -> bool:
    """Use the monitor's same window matcher so restart behavior is consistent."""
    try:
        directory = os.path.dirname(os.path.abspath(__file__))
        if directory not in sys.path:
            sys.path.insert(0, directory)
        from codex_model_monitor import choose_codex_window

        return choose_codex_window()[0] is not None
    except Exception:
        # If process inspection is temporarily unavailable, let the child
        # monitor continue polling on its own instead of killing the loop.
        return False


def _single_instance_mutex():
    """Return a process-held mutex, or None when another watchdog exists."""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        mutex = kernel32.CreateMutexW(None, True, "Local\\CodexModelMonitorWatchdog")
        ERROR_ALREADY_EXISTS = 183
        if not mutex or kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            return None
        return mutex
    except (AttributeError, OSError, TypeError):
        # The production target is Windows; retaining a best-effort fallback
        # keeps the module importable in test environments.
        return True


def _launch_monitor() -> subprocess.Popen[bytes]:
    monitor = _monitor_path()
    interpreter = sys.executable
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        [interpreter, monitor],
        cwd=os.path.dirname(monitor),
        close_fds=True,
        creationflags=creationflags,
    )


def _wait_for_codex_restart() -> None:
    """After a deliberate close, wait for a full Codex exit/start cycle."""
    saw_absent = False
    while True:
        present = _codex_present()
        if not present:
            saw_absent = True
        elif saw_absent:
            return
        time.sleep(POLL_SECONDS)


def main() -> None:
    if os.name != "nt":
        raise SystemExit("此守护进程目前只支持 Windows。")
    mutex = _single_instance_mutex()
    if mutex is None:
        return
    # Keep the mutex handle referenced for the entire supervisor lifetime.
    _ = mutex

    logging.info("Launching monitor")
    monitor = _launch_monitor()
    while True:
        code = monitor.wait()
        logging.info("Monitor exited: %s", code)
        if code == 0:
            # The monitor's close action is intentional.  Do not immediately
            # resurrect it over the user's current Codex session.
            _wait_for_codex_restart()
        else:
            # A crash/forced termination should recover without user action.
            time.sleep(RESTART_DELAY_SECONDS)
        logging.info("Launching monitor")
        monitor = _launch_monitor()


if __name__ == "__main__":
    log_dir = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "CodexModelMonitor")
    os.makedirs(log_dir, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=[RotatingFileHandler(os.path.join(log_dir, "watchdog-v2.log"), maxBytes=1000000, backupCount=2, encoding="utf-8")])
    logging.info("Supervisor starting")
    try:
        main()
    except Exception:
        logging.exception("Supervisor failed")
        raise
