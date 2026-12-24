"""Bounded deterministic provenance and freshness validation for canonical concepts."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union
from urllib.parse import unquote, unquote_to_bytes, urlsplit

import yaml
from yaml.constructor import ConstructorError

from .canonical_profile import (
    NO_FRONTMATTER,
    VALID_STATUSES,
    _concept_files,
    _traverses_symlink,
    is_empty,
    not_a_concept_reason,
)
from .okf_paths import declared_version, exists_inside, is_path, path_fields, resolve

MAX_TIMESTAMP_LENGTH = 128
TIMESTAMP_PATTERN = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})"
    r"T(?P<time_hour>\d{2}):(?P<time_minute>\d{2}):(?P<second>\d{2})"
    r"(?:\.(?P<fraction>\d+))?"
    r"(?:Z|(?P<sign>[+-])(?P<offset_hour>\d{2}):(?P<offset_minute>\d{2}))$"
)
DRIVE_PATTERN = re.compile(r"^[A-Za-z]:[/\\]")
INVALID_PERCENT_PATTERN = re.compile(r"%(?![0-9A-Fa-f]{2})")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SCHEME_ACTOR_PATTERN = re.compile(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+._-]+):[^\s/\\][^\s\\]*$")
PROSE_URI_PATTERN = re.compile(r"^(?:[A-Za-z]:|[A-Za-z][A-Za-z0-9+.-]*:\S)")
UNSAFE_ACTOR_ID_PATTERN = re.compile(r"//|:/|:[^@]*@")
URI_SCHEMES = {"data", "file", "ftp", "http", "https", "mailto", "ssh", "tel", "urn"}
CREDENTIAL_WORD_PATTERN = re.compile(
    r"(?i)(token|password|secret|api[_-]?key|authorization)\s*[:=]"
)
CANONICAL_ACTOR_PATTERN = re.compile(
    r"^(?:[A-Za-z0-9._@+-]+(?:/[A-Za-z0-9._@+-]+)?|human:[A-Za-z0-9._@+-]+|process:[A-Za-z0-9._@+-]+)$"
)


class _ProvenanceLoader(yaml.SafeLoader):
    """Keep timestamps as strings, retain other native types, reject duplicate keys."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=False)
            try:
                duplicate = key in seen
            except TypeError as exc:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found an unhashable mapping key",
                    key_node.start_mark,
                ) from exc
            if duplicate:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found a duplicate mapping key",
                    key_node.start_mark,
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


_ProvenanceLoader.yaml_implicit_resolvers = {
    key: list(value) for key, value in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
for first_character, resolvers in list(_ProvenanceLoader.yaml_implicit_resolvers.items()):
    _ProvenanceLoader.yaml_implicit_resolvers[first_character] = [
        (tag, expression)
        for tag, expression in resolvers
        if tag != "tag:yaml.org,2002:timestamp"
    ]


def parse_timestamp(value: object) -> Optional[Fraction]:
    """Return exact UTC seconds so arbitrary fractional precision is preserved."""
    if not isinstance(value, str) or len(value) > MAX_TIMESTAMP_LENGTH:
        return None
    match = TIMESTAMP_PATTERN.fullmatch(value)
    if not match:
        return None

    offset_hour = int(match.group("offset_hour") or 0)
    offset_minute = int(match.group("offset_minute") or 0)
    if (
        offset_minute >= 60
        or offset_hour > 14
        or (offset_hour == 14 and offset_minute != 0)
    ):
        return None

    offset = f"{match.group('sign') or '+'}{offset_hour:02d}:{offset_minute:02d}"
    whole_value = (
        f"{match.group('year')}-{match.group('month')}-{match.group('day')}"
        f"T{match.group('time_hour')}:{match.group('time_minute')}:{match.group('second')}"
        f"{offset}"
    )
    try:
        parsed = datetime.fromisoformat(whole_value).astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = parsed - epoch
    whole_seconds = delta.days * 86400 + delta.seconds
    fraction_text = match.group("fraction")
    fraction = (
        Fraction(int(fraction_text), 10 ** len(fraction_text))
        if fraction_text
        else Fraction(0)
    )
    return Fraction(whole_seconds) + fraction


def _safe_legacy_actor(value: object) -> bool:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        return False
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        return False
    if "://" in value or value.startswith(("/", "\\")) or DRIVE_PATTERN.match(value):
        return False
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value) and not value.startswith("human:"):
        return False
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T.*)?", value):
        return False
    return not CREDENTIAL_WORD_PATTERN.search(value)


def _safe_actor(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 256
        and bool(CANONICAL_ACTOR_PATTERN.fullmatch(value) or _safe_legacy_actor(value))
    )


