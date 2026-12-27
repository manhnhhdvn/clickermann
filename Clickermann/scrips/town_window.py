"""Read-only Win32 ownership diagnostics for a physical game crop."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import ntpath
import os
import re


@dataclass(frozen=True)
class WindowOwner:
    status: str = "unavailable"
    hwnd: int = 0
    pid: int = 0
    window_class: str = ""
    label: str = ""


def _function(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


def window_owner(rect: tuple[int, int, int, int]) -> WindowOwner:
    if os.name != "nt":
        return WindowOwner()
    try:
        return _windows_owner(*rect)
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        # A failed probe can remove permission to attach an image, never to recover Town.
        return WindowOwner()


def _windows_owner(x: int, y: int, width: int, height: int) -> WindowOwner:
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _function(user, "SetProcessDpiAwarenessContext", wintypes.BOOL, wintypes.HANDLE)(ctypes.c_void_p(-4))
    except AttributeError:
        _function(user, "SetProcessDPIAware", wintypes.BOOL)()
    hwnd = wintypes.HWND
    uint = wintypes.UINT
    dword = wintypes.DWORD
    point_window = _function(user, "WindowFromPoint", hwnd, wintypes.POINT)
    ancestor = _function(user, "GetAncestor", hwnd, hwnd, uint)

    def root_at(px, py):
        hit = point_window(wintypes.POINT(px, py))
        return ancestor(hit, 2) if hit else None  # GA_ROOT

    root = root_at(x + width // 2, y + height // 2)
    if not root:
        return WindowOwner()
    pid = dword()
    if not _function(user, "GetWindowThreadProcessId", dword, hwnd, ctypes.POINTER(dword))(root, ctypes.byref(pid)):
        return WindowOwner()
    basic = {"hwnd": root, "pid": pid.value}
    handle = _function(kernel, "OpenProcess", wintypes.HANDLE, dword, wintypes.BOOL, dword)(0x1000, False, pid)
    if not handle:
        return WindowOwner(**basic)
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = dword(len(buf))
        query = _function(kernel, "QueryFullProcessImageNameW", wintypes.BOOL,
                          wintypes.HANDLE, dword, wintypes.LPWSTR, ctypes.POINTER(dword))
        if not query(handle, 0, buf, ctypes.byref(size)):
            return WindowOwner(**basic)
        if ntpath.basename(buf.value).casefold() != "hd-player.exe":
            return WindowOwner("other", **basic)
    finally:
        _function(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)(handle)

    # Only recognized class/title formats can leave this process.
    buf = ctypes.create_unicode_buffer(96)
    get_name = _function(user, "GetClassNameW", ctypes.c_int, hwnd, wintypes.LPWSTR, ctypes.c_int)
    get_title = _function(user, "GetWindowTextW", ctypes.c_int, hwnd, wintypes.LPWSTR, ctypes.c_int)
    if get_name(root, buf, len(buf)) and re.fullmatch(r"Qt\d+QWindow(?:Icon|OwnDCIcon)|BlueStacks|HD-Player", buf.value):
        basic["window_class"] = buf.value
    if get_title(root, buf, len(buf)) and re.fullmatch(r"BlueStacks(?: App Player)?(?: \d{1,3})?|(?:Pie|Nougat|R|Tiramisu)(?:32|64)(?:_\d{1,3})?", buf.value):
        basic["label"] = buf.value
    if root_at(x + 35, y + 28) != root:
        return WindowOwner("mixed", **basic)

    bounds = wintypes.RECT()
    get_rect = _function(user, "GetWindowRect", wintypes.BOOL, hwnd, ctypes.POINTER(wintypes.RECT))
    if not get_rect(root, ctypes.byref(bounds)):
        return WindowOwner(**basic)
    if bounds.left > x or bounds.top > y or bounds.right < x + width or bounds.bottom < y + height:
        return WindowOwner("mixed", **basic)
    # A small overlay can miss both sampled points. Refuse the attachment if any
    # visible top-level window above the game intersects its crop.
    visible = _function(user, "IsWindowVisible", wintypes.BOOL, hwnd)
    next_window = _function(user, "GetWindow", hwnd, hwnd, uint)
    try:
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        window_attribute = _function(dwm, "DwmGetWindowAttribute", ctypes.c_long, hwnd, dword,
                                     ctypes.c_void_p, dword)
    except (OSError, AttributeError):
        window_attribute = None
    above = _function(user, "GetTopWindow", hwnd, hwnd)(None)
    seen = set()
    while above and above != root and above not in seen:
        seen.add(above)
        cloaked = dword()
        # Windows may report shell windows from other virtual desktops as visible.
        hidden = (window_attribute is not None and window_attribute(
            above, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value)
        if visible(above) and not hidden:
            if not get_rect(above, ctypes.byref(bounds)):
                return WindowOwner(**basic)
            if max(x, bounds.left) < min(x + width, bounds.right) and max(y, bounds.top) < min(y + height, bounds.bottom):
                return WindowOwner("mixed", **basic)
        above = next_window(above, 2)  # GW_HWNDNEXT
    return WindowOwner("game" if above == root else "unavailable", **basic)


def capture_ownership(before: WindowOwner, after: WindowOwner) -> dict[str, str]:
    status = before.status if before == after else "changed"
    return {"window_owner": status, "window_hwnd": str(before.hwnd),
            "window_pid": str(before.pid), "window_class": before.window_class,
            "window_label": before.label}
