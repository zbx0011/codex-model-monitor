"""Show the existing overlay, or start its supervisor if needed."""
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import sys
import time
root = Path(__file__).resolve().parent
kernel = ctypes.windll.kernel32
kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel.CreateEventW.restype = wintypes.HANDLE
kernel.SetEvent.argtypes = [wintypes.HANDLE]
kernel.CloseHandle.argtypes = [wintypes.HANDLE]
handle = kernel.CreateEventW(None, False, False, 'Local\\CodexModelMonitorShow')
if not handle:
    raise ctypes.WinError()
try:
    kernel.SetEvent(handle)
    subprocess.Popen([sys.executable, str(root / 'codex_model_monitor_watchdog.py')], cwd=str(root), creationflags=subprocess.CREATE_NO_WINDOW)
    time.sleep(8)
finally:
    kernel.CloseHandle(handle)
