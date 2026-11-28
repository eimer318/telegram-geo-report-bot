import unittest
import ctypes
from io import StringIO
from unittest.mock import Mock, patch

from telegram_geo_report_bot.terminal_input import (
    _read_windows_secret, _windows_clipboard_text, read_secret,
)


class TerminalInputTests(unittest.TestCase):
    def read(self, keys, clipboard):
        output = StringIO()
        chars = iter(keys)
        result = _read_windows_secret("Cookie: ", lambda: next(chars), output.write, clipboard)
        return result, output.getvalue()

    def test_ctrl_v_reads_clipboard_only_on_explicit_paste_and_masks_value(self):
        clipboard = Mock(return_value="SESSION_SECRET")
        result, output = self.read("\x16\r", clipboard)
        self.assertEqual("SESSION_SECRET", result)
        clipboard.assert_called_once_with()
        self.assertIn("*" * len(result), output)
        self.assertNotIn(result, output)
        self.assertNotIn("\x16", result)

    def test_terminal_managed_paste_and_backspace_never_read_clipboard(self):
        clipboard = Mock()
        result, output = self.read("COOKIE_SECREX\bT\r", clipboard)
        self.assertEqual("COOKIE_SECRET", result)
        clipboard.assert_not_called()
        self.assertNotIn(result, output)

    def test_unavailable_clipboard_can_be_retried_without_losing_typed_characters(self):
        clipboard = Mock(side_effect=[OSError("private error"), "SECRET"])
        result, output = self.read("A\x16\x16\r", clipboard)
        self.assertEqual("ASECRET", result)
        self.assertEqual(2, clipboard.call_count)
        self.assertNotIn("private error", output)
        self.assertNotIn("SECRET", output)

    def test_multiline_clipboard_is_rejected_without_submitting_or_exposing_it(self):
        clipboard = Mock(side_effect=["SESSION_SECRET\nNEXT_COMMAND", "SESSION_SECRET"])
        result, output = self.read("\x16\x16\r", clipboard)
        self.assertEqual("SESSION_SECRET", result)
        self.assertIn("Einfügen nicht möglich", output)
        self.assertNotIn("SESSION_SECRET", output)
        self.assertNotIn("NEXT_COMMAND", output)

    def test_navigation_and_control_keys_do_not_become_cookie_characters(self):
        result, _ = self.read("\x00K\xe0M\x01ok\r", Mock())
        self.assertEqual("ok", result)

    def test_cancel_and_eof_abort_without_reading_clipboard(self):
        for key, error in [("\x03", KeyboardInterrupt), ("\x1a", EOFError)]:
            with self.subTest(key=key):
                clipboard = Mock()
                with self.assertRaises(error):
                    self.read(key, clipboard)
                clipboard.assert_not_called()

    def test_clipboard_api_uses_unicode_text_and_releases_handles(self):
        buffer = ctypes.create_unicode_buffer("SYNTHETIC_SECRET")
        user32 = Mock()
        user32.OpenClipboard.return_value = True
        user32.GetClipboardData.return_value = 123
        kernel32 = Mock()
        kernel32.GlobalSize.return_value = ctypes.sizeof(buffer)
        kernel32.GlobalLock.return_value = ctypes.addressof(buffer)
        with patch("ctypes.WinDLL", side_effect=[user32, kernel32], create=True):
            self.assertEqual("SYNTHETIC_SECRET", _windows_clipboard_text())
        user32.GetClipboardData.assert_called_once_with(13)
        kernel32.GlobalUnlock.assert_called_once_with(123)
        user32.CloseClipboard.assert_called_once_with()

    def test_clipboard_memory_error_still_releases_handles(self):
        user32 = Mock()
        user32.OpenClipboard.return_value = True
        user32.GetClipboardData.return_value = 123
        kernel32 = Mock()
        kernel32.GlobalSize.return_value = 64
        kernel32.GlobalLock.return_value = 456
        with (
            patch("ctypes.WinDLL", side_effect=[user32, kernel32], create=True),
            patch("ctypes.wstring_at", side_effect=OSError("read failed")),
        ):
            with self.assertRaises(OSError):
                _windows_clipboard_text()
        kernel32.GlobalUnlock.assert_called_once_with(123)
        user32.CloseClipboard.assert_called_once_with()

    def test_unavailable_clipboard_does_not_read_or_close_unowned_handle(self):
        user32 = Mock()
        user32.OpenClipboard.return_value = False
        kernel32 = Mock()
        with patch("ctypes.WinDLL", side_effect=[user32, kernel32], create=True):
            with self.assertRaises(OSError):
                _windows_clipboard_text()
        user32.GetClipboardData.assert_not_called()
        user32.CloseClipboard.assert_not_called()

    def test_noninteractive_input_uses_standard_getpass(self):
        with patch("telegram_geo_report_bot.terminal_input.sys.stdin") as stdin:
            stdin.isatty.return_value = False
            with patch("telegram_geo_report_bot.terminal_input.getpass.getpass", return_value="SECRET") as prompt:
                self.assertEqual("SECRET", read_secret("Cookie: "))
            prompt.assert_called_once_with("Cookie: ")
