from __future__ import annotations

import unittest

from raynsis_footprint import core
from tests.util import Home, assistant


class SkillsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Home()
        self.addCleanup(self.h.close)
        for name in ("used-tool", "used-slash", "plugin-twin", "idle-a", "idle-b"):
            self.h.skill(name)
        self.h.session("s", [assistant(40000, skill="used-tool"), assistant(41000, skill="acme:plugin-twin"),
                             {"type": "user", "message": {"content": "<command-name>/used-slash</command-name>"}}])

    def test_usage_counts_tool_and_slash_invocations(self) -> None:
        view = core.skills_view(self.h.path)
        self.assertEqual(set(view["used"]), {"used-tool", "used-slash", "plugin-twin"})
        self.assertEqual(view["unused"], ["idle-a", "idle-b"])
        self.assertEqual(view["plugin_skill_calls"], {"acme:plugin-twin": 1})

    def test_old_sessions_fall_out_of_the_window(self) -> None:
        self.h.session("old", [assistant(40000, skill="idle-a")], age_days=45)
        self.assertIn("idle-a", core.skills_view(self.h.path, days=30)["unused"])
        self.assertNotIn("idle-a", core.skills_view(self.h.path, days=60)["unused"])

    def test_park_is_dry_run_by_default(self) -> None:
        log = core.park_skills(self.h.path, ["idle-a"])
        self.assertEqual(log, ["would park idle-a"])
        self.assertTrue((self.h.path / "skills" / "idle-a" / "SKILL.md").is_file())

    def test_park_and_restore_round_trip(self) -> None:
        core.park_skills(self.h.path, ["idle-a", "idle-b"], apply=True)
        self.assertFalse((self.h.path / "skills" / "idle-a").exists())
        self.assertTrue((self.h.path / "skills-parked" / "idle-a" / "SKILL.md").is_file())
        self.assertEqual(len(core.user_skills(self.h.path)), 3)
        self.assertEqual(core.restore_skills(self.h.path, ["idle-a"]), ["restored idle-a"])
        self.assertTrue((self.h.path / "skills" / "idle-a" / "SKILL.md").is_file())
        self.assertTrue((self.h.path / "skills-parked" / "idle-b").exists())

    def test_park_refuses_unknown_and_already_parked(self) -> None:
        core.park_skills(self.h.path, ["idle-a"], apply=True)
        self.h.skill("idle-a")
        log = core.park_skills(self.h.path, ["idle-a", "ghost"], apply=True)
        self.assertEqual(log, ["skip idle-a: already parked", "skip ghost: not a user skill"])

    def test_restore_never_overwrites(self) -> None:
        core.park_skills(self.h.path, ["idle-a"], apply=True)
        self.h.skill("idle-a", "new one")
        self.assertEqual(core.restore_skills(self.h.path), ["skip idle-a: a skill with that name exists"])


class MemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Home()
        self.addCleanup(self.h.close)
        self.lines = [
            "# Memory Index",
            "- [fresh](fresh.md) — touched this week",
            "- [stale](stale.md) — nobody touched it",
            "- [mentioned](mentioned.md) — old file, but a recent session names it",
            "- [mixed](stale.md) · [fresh again](fresh.md)",
            "- [gone](gone.md) — file is missing",
            "- " + "long " * 40,
        ]
        self.index = self.h.memory(self.lines, {"fresh.md": 0, "stale.md": 90, "mentioned.md": 90})
        self.h.session("s", [{"type": "user", "message": {"content": "see mentioned.md"}}, assistant(30000)])

    def test_view_finds_stale_long_and_dangling(self) -> None:
        view = core.memory_view(self.index)
        self.assertEqual(view["stale_lines"], [3])
        self.assertEqual(view["long_lines"], [7])
        self.assertEqual(view["dangling"], ["gone.md"])

    def test_archive_moves_only_picked_lines_and_keeps_rest_identical(self) -> None:
        result = core.archive_memory(self.index, [3])
        self.assertEqual(result["moved"], 1)
        kept = self.index.read_text(encoding="utf-8").split("\n")
        self.assertEqual(kept, self.lines[:2] + self.lines[3:])
        archive = (self.index.parent / "MEMORY_ARCHIVE.md").read_text(encoding="utf-8")
        self.assertIn(self.lines[2], archive)
        self.assertTrue((self.index.parent / "stale.md").is_file())  # the memory itself is never touched

    def test_archive_writes_backup_with_original_bytes(self) -> None:
        before = self.index.read_bytes()
        result = core.archive_memory(self.index, [3])
        backups = list(self.index.parent.glob("MEMORY.md.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), before)
        self.assertEqual(str(backups[0]), result["backup"])

    def test_archive_appends_on_second_run(self) -> None:
        core.archive_memory(self.index, [3])
        core.archive_memory(self.index, [1])
        archive = (self.index.parent / "MEMORY_ARCHIVE.md").read_text(encoding="utf-8")
        self.assertIn("# Memory Index", archive)
        self.assertIn(self.lines[2], archive)

    def test_archive_with_nothing_to_move_changes_nothing(self) -> None:
        before = self.index.read_bytes()
        self.assertEqual(core.archive_memory(self.index, [])["moved"], 0)
        self.assertEqual(core.archive_memory(self.index, [99])["moved"], 0)
        self.assertEqual(self.index.read_bytes(), before)
        self.assertEqual(list(self.index.parent.glob("MEMORY.md.bak-*")), [])

    def test_view_of_missing_index(self) -> None:
        self.assertEqual(core.memory_view(self.h.path / "nope" / "memory" / "MEMORY.md")["lines"], 0)


if __name__ == "__main__":
    unittest.main()