def parse_metadata_timestamp(value: object) -> Optional[Fraction]:
    """Frontmatter timestamps also accept a date: the start of that day in UTC."""
    if isinstance(value, str) and DATE_PATTERN.fullmatch(value):
        return parse_timestamp(value + "T00:00:00Z")
    return parse_timestamp(value)


def _safe_okf_actor(value: object) -> bool:
    """The shared actor rule plus any non-URI OKF ``<scheme>:<id>``."""
    if not isinstance(value, str) or len(value) > 256 or CREDENTIAL_WORD_PATTERN.search(value):
        return False
    if _safe_actor(value):
        return True
    match = SCHEME_ACTOR_PATTERN.fullmatch(value)
    return bool(
        match
        and value.isprintable()
        and match.group("scheme").lower() not in URI_SCHEMES
        and not UNSAFE_ACTOR_ID_PATTERN.search(value)
    )


def _safe_path_segment(segment: str) -> bool:
    if INVALID_PERCENT_PATTERN.search(segment):
        return False
    try:
        decoded = unquote_to_bytes(segment).decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return False
    if any(ord(character) < 32 or ord(character) == 127 for character in decoded):
        return False
    if "/" in decoded or "\\" in decoded or decoded in {".", ".."}:
        return False
    if not decoded or decoded[0] in ".~" or any(character in "%:?#" for character in decoded):
        return False
    return decoded.isprintable()


def _safe_scope(value: str) -> bool:
    payload = value[len("scope:"):]
    return (
        1 <= len(payload) <= 256
        and payload == payload.strip()
        and all(character.isprintable() and ord(character) >= 32 and ord(character) != 127 for character in payload)
    )


def _safe_resource(value: object, source_dir: str = "") -> bool:
    if not isinstance(value, str) or not value:
        return False
    if value.startswith("scope:"):
        return _safe_scope(value)
    if len(value) > 256:
        return False
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        return False
    if CREDENTIAL_WORD_PATTERN.search(unquote(value)):
        return False
    if any(character.isspace() for character in value):
        if PROSE_URI_PATTERN.match(value):
            return False
        # Prose without path separators is a scope descriptor, not a path.
        if "/" in value or "\\" in value or CREDENTIAL_WORD_PATTERN.search(value):
            return False
        return value == value.strip() and value.isprintable()
    if DRIVE_PATTERN.match(value):
        return False
    if CREDENTIAL_WORD_PATTERN.search(value) or INVALID_PERCENT_PATTERN.search(value):
        return False

    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if parsed.scheme:
        if parsed.scheme.lower() not in {"http", "https"} or "@" in parsed.netloc:
            return False
        try:
            hostname = parsed.hostname
            parsed.port
        except ValueError:
            return False
        if not hostname or "\\" in value:
            return False
        decoded_value = unquote(value)
        if any(ord(character) < 32 or ord(character) == 127 for character in decoded_value):
            return False
        if "%" in decoded_value or "\\" in decoded_value or "%" in parsed.netloc:
            return False
        if re.search(r"(?i)%2f|%5c", parsed.path):
            return False
        decoded_path = unquote(parsed.path)
        path_parts = decoded_path.split("/")
        if any(part in {".", ".."} for part in path_parts):
            return False
        if any("%" in part for part in path_parts):
            return False
        return True

    if "\\" in value or "?" in value or "#" in value:
        return False
    bundle_root = value.startswith("/")
    reference = value[1:] if bundle_root else value
    stack = [] if bundle_root else [part for part in source_dir.split("/") if part]
    for part in reference.split("/"):
        if part == ".":
            continue
        if part == "..":
            if not stack:
                return False
            stack.pop()
        elif not part or not _safe_path_segment(part):
            return False
        else:
            stack.append(part)
    return bool(stack)


def _frontmatter_native(path: Path) -> Tuple[Dict[str, object], str]:
    if path.is_symlink() or _traverses_symlink(path):
        return {}, "symlinked path is not allowed"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return {}, "cannot read UTF-8 Markdown"
    if not lines or lines[0] != "---":
        return {}, NO_FRONTMATTER
    try:
        end = lines.index("---", 1)
    except ValueError:
        return {}, "unclosed YAML frontmatter"
    try:
        parsed = yaml.load("\n".join(lines[1:end]), Loader=_ProvenanceLoader)
    except yaml.YAMLError:
        return {}, "frontmatter is invalid YAML"
    if not isinstance(parsed, dict):
        return {}, "frontmatter must be a mapping"
    return parsed, ""


Findings = Tuple[List[str], List[str]]  # (errors, warnings)


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else [value]


