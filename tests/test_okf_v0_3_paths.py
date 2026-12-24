"""OKF v0.3 path resolution, lifecycle and graph edges (ADR-057)."""
import json
import unittest

from kb_bootstrap.canonical_graph_export import build_canonical_graph
from kb_bootstrap.canonical_provenance import validate_canonical_provenance
from kb_bootstrap.graph_linter import analyze_graph, validate as validate_graph
from kb_bootstrap.okf_paths import reference_link_targets, resolve
from tests.test_okf_v0_3 import OkfTestCase, concept


class ResolutionTests(OkfTestCase):
    def test_resolve(self):
        for value, source_dir, expected in (
            ("b.md", "x", "x/b.md"),
            ("/b.md", "x", "b.md"),
            ("../b.md", "x", "b.md"),
            ("my%20b.md", "", "my b.md"),
            ("../../b.md", "x", None),
            ("%2e%2e/b.md", "x", None),
            ("a%2fb.md", "", None),
        ):
            with self.subTest(value=value):
                self.assertEqual(resolve(value, source_dir), expected)

    def report(self, files):
        report, valid = validate_canonical_provenance(self.bundle(files))
        self.assertTrue(valid, report)
        return report

    def test_bare_root_path_is_a_reported_fallback(self):
        files = {
            "refs/s.md": concept(),
            "x/c.md": concept("sources: [{resource: refs/s.md}]\n"),
        }
        self.assertIn("resolves only from the bundle root (v0.2 fallback)", self.report(files))
        files["index.md"] = '---\nokf_version: "0.3"\n---\n# Index\n'
        report = self.report(files)
        self.assertIn("resolves only from the bundle root; write", report)
        self.assertNotIn("fallback", report)

    def test_resolving_forms_are_silent_and_missing_targets_warn(self):
        files = {
            "refs/s.md": concept(),
            "x/c.md": concept("sources: [{resource: ../refs/s.md}, {resource: /refs/s.md}]\n"),
        }
        self.assertNotIn("WARNINGS", self.report(files))
        report = self.report({"c.md": concept("computation: nope.sql\n")})
        self.assertIn("computation does not resolve", report)
        self.assertNotIn("nope.sql", report)

    def test_superseded_by(self):
        files = {"new.md": concept(), "old.md": concept("status: deprecated\nsuperseded_by: new.md\n")}
        self.assertNotIn("WARNINGS", self.report(files))
        files["old.md"] = concept("superseded_by: new.md\n")
        self.assertIn("without status: deprecated", self.report(files))


class GraphTests(OkfTestCase):
    def test_path_fields_and_reference_links_are_edges(self):
        root = self.bundle({
            "a.md": concept("superseded_by: b.md\n", "[see][r] and [my c](my%20c.md)\n\n[r]: d.md#part\n"),
            "b.md": concept(),
            "my c.md": concept(),
            "d.md": concept(),
        })
        expected = {("a.md", "b.md"), ("a.md", "my c.md"), ("a.md", "d.md")}
        self.assertEqual(set(analyze_graph(root)[0].edges()), expected)
        data, report, valid = build_canonical_graph(root)
        self.assertTrue(valid, report)
        artifact = json.loads(data)
        self.assertEqual(artifact["version"], 2)
        self.assertEqual(artifact["profile"], "kb-bootstrap.okf-v0.3-minimal")
        self.assertEqual({(e["source"], e["target"]) for e in artifact["edges"]}, expected)

    def test_broken_reference_link_is_dead_and_unused_definition_is_not_a_link(self):
        broken = self.bundle({"a.md": concept(body="[x][r]\n\n[r]: nope.md\n")})
        self.assertFalse(validate_graph(broken)[1])
        unused = self.bundle({"a.md": concept(body="text[^n]\n\n[r]: nope.md\n[^n]: note.md\n")})
        self.assertTrue(validate_graph(unused)[1])
        self.assertEqual(reference_link_targets("`[r]` code\n\n[r]: nope.md\n"), [])


if __name__ == "__main__":
    unittest.main()
