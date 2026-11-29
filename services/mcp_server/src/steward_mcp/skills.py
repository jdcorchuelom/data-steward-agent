"""Skill resources: skill://index and skill://<nombre> read from SKILLS_DIR/<nombre>/SKILL.md."""
from __future__ import annotations

import re
from pathlib import Path

_NAME_RX = re.compile(r"^[A-Za-z0-9_\-]+$")


def _frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.DOTALL)
    out: dict[str, str] = {}
    if not m:
        return out
    key = None
    for line in m.group(1).splitlines():
        kv = re.match(r"^([A-Za-z_\-]+):\s*(.*)$", line)
        if kv:
            key = kv.group(1)
            out[key] = kv.group(2).strip().strip("'\"").lstrip(">|").strip()
        elif key and line.strip():
            out[key] = (out[key] + " " + line.strip()).strip()
    return out


class Skills:
    def __init__(self, skills_dir: Path | str):
        self.dir = Path(skills_dir)

    def _names(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        return sorted(p.name for p in self.dir.iterdir() if p.is_dir() and (p / "SKILL.md").is_file())

    def index(self) -> str:
        names = self._names()
        if not names:
            return "(no hay skills disponibles todavia)"
        lines = []
        for n in names:
            fm = _frontmatter((self.dir / n / "SKILL.md").read_text(encoding="utf-8"))
            lines.append(f"- {fm.get('name', n)}: {fm.get('description', '')}")
        return "\n".join(lines)

    def get(self, nombre: str) -> str:
        if not _NAME_RX.match(nombre):
            raise ValueError(f"Nombre de skill invalido: {nombre}")
        p = self.dir / nombre / "SKILL.md"
        if not p.is_file():
            raise ValueError(f"La skill '{nombre}' no existe")
        return p.read_text(encoding="utf-8")
