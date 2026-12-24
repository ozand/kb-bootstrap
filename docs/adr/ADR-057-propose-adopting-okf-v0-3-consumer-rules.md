# ADR-057: Adopt OKF v0.3 consumer rules with a separate project policy

**Status**: Proposed
**Date**: 2026-12-24
**Authors**: Claude Code
**Related**: ADR-003, ADR-005, ADR-006, ADR-008, ADR-009, ADR-047, ADR-048

## Context

The canonical profile targets OKF v0.2. OKF v0.3 ([specification](https://github.com/open-knowledge-format/open-knowledge-format/blob/main/SPEC.md)) has two breaking changes (relative path resolution from the containing file; trust tiers from current verification events only), and several rules that the current validator contradicts: it rejects non-concept Markdown, date-only timestamps, `team:` actors, `..` segments that stay inside the bundle, and `okf_version: "0.3"`.

The owner authorized implementation of OKF v0.3 support on 2026-12-24. This record states the choices made during that implementation. It remains Proposed until independent review and acceptance; nothing in it claims that acceptance, a release, or a consumer migration has happened.

## Decision

### Two levels of diagnostics

Errors fail validation. Warnings are listed and do not fail it. OKF v0.3 tolerances become warnings or are accepted silently. Project safety rules remain errors: secret-like values, absolute local, drive or UNC paths, backslashes, control characters, credentials in URLs, non-HTTP(S) URL schemes in `sources[].resource`, encoded traversal or separators, paths that leave the canonical root, and symlinks.

### Concepts and values

- A `.md` file without frontmatter, or without a non-empty string `type`, is not a concept: warning, no further field checks, no graph export node. An opened but unclosed frontmatter block, invalid YAML, and a non-mapping block remain errors.
- Files and directories whose names start with `.` are not part of the bundle.
- A null value, empty string or empty list is the same as an absent key. A scalar `tags` value is one tag; a `sources` mapping is a list of one.
- An unknown scalar `status` is a warning.
- A `verified` event without `by` or `at`, `generated` without `by`, and a `sources` entry without `resource` are ignored with a warning. Present but malformed or unsafe values remain errors.
- Metadata timestamps accept a date (start of day, UTC) or an offset-aware date-time. `--now` is unchanged.
- Actors accept any `<scheme>:<id>`. The evidence-binding actor rule (ADR-036) is unchanged.
- Relative resources may contain `.`, `..` and percent-encoded or non-ASCII characters while they stay inside the canonical root. Prose containing spaces that is not path-like is a scope descriptor.

### Paths, lifecycle and graph

- `sources[].resource`, `computation`, `executor.resource`, `attester.resource` and `superseded_by` resolve from the containing file, or from the canonical root when they start with `/`. A missing target is a warning. When the root index declares 0.2 or nothing, a bare path that exists only from the root is reported as a 0.2 fallback.
- `superseded_by` without `status: deprecated` is a warning.
- Path fields that resolve to a concept are graph edges. Reference-style links and percent-encoded targets are read by the graph check and export.
- Graph export becomes artifact `version: 2`, profile `kb-bootstrap.okf-v0.3-minimal`, because the edge set changes meaning. The object shape is unchanged.

### Published bundle

The root `index.md` may declare `okf_version` `"0.2"` or `"0.3"`, or none, with any other keys. Publication stays stricter than conformance: a non-reserved Markdown file that is not a concept still blocks, so that agent instructions or drafts are not published by accident. Another declared version also blocks: v0.3 asks consumers not to refuse such a bundle, but publication is a producer gate and does not release what it cannot check. The archive remains Markdown-only.

### Trust tiers

kb-bootstrap does not calculate trust tiers and this record does not add that. Documentation and generated guidance state the v0.3 rule.

### Replaced rules

On acceptance this record replaces only the clauses of ADR-003, ADR-005, ADR-006, ADR-008/009 and ADR-047 that conflict with the rules above. Their other provisions, and the ADR-048 deferral of Attested Computation validation, remain.

## Consequences

Existing knowledge bases see fewer failures, with these exceptions: a broken reference-style link now fails the graph check, and graph export consumers must accept version 2. A file whose `type` was mistyped is now only a warning. Nothing is migrated or rewritten.

## Alternatives Considered

- **Strict validator with an OKF-conformance switch**: two behaviours to maintain and the default would still reject conformant bundles.
- **Trim project safety rules to the specification**: weakens the egress boundary.
- **Keep graph export at version 1**: consumers could not tell link edges from the wider set.
- **Publish non-concept files**: conformant, but silently widens what leaves the repository.

## Test Contract

| Claim | Synthetic case |
|---|---|
| Tolerated v0.3 forms pass, with warnings where stated | `tests/test_okf_v0_3.py` tolerance cases |
| Safety rules still fail | escaping, secret-like, drive and encoded-traversal cases |
| Paths resolve from the file; 0.2 fallback is only a warning | path resolution cases |
| Path fields and reference-style links reach the graph | graph and export cases |
| Publication accepts 0.3 root metadata and still blocks non-concepts | published bundle cases |
