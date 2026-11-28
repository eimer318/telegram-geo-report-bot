"""Masked terminal input with explicit Windows clipboard-paste support."""

from __future__ import annotations

import getpass
import os
import sys


def _windows_clipboard_text() -> str:
    """Read Unicode text only when the user explicitly presses Ctrl+V."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
    kernel32.GlobalSize.restype = ctypes.c_size_t

    if not user32.OpenClipboard(None):
        raise OSError("Clipboard unavailable")
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            raise ValueError("Clipboard contains no text")
        size = kernel32.GlobalSize(handle)
        if not size or size > 65536:
            raise ValueError("Clipboard text is too large")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise OSError("Clipboard unavailable")
        try:
            return ctypes.wstring_at(pointer, size // ctypes.sizeof(ctypes.c_wchar)).split("\0", 1)[0]
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _read_windows_secret(prompt, read_char, write, read_clipboard) -> str:
    """Keep console I/O injectable so paste and masking can be tested offline."""
    value = []
    write(prompt)
    while True:
        char = read_char()
        if char in ("\r", "\n"):
            write("\n")
            return "".join(value)
        if char == "\x03":
            write("\n")
            raise KeyboardInterrupt
        if char in ("\x04", "\x1a", ""):
            write("\n")
            raise EOFError
        if char in ("\x00", "\xe0"):
            read_char()  # Ignore the second code unit of a Windows special key.
            continue
        if char == "\b":
            if value:
                value.pop()
                write("\b \b")
            continue
        if char == "\x16":  # Ctrl+V is a control character in msvcrt.getwch().
            try:
                pasted = read_clipboard().strip()
                if not pasted or not all(c.isprintable() and not c.isspace() for c in pasted):
                    raise ValueError("Clipboard is not a single cookie value")
            except (OSError, ValueError):
                write("\nEinfügen nicht möglich. Kopiere nur den Cookie-Wert und drücke erneut Strg+V.\n")
                write(prompt + "*" * len(value))
                continue
            value.extend(pasted)
            write("*" * len(pasted))
        elif char.isprintable() and not char.isspace():
            value.append(char)
            write("*")


def read_secret(prompt: str) -> str:
    if os.name != "nt" or not sys.stdin.isatty():
        return getpass.getpass(prompt)
    import msvcrt

    def write(text):
        sys.stderr.write(text)
        sys.stderr.flush()

    return _read_windows_secret(prompt, msvcrt.getwch, write, _windows_clipboard_text)