def _generated_findings(value: object) -> Findings:
    if not isinstance(value, dict):
        return ["generated must be a mapping"], []
    errors: List[str] = []
    warnings: List[str] = []
    if is_empty(value.get("by")):
        warnings.append("generated.by is missing")
    elif not _safe_okf_actor(value.get("by")):
        errors.append("generated.by is unsafe")
    if not is_empty(value.get("at")) and parse_metadata_timestamp(value.get("at")) is None:
        errors.append("generated.at must be a date or an offset-aware timestamp")
    return errors, warnings


def _verified_findings(value: object) -> Findings:
    errors: List[str] = []
    warnings: List[str] = []
    for position, event in enumerate(_as_list(value), start=1):
        label = f"verified event {position}"
        if not isinstance(event, dict):
            if isinstance(event, (dict, list)) or (
                isinstance(event, str) and event and not _safe_okf_actor(event)
            ):
                errors.append(f"{label} is unsafe")
            else:
                warnings.append(f"{label} is not a mapping; ignored")
            continue
        for key in ("by", "at"):
            if is_empty(event.get(key)):
                warnings.append(f"{label}.{key} is missing; event ignored")
        if not is_empty(event.get("by")) and not _safe_okf_actor(event.get("by")):
            errors.append(f"{label}.by is unsafe")
        if not is_empty(event.get("at")) and parse_metadata_timestamp(event.get("at")) is None:
            errors.append(f"{label}.at must be a date or an offset-aware timestamp")
    return errors, warnings


def _usage_window_errors(value: object, field: str) -> List[str]:
    if not isinstance(value, dict):
        return [f"{field} must be a mapping"]
    errors: List[str] = []
    bounds: Dict[str, Fraction] = {}
    for bound in ("from", "to"):
        timestamp = parse_metadata_timestamp(value.get(bound))
        if timestamp is None:
            errors.append(f"{field}.{bound} must be a date or an offset-aware timestamp")
        else:
            bounds[bound] = timestamp
    if len(bounds) == 2 and bounds["from"] > bounds["to"]:
        errors.append(f"{field} bounds are reversed")
    return errors


def _sources_findings(value: object, source_dir: str) -> Findings:
    errors: List[str] = []
    warnings: List[str] = []
    for position, source in enumerate(_as_list(value), start=1):
        label = f"source {position}"
        if not isinstance(source, dict):
            if isinstance(source, list) or (
                isinstance(source, str) and source and not _safe_resource(source, source_dir)
            ):
                errors.append(f"{label} is unsafe")
            else:
                warnings.append(
                    f"{label} must be a mapping; ignored; use a resource key, e.g. {{resource: /docs/source.md}}"
                )
            continue
        if is_empty(source.get("resource")):
            warnings.append(f"{label}.resource is missing; entry ignored")
        elif not _safe_resource(source.get("resource"), source_dir):
            errors.append(f"{label}.resource is unsafe")
        if not is_empty(source.get("author")) and not _safe_okf_actor(source["author"]):
            errors.append(f"{label}.author is unsafe")
        if not is_empty(source.get("last_modified")) and parse_metadata_timestamp(source["last_modified"]) is None:
            errors.append(f"{label}.last_modified must be a date or an offset-aware timestamp")
        if not is_empty(source.get("usage_window")):
            errors.extend(_usage_window_errors(source["usage_window"], f"{label}.usage_window"))
    return errors, warnings


def _path_warnings(
    root: Path, metadata: Dict[str, object], source_dir: str, version: Optional[str]
) -> List[str]:
    """Report path fields that do not resolve; never open them or echo values."""
    warnings: List[str] = []
    for label, value in path_fields(metadata):
        if not is_path(value):
            continue
        target = resolve(value, source_dir)
        if exists_inside(root, target):
            continue
        if not value.startswith("/") and exists_inside(root, resolve(value, "")):
            fallback = " (v0.2 fallback)" if version in (None, "0.1", "0.2") else ""
            warnings.append(f"{label} resolves only from the bundle root{fallback}; write a leading /")
        elif target is None:
            warnings.append(f"{label} points outside the bundle or is unsafe")
        else:
            warnings.append(f"{label} does not resolve")
    if not is_empty(metadata.get("superseded_by")) and metadata.get("status") != "deprecated":
        warnings.append("superseded_by has no meaning without status: deprecated")
    return warnings


