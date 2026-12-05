from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from raynsis_footprint import cli, core
from tests.util import Home, assistant

REPO = Path(__file__).resolve().parent.parent


class GateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Home()
        self.addCleanup(self.h.close)

    def test_silent_within_limits(self) -> None:
        self.h.session("s", [assistant(40000)])
        self.h.skill("a")
        self.assertEqual(core.gate_lines(self.h.path), [])

    def test_one_line_per_exceeded_limit(self) -> None:
        self.h.session("s", [assistant(63000)])
        (self.h.path / "CLAUDE.md").write_text("x" * 3001, encoding="utf-8")
        self.h.memory(["x" * 9500])
        for i in range(41):
            self.h.skill(f"s{i}")
        lines = core.gate_lines(self.h.path)
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(line.startswith("raynsis-footprint: ") for line in lines))
        self.assertIn("raynsis-footprint: last startup tokens 63000 over limit 55000", lines)

    def test_custom_limits_file(self) -> None:
        self.h.session("s", [assistant(63000)])
        d = core.state_dir(self.h.path)
        d.mkdir(parents=True)
        (d / "limits.json").write_text(json.dumps({"startup_tokens": 70000, "bogus": 1, "user_skills": -5}), encoding="utf-8")
        self.assertEqual(core.gate_lines(self.h.path), [])
        self.assertEqual(core.load_limits(self.h.path)["user_skills"], 40)

    def test_gate_uses_newest_session_with_a_reply(self) -> None:
        self.h.session("new-empty", [{"type": "user"}])
        self.h.session("older", [assistant(80000)], age_days=1)
        self.assertEqual(len(core.gate_lines(self.h.path)), 1)

    def test_gate_never_raises_and_returns_zero(self) -> None:
        with mock.patch.object(core, "gate_lines", side_effect=RuntimeError("boom")):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(core.gate(self.h.path), 0)
            self.assertEqual(out.getvalue(), "")

    def test_hook_script_runs_from_a_plain_clone(self) -> None:
        self.h.session("s", [assistant(90000)])
        env = {"CLAUDE_CONFIG_DIR": str(self.h.path), "PATH": "/usr/bin:/bin", **({"SYSTEMROOT": os.environ["SYSTEMROOT"]} if "SYSTEMROOT" in os.environ else {})}
        run = subprocess.run([sys.executable, str(REPO / "raynsis_footprint" / "hook.py")], capture_output=True, text=True, env=env, cwd="/")
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout.strip(), "raynsis-footprint: last startup tokens 90000 over limit 55000")

    def test_hook_script_survives_a_missing_home(self) -> None:
        env = {"CLAUDE_CONFIG_DIR": str(self.h.path / "does-not-exist"), "PATH": "/usr/bin:/bin", **({"SYSTEMROOT": os.environ["SYSTEMROOT"]} if "SYSTEMROOT" in os.environ else {})}
        run = subprocess.run([sys.executable, str(REPO / "raynsis_footprint" / "hook.py")], capture_output=True, text=True, env=env, cwd="/")
        self.assertEqual((run.returncode, run.stdout), (0, ""))


class InstallTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Home()
        self.addCleanup(self.h.close)
        self.other = {"matcher": "startup", "hooks": [{"type": "command", "command": "echo keep-me"}]}
        self.path = self.h.settings({"model": "m", "env": {"A": "1"}, "hooks": {"SessionStart": [self.other], "Stop": [self.other]}})

    def load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_dry_run_writes_nothing(self) -> None:
        before = self.path.read_bytes()
        self.assertFalse(core.install(self.h.path)["changed"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_install_keeps_everything_else_and_backs_up(self) -> None:
        before = self.path.read_bytes()
        result = core.install(self.h.path, apply=True)
        self.assertTrue(result["changed"])
        self.assertEqual(Path(result["backup"]).read_bytes(), before)
        s = self.load()
        self.assertEqual((s["model"], s["env"], s["hooks"]["Stop"]), ("m", {"A": "1"}, [self.other]))
        self.assertEqual(s["hooks"]["SessionStart"][0], self.other)
        self.assertEqual(len(s["hooks"]["SessionStart"]), 2)

    def test_install_is_idempotent(self) -> None:
        core.install(self.h.path, apply=True)
        self.assertEqual(core.install(self.h.path, apply=True)["note"], "already installed")
        self.assertEqual(len(self.load()["hooks"]["SessionStart"]), 2)

    def test_uninstall_removes_only_ours(self) -> None:
        core.install(self.h.path, apply=True)
        self.assertTrue(core.install(self.h.path, apply=True, remove=True)["changed"])
        self.assertEqual(self.load()["hooks"]["SessionStart"], [self.other])
        self.assertEqual(core.install(self.h.path, apply=True, remove=True)["note"], "not installed")

    def test_install_into_missing_settings(self) -> None:
        self.path.unlink()
        self.assertTrue(core.install(self.h.path, apply=True)["changed"])
        self.assertEqual(len(self.load()["hooks"]["SessionStart"]), 1)

    def test_invalid_settings_are_not_overwritten(self) -> None:
        self.path.write_text("{broken", encoding="utf-8")
        self.assertIn("error", core.install(self.h.path, apply=True))
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")

    def test_hook_command_is_windows_safe(self) -> None:
        with mock.patch.object(sys, "executable", r"C:\Users\Some One\AppData\Local\Programs\Python\Python312\python.exe"):
            cmd = core.hook_command()
        self.assertNotIn("\\", cmd)
        self.assertNotIn("python3 ", cmd)
        self.assertTrue(cmd.startswith('"C:/Users/Some One/AppData/Local/Programs/Python/Python312/python.exe" "'))
        self.assertTrue(cmd.endswith('raynsis_footprint/hook.py"'))

    def test_backslash_command_is_still_recognised_as_ours(self) -> None:
        cmd = r'"C:\Python\python.exe" "C:\tools\raynsis-footprint\raynsis_footprint\hook.py"'
        core.install(self.h.path, apply=True, command=cmd)
        self.assertEqual(core.install(self.h.path, apply=True)["note"], "already installed")

    def test_cli_install_dry_run_and_uninstall(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["install", "--home", str(self.h.path)]), 0)
            self.assertEqual(cli.main(["uninstall", "--home", str(self.h.path), "--apply"]), 0)
        self.assertIn("dry run", out.getvalue())
        self.assertIn("not installed", out.getvalue())


if __name__ == "__main__":
    unittest.main()
