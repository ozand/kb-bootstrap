"""OKF v0.3 behaviour adopted by ADR-057, on synthetic bundles."""
import tempfile
import time
import unittest
from pathlib import Path

from kb_bootstrap.canonical_graph_export import build_canonical_graph
from kb_bootstrap.canonical_profile import validate_canonical_profile
from kb_bootstrap.canonical_provenance import validate_canonical_provenance
from kb_bootstrap.graph_linter import validate as validate_graph
from kb_bootstrap.okf_paths import reference_link_targets, resolve
from kb_bootstrap.published_bundle_export import build_published_bundle


def concept(frontmatter="", body=""):
    return "---\ntype: Concept\n" + frontmatter + "---\n" + body


class OkfTestCase(unittest.TestCase):
    def bundle(self, files):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return root


class ToleranceTests(OkfTestCase):
    def check(self, frontmatter):
        root = self.bundle({"c.md": concept(frontmatter), "a.md": concept(), "my notes.md": concept()})
        profile, profile_ok = validate_canonical_profile(root)
        provenance, provenance_ok = validate_canonical_provenance(root)
        return profile_ok and provenance_ok, profile + "\n" + provenance

    def test_tolerated_forms_pass_without_warnings(self):
        for frontmatter in (
            "stale_after: 2027-01-01\nverified: {by: 'human:a', at: '2027-01-01'}\n",
            "verified: {by: 'team:finance-fpa', at: '2026-01-01T00:00:00Z'}\n",
            "generated: {by: 'service:bot'}\n",
            "sources: {resource: a.md}\n",
            "sources: [{resource: all queries in project X}]\n",
            "sources: [{resource: 'my%20notes.md'}]\n",
            "tags: finance\n",
            "title:\ntags: []\nstatus: ''\ngenerated:\nsources:\n",
            "x-acme-owner: a\n",
        ):
            with self.subTest(frontmatter=frontmatter):
                valid, report = self.check(frontmatter)
                self.assertTrue(valid, report)
                self.assertNotIn("WARNINGS", report)

    def test_ignored_entries_and_unknown_status_warn(self):
        for frontmatter, expected in (
            ("status: archived\n", "not treated as stable"),
            ("verified: [{by: 'human:a'}]\n", "verified event 1.at is missing"),
            ("generated: {}\n", "generated.by is missing"),
            ("sources: [{title: x}]\n", "source 1.resource is missing"),
        ):
            with self.subTest(frontmatter=frontmatter):
                valid, report = self.check(frontmatter)
                self.assertTrue(valid, report)
                self.assertIn(expected, report)

    def test_safety_rules_still_fail(self):
        for frontmatter in (
            "sources: [{resource: ../outside.md}]\n",
            "sources: [{resource: /../outside.md}]\n",
            "sources: [{resource: '%2e%2e/outside.md'}]\n",
            "sources: [{resource: 'C:/private.md'}]\n",
            "sources: [{resource: 'file:///private'}]\n",
            "sources: [{resource: 'token=abc'}]\n",
            "sources: [{resource: 'see the file in /home/me'}]\n",
            "generated: {by: 'password:hunter2'}\n",
            "generated: {by: 'mailto:a@example.com'}\n",
        ):
            with self.subTest(frontmatter=frontmatter):
                valid, report = self.check(frontmatter)
                self.assertFalse(valid, report)

    def test_non_concepts_and_dot_paths(self):
        root = self.bundle({
            "a.md": concept(body="[readme](README.md)\n"),
            "README.md": "# Readme\n",
            "notes.md": "---\ntitle: x\n---\n",
            ".obsidian/n.md": "no frontmatter\n",
        })
        report, valid = validate_canonical_profile(root)
        self.assertTrue(valid, report)
        self.assertIn("Concept files: 1", report)
        self.assertIn("WARNINGS (2)", report)
        self.assertNotIn(".obsidian", report)
        data, export_report, exported = build_canonical_graph(root)
        self.assertTrue(exported, export_report)
        self.assertNotIn(b"README.md\"", data)
        # Publication stays stricter than conformance.
        self.assertFalse(build_published_bundle(root)[2])

    def test_byte_order_mark_and_unclosed_block_still_fail(self):
        for content in ("\ufeff" + concept(), "---\ntype: Concept\n"):
            with self.subTest(content=content):
                root = self.bundle({"c.md": content})
                self.assertFalse(validate_canonical_profile(root)[1])


