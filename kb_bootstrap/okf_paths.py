"""OKF v0.3 path fields, path resolution and reference-style links."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote

from .canonical_profile import _frontmatter, _traverses_symlink

MAX_PATH_LENGTH = 1024
MAX_PATH_SEGMENTS = 64
DRIVE_SEGMENT_PATTERN = re.compile(r"^[A-Za-z]:")
SCHEME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
DEFINITION_PATTERN = re.compile(
    r"^ {0,3}\[(?!\^)([^\[\]\n]+)\]:[ \t]*(<[^>]*>|\S+)", re.MULTILINE
)
FULL_REFERENCE_PATTERN = re.compile(r"(?<!!)\[([^\[\]]*)\]\[([^\[\]]*)\]")
SHORTCUT_PATTERN = re.compile(r"(?<![!\]])\[([^\[\]]+)\](?![\[(:])")


def path_fields(metadata: Dict[str, object]) -> List[Tuple[str, str]]:
    """Return (label, value) for every non-empty path field (section 6.2)."""
    found: List[Tuple[str, object]] = []
    for field in ("resource", "computation", "superseded_by"):
        found.append((field, metadata.get(field)))
    sources = metadata.get("sources")
    for position, source in enumerate(
        sources if isinstance(sources, list) else [sources], start=1
    ):
        if isinstance(source, dict):
            found.append((f"source {position}.resource", source.get("resource")))
    for field in ("executor", "attester"):
        entry = metadata.get(field)
        if isinstance(entry, dict):
            found.append((f"{field}.resource", entry.get("resource")))
    return [(label, value) for label, value in found if isinstance(value, str) and value]


def is_path(value: str) -> bool:
    """False for URLs, ``scope:`` values and prose scope descriptors."""
    if SCHEME_PATTERN.match(value) or value.startswith("//"):
        return False
    return "/" in value or not any(character.isspace() for character in value)


def resolve(value: str, source_dir: str) -> Optional[str]:
    """Resolve to a root-relative POSIX path; None if unsafe or outside the root."""
    reference = value.split("#", 1)[0]
    if not reference or "\\" in reference or "\x00" in reference:
        return None
    if len(reference) > MAX_PATH_LENGTH or reference.count("/") >= MAX_PATH_SEGMENTS:
        return None
    stack = [] if reference.startswith("/") else [p for p in source_dir.split("/") if p]
    for raw in reference.split("/"):
        part = unquote(raw)
        if "/" in part or "\\" in part or "\x00" in part or (part != raw and part in (".", "..")):
            return None
        # A drive segment would make pathlib leave the root on Windows.
        if DRIVE_SEGMENT_PATTERN.match(part):
            return None
        if part in ("", "."):
            continue
        if part == "..":
            if not stack:
                return None
            stack.pop()
        else:
            stack.append(part)
    return "/".join(stack) or None


def exists_inside(root: Path, relative: Optional[str]) -> bool:
    """Stat a contained path without opening it or following symlinks."""
    if not relative:
        return False
    target = root / relative
    try:
        return not _traverses_symlink(target) and target.exists()
    except (OSError, ValueError):
        return False


def declared_version(root: Path) -> Optional[str]:
    """Return ``okf_version`` from the bundle-root index, if readable."""
    index = root / "index.md"
    if not index.is_file():
        return None
    metadata, error = _frontmatter(index)
    version = None if error else metadata.get("okf_version")
    return version if isinstance(version, str) else None


def reference_link_targets(body: str) -> List[str]:
    """Return destinations of reference-style links that the body actually uses."""
    visible = re.sub(r"`[^`\n]*`", "", body)
    definitions: Dict[str, str] = {}
    for match in DEFINITION_PATTERN.finditer(visible):
        definitions.setdefault(" ".join(match.group(1).split()).casefold(), match.group(2))
    if not definitions:
        return []
    text = DEFINITION_PATTERN.sub("", visible)
    labels = [second or first for first, second in FULL_REFERENCE_PATTERN.findall(text)]
    labels.extend(SHORTCUT_PATTERN.findall(FULL_REFERENCE_PATTERN.sub("", text)))
    keys = (" ".join(label.split()).casefold() for label in labels)
    return [definitions[key] for key in dict.fromkeys(keys) if key in definitions]
