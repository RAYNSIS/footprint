"""Command line for raynsis-footprint."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__, core


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # Windows consoles default to a legacy code page
        except Exception:
            pass


def _print(obj, as_json: bool, lines: List[str]) -> None:
    print(json.dumps(obj, indent=1, ensure_ascii=False) if as_json else "\n".join(lines))


def cmd_measure(args) -> int:
    home = core.home_dir(args.home)
    snap = core.measure(home, last=args.last)
    lines = [f"sessions measured      {len(snap['sessions'])}"]
    for s in snap["sessions"]:
        lines.append(f"  {s['session']}  {s['startup_tokens']:>8} tokens  compactions {s['compactions']}  {s['model'] or '-'}")
    lines.append(f"startup tokens         min {snap['startup_min']}  median {snap['startup_median']}  max {snap['startup_max']}")
    if snap["sessions"]:
        lines.append("injected before the first reply (characters, newest session):")
        for name, chars in list(snap["sessions"][0]["injected_chars"].items())[:10]:
            lines.append(f"  {chars:>9}  {name}")
    lines.append(f"CLAUDE.md bytes        {snap['claude_md_bytes']}")
    for project, size in snap["memory_indexes"].items():
        lines.append(f"memory index bytes     {size}  ({project[-40:]})")
    lines.append(f"user skills            {snap['user_skills']}  (description characters {snap['skill_description_chars']})")
    lines.append(f"agents                 {snap['agents']}")
    cfg = snap["settings"]
    lines.append(f"auto-compact window    {cfg['auto_compact_window']}  pct {cfg['auto_compact_pct']}  model {cfg['model']}")
    for key, label in (("gauge_base", "gauge base"), ("startup_share_pct", "startup share %"),
                       ("compact_threshold", "compact threshold"), ("working_room", "working room")):
        if key in snap:
            lines.append(f"{label:<22} {snap[key]}")
    if "gauge_base" in snap:
        # settings.json cannot tell us the model's real window; the cap only applies up to it
        lines.append("note: base and threshold assume the model window is at least the auto-compact window;"
                     " confirm with the 'Auto-compact window' line of /context")
    if args.save:
        lines.append(f"saved to {core.save_snapshot(home, snap)}")
    _print(snap, args.json, lines)
    return 0


def cmd_skills(args) -> int:
    home = core.home_dir(args.home)
    if args.restore or args.restore_all:
        print("\n".join(core.restore_skills(home, None if args.restore_all else args.restore)))
        return 0
    view = core.skills_view(home, days=args.days)
    lines = [f"user skills {view['user_skills']} · used in the last {view['days']} days {len(view['used'])} · never used {len(view['unused'])}"]
    lines += [f"  used   {n:>4}  {k}" for k, n in view["used"].items()]
    lines += [f"  unused       {k}" for k in view["unused"]]
    lines += [f"  plugin {n:>4}  {k}" for k, n in view["plugin_skill_calls"].items()]
    if args.park:
        lines += core.park_skills(home, view["unused"], apply=args.apply)
    _print(view, args.json, lines)
    return 0


def cmd_memory(args) -> int:
    home = core.home_dir(args.home)
    indexes = [p for p in core.memory_indexes(home) if not args.project or args.project in p.parent.parent.name]
    if not indexes:
        print("no MEMORY.md index found")
        return 0
    out = []
    for index in indexes:
        view = core.memory_view(index, days=args.days, max_line=args.max_line)
        lines = [f"{view['index']}", f"  bytes {view['bytes']} · lines {view['lines']} · longer than {args.max_line} chars {len(view['long_lines'])}"
                 f" · stale {len(view['stale_lines'])} · dangling pointers {len(view['dangling'])}"]
        if args.apply and view["stale_lines"]:
            result = core.archive_memory(index, view["stale_lines"])
            view["archived"] = result
            lines.append(f"  moved {result['moved']} lines to MEMORY_ARCHIVE.md · backup {Path(result['backup']).name} · bytes now {result['bytes_after']}")
        elif view["stale_lines"]:
            lines.append("  dry run: add --apply to move the stale lines to MEMORY_ARCHIVE.md")
        out.append(view)
        if not args.json:
            print("\n".join(lines))
    if args.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


def cmd_gate(args) -> int:
    return core.gate(core.home_dir(args.home))


def cmd_install(args) -> int:
    result = core.install(core.home_dir(args.home), apply=args.apply, remove=args.command == "uninstall")
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result.get("error") else 0


def cmd_report(args) -> int:
    print("\n".join(core.report(core.home_dir(args.home))))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="raynsis-footprint", description="Measure, trim and cap the startup context of Claude Code.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, func, help_text: str):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--home", help="Claude config dir (default: CLAUDE_CONFIG_DIR or ~/.claude)")
        sp.set_defaults(func=func)
        return sp

    m = add("measure", cmd_measure, "startup load of recent sessions and what fills it (read-only)")
    m.add_argument("--last", type=int, default=8)
    m.add_argument("--save", action="store_true", help="append the numbers to snapshots.jsonl")
    m.add_argument("--json", action="store_true")
    s = add("skills", cmd_skills, "which user skills were never used; park them reversibly")
    s.add_argument("--days", type=int, default=30)
    s.add_argument("--park", action="store_true", help="move unused user skills to skills-parked/ (needs --apply)")
    s.add_argument("--restore", nargs="+", metavar="NAME")
    s.add_argument("--restore-all", action="store_true")
    s.add_argument("--apply", action="store_true")
    s.add_argument("--json", action="store_true")
    mem = add("memory", cmd_memory, "keep MEMORY.md an index: archive stale pointer lines")
    mem.add_argument("--project", help="substring of the project folder name")
    mem.add_argument("--days", type=int, default=30)
    mem.add_argument("--max-line", type=int, default=150)
    mem.add_argument("--apply", action="store_true")
    mem.add_argument("--json", action="store_true")
    add("gate", cmd_gate, "SessionStart hook: one line per exceeded limit, silent otherwise")
    for name in ("install", "uninstall"):
        i = add(name, cmd_install, f"{name} the gate as a SessionStart hook in settings.json")
        i.add_argument("--apply", action="store_true")
    add("report", cmd_report, "before/after table from the first and last saved snapshots")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    _utf8()
    args = build_parser().parse_args(argv)
    return args.func(args)