def validate_canonical_provenance(
    base_dir: Union[str, Path], now: Optional[object] = None
) -> Tuple[str, bool]:
    """Validate bounded optional families and classify freshness deterministically."""
    explicit_now: Optional[Fraction] = None
    if now is not None:
        explicit_now = parse_timestamp(now)
        if explicit_now is None:
            return "RESULT: BLOCKED (--now must be an offset-aware timestamp)", False

    raw_root = Path(base_dir).absolute()
    root = raw_root.resolve()
    if _traverses_symlink(raw_root):
        return "RESULT: BLOCKED (canonical root traverses a symlink)", False
    if not root.is_dir():
        return "RESULT: BLOCKED (canonical root is unavailable)", False

    concept_files, traversal_errors = _concept_files(root)
    errors: List[str] = list(traversal_errors)
    counts = {
        "generated_present": 0,
        "generated_absent": 0,
        "generated_invalid": 0,
        "verified_present": 0,
        "verified_absent": 0,
        "verified_invalid": 0,
        "sources_present": 0,
        "sources_absent": 0,
        "sources_invalid": 0,
        "fresh": 0,
        "stale": 0,
        "unknown": 0,
        "freshness_invalid": 0,
    }

    warnings: List[str] = []
    concept_count = 0
    version = declared_version(root)
    for concept in concept_files:
        relative = concept.relative_to(root).as_posix()
        source_dir = relative.rpartition("/")[0]
        metadata, frontmatter_error = _frontmatter_native(concept)
        # Non-concepts are reported by the canonical profile section.
        if frontmatter_error == NO_FRONTMATTER:
            continue
        if frontmatter_error:
            concept_count += 1
            errors.append(f"{relative}: {frontmatter_error}")
            errors.append(f"{relative}: provenance fields are unavailable")
            counts["freshness_invalid"] += 1
            continue
        if not_a_concept_reason(metadata):
            continue
        concept_count += 1
        warnings.extend(
            f"{relative}: {warning}"
            for warning in _path_warnings(root, metadata, source_dir, version)
        )

        if not is_empty(metadata.get("usage_window")):
            errors.extend(
                f"{relative}: {error}"
                for error in _usage_window_errors(metadata["usage_window"], "usage_window")
            )

        status = metadata.get("status")
        if not is_empty(status):
            if isinstance(status, (dict, list)):
                errors.append(f"{relative}: status must be draft, stable, or deprecated")
            elif status not in VALID_STATUSES:
                warnings.append(f"{relative}: status is not draft, stable, or deprecated; not treated as stable")

        for field in ("generated", "verified", "sources"):
            if is_empty(metadata.get(field)):
                counts[f"{field}_absent"] += 1
                continue
            if field == "generated":
                field_errors, field_warnings = _generated_findings(metadata[field])
            elif field == "verified":
                field_errors, field_warnings = _verified_findings(metadata[field])
            else:
                field_errors, field_warnings = _sources_findings(metadata[field], source_dir)
            warnings.extend(f"{relative}: {warning}" for warning in field_warnings)
            if field_errors:
                counts[f"{field}_invalid"] += 1
                errors.extend(f"{relative}: {error}" for error in field_errors)
            else:
                counts[f"{field}_present"] += 1

        if is_empty(metadata.get("stale_after")):
            counts["unknown"] += 1
            continue
        stale_after = parse_metadata_timestamp(metadata.get("stale_after"))
        if stale_after is None:
            counts["freshness_invalid"] += 1
            errors.append(f"{relative}: stale_after must be a date or an offset-aware timestamp")
        elif explicit_now is None:
            counts["unknown"] += 1
        elif explicit_now < stale_after:
            counts["fresh"] += 1
        else:
            counts["stale"] += 1

    errors.sort()
    lines = [
        "=== Canonical Provenance/Freshness Profile ===",
        f"Concept files: {concept_count}",
        (
            "Generated: "
            f"present={counts['generated_present']} "
            f"absent={counts['generated_absent']} "
            f"invalid={counts['generated_invalid']}"
        ),
        (
            "Verified: "
            f"present={counts['verified_present']} "
            f"absent={counts['verified_absent']} "
            f"invalid={counts['verified_invalid']}"
        ),
        (
            "Sources: "
            f"present={counts['sources_present']} "
            f"absent={counts['sources_absent']} "
            f"invalid={counts['sources_invalid']}"
        ),
        (
            "Freshness: "
            f"fresh={counts['fresh']} stale={counts['stale']} "
            f"unknown={counts['unknown']} invalid={counts['freshness_invalid']}"
        ),
        f"Comparison time: {'explicit' if explicit_now is not None else 'absent'}",
    ]
    if errors:
        lines.append(f"ERRORS ({len(errors)}):")
        lines.extend(f"   - {error}" for error in errors)
    else:
        lines.append("ERRORS: 0")
    if warnings:
        lines.append(f"WARNINGS ({len(warnings)}):")
        lines.extend(f"   - {warning}" for warning in sorted(warnings))
    lines.append("Source mutation: no")
    return "\n".join(lines), not errors
