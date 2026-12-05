from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout

from raynsis_footprint import cli, core
from tests.util import Home, assistant, attachment


class MeasureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Home()
        self.addCleanup(self.h.close)

    def test_startup_is_first_main_reply_usage(self) -> None:
        f = self.h.session("aaaaaaaa1", [attachment("skill_listing", 500), assistant(61000), assistant(90000)])
        info = core.session_startup(f)
        self.assertEqual(info["startup_tokens"], 61000)
        self.assertEqual(info["model"], "claude-test-1")

    def test_sidechain_reply_is_ignored(self) -> None:
        f = self.h.session("s", [assistant(5000, sidechain=True), assistant(47000)])
        self.assertEqual(core.session_startup(f)["startup_tokens"], 47000)

    def test_reply_without_usage_is_skipped(self) -> None:
        f = self.h.session("s", [assistant(0), assistant(33000)])
        self.assertEqual(core.session_startup(f)["startup_tokens"], 33000)

    def test_malformed_lines_do_not_crash(self) -> None:
        f = self.h.session("s", [attachment("instructions", 50), assistant(12000)], raw_extra="{not json\n[1,2]\n")
        self.assertEqual(core.session_startup(f)["startup_tokens"], 12000)

    def test_injected_groups_by_attachment_and_hook(self) -> None:
        f = self.h.session("s", [attachment("skill_listing", 900), attachment("hook_additional_context", 300, hook="SessionStart"),
                                 {"type": "weird-new-type", "x": 1}, assistant(20000), attachment("instructions", 9999)])
        groups = core.session_startup(f)["injected_chars"]
        self.assertEqual(list(groups)[0], "attachment:skill_listing")
        self.assertIn("attachment:hook_additional_context:SessionStart", groups)
        self.assertIn("weird-new-type", groups)
        self.assertNotIn("attachment:instructions", groups)  # arrived after the first reply

    def test_debug_request_dumps_are_not_counted(self) -> None:
        f = self.h.session("s", [{"type": "api-request-blob", "blob": "y" * 5000}, assistant(20000)])
        self.assertEqual(core.session_startup(f)["injected_chars"], {})

    def test_compactions_counted(self) -> None:
        boundary = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "auto"}}
        f = self.h.session("s", [assistant(20000), boundary, assistant(30000), boundary])
        self.assertEqual(core.session_startup(f)["compactions"], 2)

    def test_agent_subfolders_are_not_sessions(self) -> None:
        self.h.session("main", [assistant(40000)])
        sub = self.h.path / "projects" / "proj" / "main" / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent.jsonl").write_text(json.dumps(assistant(999999)) + "\n", encoding="utf-8")
        self.assertEqual([p.stem for p in core.main_sessions(self.h.path)], ["main"])

    def test_measure_derives_base_threshold_and_room(self) -> None:
        self.h.session("a", [assistant(60000)])
        self.h.session("b", [assistant(64000)], age_days=1)
        self.h.settings({"autoCompactWindow": 200000, "env": {"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "70"}, "model": "m"})
        snap = core.measure(self.h.path)
        self.assertEqual((snap["startup_min"], snap["startup_max"], snap["startup_median"]), (60000, 64000, 62000))
        self.assertEqual(snap["gauge_base"], 180000)
        self.assertEqual(snap["compact_threshold"], 126000)
        self.assertEqual(snap["working_room"], 64000)
        self.assertEqual(snap["startup_share_pct"], 34.4)

    def test_measure_on_empty_home(self) -> None:
        snap = core.measure(self.h.path)
        self.assertEqual(snap["sessions"], [])
        self.assertIsNone(snap["startup_median"])
        self.assertEqual(snap["user_skills"], 0)

    def test_inventory_counts_skills_and_descriptions(self) -> None:
        self.h.skill("one", "abc")
        self.h.skill("two", '"quoted text"')
        (self.h.path / "skills" / "not-a-skill").mkdir()
        snap = core.measure(self.h.path)
        self.assertEqual(snap["user_skills"], 2)
        self.assertEqual(snap["skill_description_chars"], 3 + len("quoted text"))

    def test_invalid_settings_are_tolerated(self) -> None:
        (self.h.path / "settings.json").write_text("{broken", encoding="utf-8")
        self.assertIsNone(core.settings_view(self.h.path)["auto_compact_window"])

    def test_snapshot_and_report(self) -> None:
        self.h.session("a", [assistant(63000)])
        self.h.settings({"autoCompactWindow": 200000, "env": {"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "70"}})
        core.save_snapshot(self.h.path, core.measure(self.h.path))
        self.assertIn("need two saved snapshots", core.report(self.h.path)[0])
        self.h.settings({"autoCompactWindow": 400000, "env": {"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "55"}})
        core.save_snapshot(self.h.path, core.measure(self.h.path))
        rows = core.report(self.h.path)
        self.assertLessEqual(len(rows), 12)
        self.assertTrue(any("180000" in r and "380000" in r for r in rows))

    def test_snapshot_holds_numbers_only(self) -> None:
        self.h.session("a", [attachment("instructions", 200), assistant(63000)])
        path = core.save_snapshot(self.h.path, core.measure(self.h.path))
        self.assertNotIn("xxxx", path.read_text(encoding="utf-8"))

    def test_cli_measure_json(self) -> None:
        self.h.session("a", [assistant(50000)])
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(["measure", "--home", str(self.h.path), "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["startup_median"], 50000)


if __name__ == "__main__":
    unittest.main()
