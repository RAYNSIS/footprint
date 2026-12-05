"""raynsis-footprint core: measure, trim and cap the startup context of a Claude Code install.

Everything here is read-only unless a function is called with apply=True.
Nothing is ever deleted: skills are parked, memory pointers are archived, settings are backed up.
Transcript content is never printed or copied; only counts, sizes, type names and file names leave this module.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

RESERVE_TOKENS = 20000  # Claude Code keeps this much of the auto-compact window for the summary
DEFAULT_LIMITS = {
    "memory_index_bytes": 9000,
    "claude_md_bytes": 3000,
    "user_skills": 40,
    "startup_tokens": 55000,
}
HOOK_MARKER = "raynsis_footprint/hook.py"
POINTER = re.compile(r"\[([^\]]+)\]\(([^)\s]+\.md)\)")
SLASH = re.compile(r"<command-name>/?([\w:.-]+)</command-name>")


# ── paths ──────────────────────────────────────────────────────────────────────

def home_dir(arg: Optional[str] = None) -> Path:
    if arg:
        return Path(arg).expanduser()
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def state_dir(home: Path) -> Path:
    return home / "raynsis-footprint"


def stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def file_bytes(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


# ── transcripts ────────────────────────────────────────────────────────────────

def iter_records(path: Path) -> Iterator[tuple]:
    """Yield (raw_line, record) for every parseable JSON line; malformed lines are skipped."""
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            for raw in handle:
                raw = raw.rstrip("\n")
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except Exception:
                    continue
                if isinstance(rec, dict):
                    yield raw, rec
    except OSError:
        return


def main_sessions(home: Path, days: Optional[int] = None) -> List[Path]:
    """Main-session transcripts (projects/<project>/<session>.jsonl), newest first. Subfolders hold agent runs and are skipped."""
    root = home / "projects"
    out = []
    if root.is_dir():
        cutoff = time.time() - days * 86400 if days else None
        for project in root.iterdir():
            if not project.is_dir():
                continue
            for f in project.glob("*.jsonl"):
                try:
                    mtime = f.stat().st_mtime
                except OSError:
                    continue
                if cutoff is None or mtime >= cutoff:
                    out.append((mtime, f))
    return [f for _, f in sorted(out, key=lambda x: x[0], reverse=True)]


def _usage_total(rec: dict) -> int:
    usage = (rec.get("message") or {}).get("usage") or {}
    total = 0
    for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            total += value
    return total


def _group_label(rec: dict) -> str:
    label = str(rec.get("type") or "unknown")
    att = rec.get("attachment")
    if isinstance(att, dict):
        label += ":" + str(att.get("type") or "unknown")
        hook = att.get("hookName") or att.get("hookEvent")
        if hook:
            label += ":" + str(hook)
    return label


def session_startup(path: Path, full: bool = True) -> Dict[str, Any]:
    """Startup load of one session: tokens sent with the first main-thread reply, and what was injected before it."""
    groups: Counter = Counter()
    tokens: Optional[int] = None
    model = None
    compactions = 0
    for raw, rec in iter_records(path):
        if tokens is None:
            if rec.get("type") == "assistant" and not rec.get("isSidechain"):
                total = _usage_total(rec)
                if total > 0:
                    tokens = total
                    model = (rec.get("message") or {}).get("model")
                    if not full:
                        break
                    continue
            # api-request-* lines are local debug dumps of the request, not something injected into the context
            if not rec.get("isSidechain") and not str(rec.get("type") or "").startswith("api-request"):
                groups[_group_label(rec)] += len(raw)
        elif rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
            compactions += 1
    return {
        "session": path.stem[:8],
        "project": path.parent.name,
        "model": model,
        "startup_tokens": tokens,
        "compactions": compactions,
        "injected_chars": dict(groups.most_common()),
    }


# ── inventory ──────────────────────────────────────────────────────────────────

def skill_description(skill_md: Path) -> str:
    try:
        text = skill_md.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    if not text.startswith("---"):
        return ""
    end = text.find("\n---", 3)
    front = text[3:end] if end > 0 else ""
    match = re.search(r"^description:\s*(.*)$", front, re.M)
    return match.group(1).strip().strip("\"'") if match else ""


def user_skills(home: Path) -> Dict[str, Path]:
    root = home / "skills"
    out = {}
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if (d / "SKILL.md").is_file():
                out[d.name] = d
    return out


def memory_indexes(home: Path) -> List[Path]:
    root = home / "projects"
    return sorted(root.glob("*/memory/MEMORY.md")) if root.is_dir() else []


def settings_view(home: Path) -> Dict[str, Any]:
    s = read_json(home / "settings.json", {})
    if not isinstance(s, dict):
        s = {}
    env = s.get("env") if isinstance(s.get("env"), dict) else {}
    hooks = s.get("hooks") if isinstance(s.get("hooks"), dict) else {}
    starts = []
    for entry in hooks.get("SessionStart") or []:
        for h in (entry.get("hooks") if isinstance(entry, dict) else None) or []:
            cmd = str(h.get("command") or "")
            starts.append(Path(cmd.split('"')[-2]).name if cmd.count('"') >= 2 else cmd.split(" ")[0][-40:])
    plugins = s.get("enabledPlugins")
    pct = env.get("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE")
    try:
        pct = int(pct) if pct is not None else None
    except (TypeError, ValueError):
        pct = None
    window = s.get("autoCompactWindow")
    return {
        "model": s.get("model"),
        "auto_compact_window": window if isinstance(window, int) else None,
        "auto_compact_pct": pct,
        "enabled_plugins": sorted(k for k, v in plugins.items() if v) if isinstance(plugins, dict) else [],
        "session_start_hooks": starts,
    }


def measure(home: Path, last: int = 8) -> Dict[str, Any]:
    sessions = []
    for f in main_sessions(home):
        info = session_startup(f)
        if info["startup_tokens"]:
            sessions.append(info)
        if len(sessions) >= last:
            break
    loads = [s["startup_tokens"] for s in sessions]
    skills = user_skills(home)
    cfg = settings_view(home)
    agents = home / "agents"
    snap: Dict[str, Any] = {
        "when": dt.datetime.now().isoformat(timespec="seconds"),
        "sessions": sessions,
        "startup_min": min(loads) if loads else None,
        "startup_median": int(statistics.median(loads)) if loads else None,
        "startup_max": max(loads) if loads else None,
        "claude_md_bytes": file_bytes(home / "CLAUDE.md"),
        "memory_indexes": {p.parent.parent.name: file_bytes(p) for p in memory_indexes(home)},
        "user_skills": len(skills),
        "skill_description_chars": sum(len(skill_description(d / "SKILL.md")) for d in skills.values()),
        "agents": len(list(agents.glob("*.md"))) if agents.is_dir() else 0,
        "settings": cfg,
    }
    window, pct, median = cfg["auto_compact_window"], cfg["auto_compact_pct"], snap["startup_median"]
    if window:
        base = window - RESERVE_TOKENS
        snap["gauge_base"] = base
        if median:
            snap["startup_share_pct"] = round(median * 100 / base, 1)
        if pct:
            snap["compact_threshold"] = int(base * pct / 100)
            if median:
                snap["working_room"] = snap["compact_threshold"] - median
    return snap


def save_snapshot(home: Path, snap: Dict[str, Any]) -> Path:
    path = state_dir(home) / "snapshots.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    slim = {k: v for k, v in snap.items() if k != "sessions"}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(slim, ensure_ascii=False) + "\n")
    return path


def report(home: Path) -> List[str]:
    path = state_dir(home) / "snapshots.jsonl"
    snaps = [rec for _, rec in iter_records(path)]
    if len(snaps) < 2:
        return ["need two saved snapshots: run `measure --save` before and after trimming"]
    a, b = snaps[0], snaps[-1]
    rows = [f"{'item':<26}{'before':>12}{'after':>12}", f"{'snapshot':<26}{a.get('when', '')[:16]:>17}{b.get('when', '')[:16]:>17}"]
    for key, label in (("startup_median", "startup tokens (median)"), ("gauge_base", "gauge base"),
                       ("compact_threshold", "compact threshold"), ("startup_share_pct", "startup share %"),
                       ("working_room", "working room"), ("user_skills", "user skills"),
                       ("claude_md_bytes", "CLAUDE.md bytes")):
        rows.append(f"{label:<26}{str(a.get(key, '-')):>12}{str(b.get(key, '-')):>12}")
    mem_a = sum((a.get("memory_indexes") or {}).values())
    mem_b = sum((b.get("memory_indexes") or {}).values())
    rows.append(f"{'memory index bytes':<26}{mem_a:>12}{mem_b:>12}")
    return rows


# ── skills ─────────────────────────────────────────────────────────────────────

def skill_usage(home: Path, days: int = 30) -> Counter:
    """How often each skill was invoked (tool call or slash command) in main sessions of the last N days."""
    used: Counter = Counter()
    for f in main_sessions(home, days=days):
        for raw, rec in iter_records(f):
            if '"Skill"' in raw and rec.get("type") == "assistant":
                for item in (rec.get("message") or {}).get("content") or []:
                    if isinstance(item, dict) and item.get("type") == "tool_use" and item.get("name") == "Skill":
                        name = (item.get("input") or {}).get("skill")
                        if isinstance(name, str) and name:
                            used[name] += 1
            elif "<command-name>" in raw and rec.get("type") == "user":
                for name in SLASH.findall(raw):
                    used[name] += 1
    return used


def skills_view(home: Path, days: int = 30) -> Dict[str, Any]:
    used = skill_usage(home, days)
    mine = user_skills(home)

    def calls(name: str) -> int:
        return used.get(name, 0) + sum(v for k, v in used.items() if k.split(":")[-1] == name and k != name)

    counts = {name: calls(name) for name in mine}
    plugin = {k: v for k, v in used.items() if ":" in k}
    return {
        "days": days,
        "user_skills": len(mine),
        "used": {k: v for k, v in sorted(counts.items(), key=lambda x: -x[1]) if v},
        "unused": sorted(k for k, v in counts.items() if not v),
        "plugin_skill_calls": dict(sorted(plugin.items(), key=lambda x: -x[1])),
    }


def park_skills(home: Path, names: List[str], apply: bool = False) -> List[str]:
    mine = user_skills(home)
    parked = home / "skills-parked"
    log = []
    manifest_path = state_dir(home) / "parked.json"
    manifest = read_json(manifest_path, [])
    for name in names:
        src = mine.get(name)
        dst = parked / name
        if src is None:
            log.append(f"skip {name}: not a user skill")
        elif dst.exists():
            log.append(f"skip {name}: already parked")
        elif not apply:
            log.append(f"would park {name}")
        else:
            parked.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            manifest.append({"name": name, "when": dt.datetime.now().isoformat(timespec="seconds")})
            log.append(f"parked {name}")
    if apply and manifest:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return log


def restore_skills(home: Path, names: Optional[List[str]] = None) -> List[str]:
    parked = home / "skills-parked"
    log = []
    if not parked.is_dir():
        return ["nothing parked"]
    for d in sorted(parked.iterdir()):
        if not d.is_dir() or (names and d.name not in names):
            continue
        dst = home / "skills" / d.name
        if dst.exists():
            log.append(f"skip {d.name}: a skill with that name exists")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(d), str(dst))
            log.append(f"restored {d.name}")
    return log or ["nothing to restore"]


# ── memory index ───────────────────────────────────────────────────────────────

def memory_view(index: Path, days: int = 30, max_line: int = 150) -> Dict[str, Any]:
    """Which lines of a MEMORY.md index are too long, and which only point at memories nobody touched or mentioned lately."""
    try:
        lines = index.read_text(encoding="utf-8").split("\n")
    except OSError:
        return {"index": str(index), "bytes": 0, "lines": 0, "long_lines": [], "stale_lines": [], "dangling": []}
    cutoff = time.time() - days * 86400
    project = index.parent.parent
    recent_text = []
    for f in project.glob("*.jsonl"):
        try:
            if f.stat().st_mtime >= cutoff:
                recent_text.append(f.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue

    def stale(target: str) -> Optional[bool]:
        path = index.parent / target
        if not path.is_file():
            return None
        if path.stat().st_mtime >= cutoff:
            return False
        return not any(Path(target).name in blob for blob in recent_text)

    long_lines, stale_lines, dangling = [], [], set()
    for i, line in enumerate(lines):
        if len(line) > max_line:
            long_lines.append(i + 1)
        targets = [m.group(2) for m in POINTER.finditer(line)]
        if not targets:
            continue
        states = [stale(t) for t in targets]
        dangling.update(t for t, s in zip(targets, states) if s is None)
        if all(s is True for s in states):
            stale_lines.append(i + 1)
    return {"index": str(index), "bytes": file_bytes(index), "lines": len(lines), "long_lines": long_lines,
            "stale_lines": stale_lines, "dangling": sorted(dangling)}


def archive_memory(index: Path, line_numbers: List[int]) -> Dict[str, Any]:
    """Move the given 1-based lines of MEMORY.md to MEMORY_ARCHIVE.md. Target memory files stay where they are."""
    text = index.read_text(encoding="utf-8")
    lines = text.split("\n")
    picked = sorted(set(n for n in line_numbers if 1 <= n <= len(lines)))
    if not picked:
        return {"moved": 0, "backup": None}
    backup = index.with_name(index.name + ".bak-" + stamp())
    shutil.copy2(str(index), str(backup))
    moved = [lines[n - 1] for n in picked]
    keep = [line for i, line in enumerate(lines) if i + 1 not in set(picked)]
    archive = index.with_name("MEMORY_ARCHIVE.md")
    with archive.open("a", encoding="utf-8") as handle:
        handle.write(f"\n## archived {dt.date.today().isoformat()} by raynsis-footprint\n" + "\n".join(moved) + "\n")
    index.write_text("\n".join(keep), encoding="utf-8")
    return {"moved": len(moved), "backup": str(backup), "archive": str(archive), "bytes_after": file_bytes(index)}


# ── gate (SessionStart hook) ───────────────────────────────────────────────────

def load_limits(home: Path) -> Dict[str, int]:
    limits = dict(DEFAULT_LIMITS)
    custom = read_json(state_dir(home) / "limits.json", {})
    if isinstance(custom, dict):
        for key, value in custom.items():
            if key in limits and isinstance(value, int) and value > 0:
                limits[key] = value
    return limits


def gate_lines(home: Path) -> List[str]:
    """One line per exceeded limit; empty list when everything is within limits. Bounded work: at most five recent sessions."""
    limits = load_limits(home)
    out = []

    def check(item: str, value: int, key: str) -> None:
        if value > limits[key]:
            out.append(f"raynsis-footprint: {item} {value} over limit {limits[key]}")

    check("CLAUDE.md bytes", file_bytes(home / "CLAUDE.md"), "claude_md_bytes")
    indexes = memory_indexes(home)
    if indexes:
        worst = max(indexes, key=file_bytes)
        check(f"memory index bytes ({worst.parent.parent.name[-24:]})", file_bytes(worst), "memory_index_bytes")
    check("user skills", len(user_skills(home)), "user_skills")
    for f in main_sessions(home)[:5]:
        tokens = session_startup(f, full=False)["startup_tokens"]
        if tokens:
            check("last startup tokens", tokens, "startup_tokens")
            break
    return out


def gate(home: Path) -> int:
    """Hook entry point: never raises, always returns 0, prints nothing when within limits."""
    try:
        for line in gate_lines(home):
            print(line)
    except Exception:
        pass
    return 0


# ── install ────────────────────────────────────────────────────────────────────

def hook_command() -> str:
    """Built from the running interpreter so it works on Windows, where `python3` is often an empty Store shortcut."""
    exe = str(sys.executable).replace("\\", "/")
    script = str(Path(__file__).resolve().parent / "hook.py").replace("\\", "/")
    return f'"{exe}" "{script}"'


def _is_ours(entry: Any) -> bool:
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    return any(HOOK_MARKER in str(h.get("command") or "").replace("\\", "/") for h in hooks or [] if isinstance(h, dict))


def install(home: Path, apply: bool = False, remove: bool = False, command: Optional[str] = None) -> Dict[str, Any]:
    path = home / "settings.json"
    settings = read_json(path, None)
    if settings is None:
        if path.exists() and file_bytes(path) > 0:
            return {"changed": False, "error": "settings.json is not valid JSON; fix it first"}
        settings = {}
    if not isinstance(settings, dict):
        return {"changed": False, "error": "settings.json is not a JSON object"}
    hooks = settings.setdefault("hooks", {}) if not remove else settings.get("hooks", {})
    if not isinstance(hooks, dict):
        return {"changed": False, "error": "settings.json hooks is not an object"}
    starts = hooks.get("SessionStart") or []
    present = any(_is_ours(e) for e in starts)
    if remove:
        if not present:
            return {"changed": False, "note": "not installed"}
        hooks["SessionStart"] = [e for e in starts if not _is_ours(e)]
        if not hooks["SessionStart"]:
            del hooks["SessionStart"]
    else:
        if present:
            return {"changed": False, "note": "already installed"}
        entry = {"hooks": [{"type": "command", "command": command or hook_command(), "timeout": 10}]}
        hooks["SessionStart"] = list(starts) + [entry]
    if not apply:
        return {"changed": False, "note": "dry run: add --apply to write", "would": "remove" if remove else "install"}
    backup = None
    if path.exists():
        backup = path.with_name(path.name + ".bak-" + stamp())
        shutil.copy2(str(path), str(backup))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"changed": True, "backup": str(backup) if backup else None}
