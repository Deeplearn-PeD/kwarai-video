"""Split a script into shots."""

from __future__ import annotations

import re


def split_into_shots(script: str) -> list[tuple[str, str]]:
    """Split a script into (title, text) chunks on markdown headings, or on blank lines."""
    script = script.strip()
    if not script:
        return []
    if re.search(r"^#{1,3}\s+\S", script, flags=re.M):
        parts = []
        for block in re.split(r"^(?=#{1,3}\s+)", script, flags=re.M):
            block = block.strip()
            if not block:
                continue
            first, _, rest = block.partition("\n")
            if first.startswith("#"):
                parts.append((first.lstrip("#").strip(), rest.strip()))
            else:
                parts.append(("Intro", block))
        return parts
    blocks = [b.strip() for b in re.split(r"\n\s*\n", script) if b.strip()]
    return [(f"Shot {i}", b) for i, b in enumerate(blocks, 1)]
