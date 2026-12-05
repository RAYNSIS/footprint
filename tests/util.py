"""Synthetic Claude Code home for tests. No real transcript content is ever used."""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import List, Optional


def assistant(tokens: int = 0, sidechain: bool = False, skill: Optional[str] = None, model: str = "claude-test-1") -> dict:
    content: List[dict] = [{"type": "text", "text": "ok"}]
    if skill:
        content.append({"type": "tool_use", "name": "Skill", "input": {"skill": skill}})
    msg = {"model": model, "content": content}
    if tokens:
        msg["usage"] = {"input_tokens": 10, "cache_creation_input_tokens": tokens - 110, "cache_read_input_tokens": 100}
    return {"type": "assistant", "isSidechain": sidechain, "message": msg}


def attachment(kind: str, size: int = 100, hook: Optional[str] = None) -> dict:
    att = {"type": kind, "content": "x" * size}
    if hook:
        att["hookName"] = hook
    return {"type": "attachment", "attachment": att}


class Home:
    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "home with space" / ".claude"
        self.path.mkdir(parents=True)

    def close(self) -> None:
        self._tmp.cleanup()

    def session(self, name: str, records: list, project: str = "proj", age_days: float = 0, raw_extra: str = "") -> Path:
        d = self.path / "projects" / project
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{name}.jsonl"
        f.write_text("\n".join(json.dumps(r) for r in records) + ("\n" + raw_extra if raw_extra else "") + "\n", encoding="utf-8")
        if age_days:
            t = time.time() - age_days * 86400
            os.utime(str(f), (t, t))
        return f

    def skill(self, name: str, description: str = "does a thing") -> Path:
        d = self.path / "skills" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\nbody\n", encoding="utf-8")
        return d

    def memory(self, lines: List[str], files: Optional[dict] = None, project: str = "proj") -> Path:
        d = self.path / "projects" / project / "memory"
        d.mkdir(parents=True, exist_ok=True)
        for fname, age in (files or {}).items():
            p = d / fname
            p.write_text("fact\n", encoding="utf-8")
            if age:
                t = time.time() - age * 86400
                os.utime(str(p), (t, t))
        index = d / "MEMORY.md"
        index.write_text("\n".join(lines), encoding="utf-8")
        return index

    def settings(self, data: dict) -> Path:
        p = self.path / "settings.json"
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return p
