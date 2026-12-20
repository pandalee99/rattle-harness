"""Check the guides in a checkout or under an installed share/doc/rattle-test."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DOCS = Path(os.environ.get("RATTLE_DOCS", ROOT)).resolve()
sys.path.insert(0, str(ROOT / "host"))
import cli  # noqa: E402
import common  # noqa: E402
import reports  # noqa: E402


def guides():
    for name in (
        "README.md",
        "README.zh-CN.md",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "SECURITY.md",
        "CHANGELOG.md",
    ):
        yield DOCS / name
    yield from sorted((DOCS / "docs").rglob("*.md"))
    yield DOCS / "examples/ci/README.md"
    yield DOCS / "guard/README.md"


def destinations(text):
    text = re.sub(r"~~~.*?~~~|```.*?```", "", text, flags=re.S)
    yield from re.findall(r"\[[^]\n]*\]\(([^)\n]+)\)", text)
    yield from re.findall(r' (?:src|href)="([^"]+)"', text)
    refs = dict(re.findall(r"^\[([^]]+)\]:\s*(\S+)", text, re.M))
    for name in re.findall(r"\[[^]\n]+\]\[([^]\n]+)\]", text):
        yield refs[name]


def diagram(name):
    return ET.parse(DOCS / "docs/assets" / name).getroot()


class Guides(unittest.TestCase):
    def test_standalone_and_staged_antt_projects_have_identical_trust_settings(self):
        directory = ROOT / "verification"
        direct = json.loads((directory / "antt-project.json").read_text())
        staged = json.loads((directory / "bazel-project.json").read_text())
        self.assertEqual(set(direct["mounts"]), {"std", "native"})
        direct["mounts"] = {
            name: path.replace("../../rattle/", "../") for name, path in direct["mounts"].items()
        }
        self.assertEqual(direct, staged)
        self.assertTrue((directory / "src/Lib.antt").samefile(ROOT / "policy/specs/Schedule.antt"))

    def test_every_relative_link_resolves_inside_the_release(self):
        for source in guides():
            for href in destinations(source.read_text()):
                link = urlsplit(href)
                if link.scheme or link.netloc:
                    continue
                with self.subTest(file=source.name, link=href):
                    target = (source.parent / unquote(link.path)).resolve() if link.path else source
                    self.assertTrue(target.is_relative_to(DOCS) and target.exists(), str(target))
                    if match := re.fullmatch("L([0-9]+)", link.fragment):
                        self.assertIn(int(match[1]), range(1, len(target.read_text().splitlines()) + 1))
                    elif link.fragment:
                        headings = re.findall(r"^#+ +(.+)$", target.read_text(), re.M)
                        self.assertIn(link.fragment, {h.lower().replace(" ", "-") for h in headings})

    def test_language_menu_and_first_commands_work_from_any_guide(self):
        pages = {DOCS / "README.md", DOCS / "README.zh-CN.md"}
        pages.update((DOCS / "docs/i18n").glob("README.*.md"))
        self.assertGreaterEqual(len(pages), 8)
        for page in pages:
            with self.subTest(file=page.name):
                text = page.read_text()
                linked = {(page.parent / url).resolve() for url in destinations(text) if "README" in url}
                self.assertLessEqual(pages - {page}, linked)
                self.assertIn("python3 host/rattle-test show examples/reports/failures.json", text)
                self.assertIn('rattle-test list "$target"', text)
                self.assertIn("rattle-test verify //examples/ledger:ledger", text)

    def test_shard_diagram_matches_the_compiler_ids(self):
        tree = diagram("shards.svg")
        cases = json.loads((DOCS / "examples/reports/ledger.json").read_bytes())["tests"]
        for index in range(2):
            expected = [t["id"][-4:] for t in cases if int(t["id"], 16) % 2 == index]
            self.assertCountEqual(expected, [e.text for e in tree.find(f".//*[@id='ids-{index}']")])
            self.assertEqual(len(expected), len(tree.find(f".//*[@id='shard-{index}']")))
        ignored = [t["id"][-4:] for t in cases if t["ignored"]]
        self.assertEqual(ignored, [tree.find(".//*[@id='ignored']").text])
        for state in ("passed", "ignored"):
            self.assertIn(f"{sum(t['status'] == state for t in cases)} {state}", tree.itertext())

    def test_bars_are_proportional_to_the_published_medians(self):
        svg = diagram("benchmarks.svg")
        text = set(svg.itertext())
        results = (DOCS / "docs/results.md").read_text()
        rows = [r.split("|") for r in results.splitlines() if r.startswith("| tiny × ")]
        bars = svg.find(".//*[@id='ratios']")
        self.assertEqual(len(bars), 3)
        scales = []
        for bar, row in zip(bars, rows[:3], strict=True):
            cases = row[1].split()[-1]
            baseline, harness = float(row[4]), float(row[6])
            ratio = harness / baseline
            self.assertTrue({cases, f"{baseline:.3f} s", f"{harness:.3f} s", f"{ratio:.2f}×"} <= text)
            scales.append(float(bar.get("width")) / ratio)
        self.assertLess(max(scales) - min(scales), 0.05)

    def test_shell_examples_parse(self):
        checked = 0
        for source in guides():
            for snippet in re.findall(r"^```(?:bash|sh)\n(.*?)^```", source.read_text(), re.M | re.S):
                checked += 1
                with self.subTest(path=source.name, snippet=snippet[:64]):
                    subprocess.run(["bash", "-n"], text=True, input=snippet, check=True)
        self.assertGreater(checked, 24)

    def test_each_long_option_appears_in_both_references(self):
        parser = cli.make_parser()
        commands = next(
            action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
        )
        flags = {
            flag
            for command in [parser, *commands.choices.values()]
            for action in command._actions
            for flag in action.option_strings
            if flag.startswith("--")
        }
        for language in ("cli.md", "cli.zh-CN.md"):
            text = (DOCS / "docs" / language).read_text()
            with self.subTest(language=language):
                for subcommand in commands.choices:
                    self.assertIn(f"rattle-test {subcommand} ", text)
                self.assertEqual(flags - set(re.findall(r"--[a-z][a-z-]*", text)), set())

    def test_schema_matches_the_host_vocabulary(self):
        schema = json.loads((DOCS / "docs/report.schema.json").read_text())
        props = schema["properties"]
        self.assertLessEqual(set(common.COUNTERS), set(props["summary"]["required"]))
        self.assertEqual(
            set(reports.EXPLANATIONS) | {"passed", "dispatch_io", "unclassified"},
            set(schema["$defs"]["outcome"]["enum"]),
        )
        self.assertEqual(
            set(props["command"]["enum"]), {"targets", "list", "run", "verify", "rerun", "merge"}
        )
        self.assertEqual(set(props["exit_code"]["enum"]), {0, 1, 2, 3, 4, 5, 6, 129, 130, 143})

    def test_binary_release_references_current_version(self):
        for name in ("README.md", "README.zh-CN.md", "docs/installation.md", "docs/installation.zh-CN.md"):
            self.assertIn(f"rattle-test-{common.VERSION}-linux-x86_64.tar.gz", (DOCS / name).read_text())
        for name in ("docs/installation.md", "docs/installation.zh-CN.md"):
            self.assertIn(f"rattle-report-{common.VERSION}.pyz", (DOCS / name).read_text())


if __name__ == "__main__":
    unittest.main()
