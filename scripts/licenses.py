"""Collects the licence texts of everything installed next to RCAI, for the desktop app. Used by desktop.spec."""
import importlib.metadata as md
import re
import sys
from pathlib import Path

NAME = re.compile(r"(^|/)(licen[sc]e|copying|notice|authors)[^/]*$", re.I)
NOT_SHIPPED = {"pip", "setuptools", "wheel", "pytest", "pytest-asyncio", "pluggy", "iniconfig", "pyinstaller-hooks-contrib", "altgraph", "pefile", "macholib"}


def collect() -> str:
    parts = []
    for base in (Path(sys.base_prefix), Path(sys.base_prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"):
        if (base / "LICENSE.txt").is_file():
            parts.append(("Python", (base / "LICENSE.txt").read_text(encoding="utf-8", errors="replace")))
            break
    for d in md.distributions():
        name = d.metadata["Name"]
        if name.lower() in NOT_SHIPPED:
            continue
        texts = [Path(d.locate_file(f)).read_text(encoding="utf-8", errors="replace") for f in d.files or []
                 if NAME.search(f.as_posix()) and f.suffix.lower() not in (".py", ".pyc") and Path(d.locate_file(f)).is_file()]
        said = d.metadata.get("License-Expression") or d.metadata.get("License") or ", ".join(
            c for c in d.metadata.get_all("Classifier") or [] if c.startswith("License")) or "not stated"
        parts.append((f"{name} {d.version}", "\n\n".join(texts) or f"Licence: {said}\n{d.metadata.get('Home-page') or ''}"))
    line = "=" * 72
    return "\n\n".join(f"{line}\n{n}\n{line}\n{t.strip()}" for n, t in sorted(parts, key=lambda p: p[0].lower())) + "\n"
