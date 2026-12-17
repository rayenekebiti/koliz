"""Windows compatibility of the hooks, checked on any OS by simulating the Windows branches."""
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(ROOT, "hooks")
sys.path.insert(0, HOOKS)

import format_on_edit  # noqa: E402


class FormatOnEditWindows(unittest.TestCase):
    def test_ownership_check_does_not_call_getuid_on_windows(self):
        st = types.SimpleNamespace(st_mode=0o100666)
        with mock.patch.object(format_on_edit, "IS_WINDOWS", True), \
                mock.patch.object(format_on_edit.os, "getuid", side_effect=AttributeError, create=True):
            # No getuid() call, and no project-local binary is trusted (the owner cannot be checked).
            self.assertFalse(format_on_edit.owned_and_private(st))

    def test_ownership_check_still_rejects_group_writable_on_posix(self):
        st = types.SimpleNamespace(st_uid=os.getuid() if hasattr(os, "getuid") else 0, st_mode=0o100775)
        with mock.patch.object(format_on_edit, "IS_WINDOWS", False), \
                mock.patch.object(format_on_edit.os, "getuid", return_value=st.st_uid, create=True):
            self.assertFalse(format_on_edit.owned_and_private(st))

    def test_local_binary_prefers_windows_launcher(self):
        with tempfile.TemporaryDirectory() as d:
            bin_dir = os.path.join(d, "node_modules", ".bin")
            os.makedirs(bin_dir)
            with open(os.path.join(bin_dir, "prettier.cmd"), "w", encoding="utf-8") as handle:
                handle.write("@echo off\n")
            with mock.patch.object(format_on_edit, "IS_WINDOWS", True):
                found = format_on_edit.local_binary(d, "node_modules", ".bin", "prettier")
            self.assertEqual(found, os.path.join(bin_dir, "prettier.cmd"))

    def test_local_binary_is_plain_path_on_posix(self):
        with mock.patch.object(format_on_edit, "IS_WINDOWS", False):
            found = format_on_edit.local_binary("/p", ".venv", "bin", "ruff")
        self.assertEqual(found, os.path.join("/p", ".venv", "bin", "ruff"))


class BatchLauncherInjection(unittest.TestCase):
    def _command(self, path, windows):
        launcher = ["C:\\proj\\node_modules\\.bin\\prettier.cmd", "--write", path]
        with mock.patch.object(format_on_edit, "IS_WINDOWS", windows), \
                mock.patch.object(format_on_edit, "_command_for", return_value=launcher):
            return format_on_edit.command_for(path, "C:\\proj")

    def test_cmd_launcher_skipped_for_metacharacter_file_names(self):
        for name in ("a&calc.js", "a|b.js", "a%PATH%.js", 'a"b.js', "a^b.js", "a(b).js", "a!b.js"):
            self.assertIsNone(self._command("C:\\proj\\" + name, True), name)

    def test_cmd_launcher_allowed_for_plain_file_names(self):
        self.assertIsNotNone(self._command("C:\\proj\\src\\app.js", True))

    def test_posix_is_unaffected(self):
        self.assertIsNotNone(self._command("/p/a&b.js", False))


class HooksReadUtf8Stdin(unittest.TestCase):
    def test_non_ascii_path_survives_a_cp1252_default_encoding(self):
        """The guards must decode stdin as UTF-8 even where the console default is not."""
        event = {"tool_name": "Read", "tool_input": {"file_path": "C:\\Users\\Zoë\\notes.txt"},
                 "cwd": "C:\\Users\\Zoë"}
        payload = json.dumps(event, ensure_ascii=False).encode("utf-8")
        proc = subprocess.run([sys.executable, "-I", os.path.join(HOOKS, "secret_guard.py")],
                              input=payload, capture_output=True, timeout=30,
                              env={**os.environ, "PYTHONIOENCODING": "cp1252"})
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))


class HookSources(unittest.TestCase):
    def test_no_posix_only_calls_outside_a_windows_guard(self):
        for name in ("secret_guard.py", "readonly_guard.py", "test_integrity_guard.py"):
            with open(os.path.join(HOOKS, name), encoding="utf-8") as f:
                self.assertNotIn("os.getuid", f.read(), name)

    def test_stdin_is_read_as_bytes(self):
        for name in ("format_on_edit.py", "readonly_guard.py", "secret_guard.py", "test_integrity_guard.py"):
            with open(os.path.join(HOOKS, name), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("sys.stdin.buffer", text, name)
            self.assertNotIn("json.load(sys.stdin)", text, name)


if __name__ == "__main__":
    unittest.main()