if __name__ == "__main__":
    unittest.main()


class RootIndexTests(OkfTestCase):
    def publish(self, frontmatter):
        root = self.bundle({
            "index.md": "---\n" + frontmatter + "---\n# Index\n",
            "c.md": concept(),
        })
        _, report, ok = build_published_bundle(root)
        return ok, report

    def test_supported_versions_and_root_metadata_publish_cleanly(self):
        for frontmatter in (
            "okf_version: '0.2'\n",
            "okf_version: '0.3'\n",
            "okf_version: '0.3'\ntitle: T\ndescription: D\nlicense: CC-BY-4.0\nx-acme-owner: a\n",
            "title: T\n",
        ):
            with self.subTest(frontmatter=frontmatter):
                ok, report = self.publish(frontmatter)
                self.assertTrue(ok, report)
                self.assertNotIn("root index", report)

    def test_unsupported_version_blocks_publication(self):
        for frontmatter in ("okf_version: '0.4'\n", "okf_version: '1.0'\n"):
            with self.subTest(frontmatter=frontmatter):
                ok, report = self.publish(frontmatter)
                self.assertFalse(ok, report)
                self.assertIn("okf_version must be the string", report)


class ReviewRegressionTests(OkfTestCase):
    def check(self, frontmatter):
        root = self.bundle({"c.md": concept(frontmatter)})
        report, ok = validate_canonical_provenance(root)
        return ok, report

    def test_unsafe_values_fail_even_where_an_entry_is_ignored_or_relaxed(self):
        for frontmatter in (
            "sources: ['C:\\Users\\a\\secret.txt']\n",
            "sources: ['\\\\server\\share\\x']\n",
            "sources: [{author: 'https://u:pw@host', title: x}]\n",
            "sources: [[token=abc]]\n",
            "verified: 'https://u:pw@host'\n",
            "sources: [{resource: 'docs/password%3Dhunter2'}]\n",
            "sources: [{resource: 'D:secret plan.xlsx'}]\n",
            "sources: [{resource: 'javascript:alert(1) x'}]\n",
            "sources: [{resource: 'mailto:a@example.com hi'}]\n",
            "generated: {by: 'jdbc:postgresql://admin:hunter2@db/x'}\n",
            "generated: {by: 'sftp:u:pw@host'}\n",
            "generated: {by: 'xx:C:/Users/a/key'}\n",
        ):
            with self.subTest(frontmatter=frontmatter):
                ok, report = self.check(frontmatter)
                self.assertFalse(ok, report)
                self.assertNotIn("hunter2", report)

    def test_drive_segments_and_oversized_paths_are_not_probed(self):
        for value in ("./C:/Windows/win.ini", "C%3A/Windows/win.ini", "/C:/Windows/win.ini"):
            self.assertIsNone(resolve(value, ""), value)
        self.assertIsNone(resolve("a/" * 4000, ""))
        _, report = self.check("resource: '/C:/Windows/win.ini'\n")
        self.assertIn("resource points outside the bundle or is unsafe", report)

    def test_unclosed_brackets_are_scanned_quickly(self):
        started = time.monotonic()
        reference_link_targets("[a\n" * 20000 + "[r]: x.md\n")
        self.assertLess(time.monotonic() - started, 3)

    def test_bad_yaml_tags_are_reported_not_raised(self):
        for value in ("!!int abc", "!!bool abc", "!!timestamp abc", "[" * 3000):
            with self.subTest(value=value[:20]):
                root = self.bundle({"c.md": concept("x: " + value + "\n")})
                validate_graph(root)
                _, ok = validate_canonical_profile(root)
                self.assertFalse(ok)
