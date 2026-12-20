"""Faults in the machine-readable portion of the upstream kernel's listing.

The checked-in source defines the required law and contract names. The
end-to-end release check uses the actual compiler output and both kernels.
"""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import recheck  # noqa: E402


class CacheReview(unittest.TestCase):
    def setUp(self):
        summaries = (
            '"objects": 42 modules checked; not checked: 0 files with statements alone, '
            "1 second file with the same items; not read: 0 other files"
        )
        self.inputs = ["objects"]
        self.log = "\n".join(
            [
                "kernel: new",
                summaries,
                "kernel: proved",
                summaries,
                "checked: 101 items",
                "native extensions enabled: nat, char, string; items that took an answer from native code: 37",
                *(
                    f'-- content hash of the statement of "{name}": {"a" * 64}; 0 level parameters\n'
                    "-- it rests on 1 other item; items that took an answer from native code: 0; axioms: none"
                    for name in recheck.CLAIMS
                ),
                "passed",
            ]
        )

    def test_all_policy_functions_and_public_laws_are_selected(self):
        functions = (ROOT / "policy/src/lib.rt").read_text()
        declared = set(re.findall(r"^pub fn (\w+)", functions, re.M))
        self.assertEqual(declared, set(recheck.DECISIONS.split()))
        proofs = (ROOT / "policy/proofs/Lib.antt").read_text()
        laws = set(re.findall(r"^pub ([\w-]+) :$", proofs, re.M))
        self.assertEqual(laws, set(recheck.LAWS.split()))
        self.assertEqual(len(recheck.CLAIMS), len(set(recheck.CLAIMS)))

    def test_every_total_catalog_check_and_selected_claim_is_pinned(self):
        catalog = ROOT / "catalog/src"
        claims = set()
        for path in catalog.glob("*.rt"):
            prefix = "" if path.stem == "lib" else path.stem + "-"
            for fn in re.findall(r"^#\[total\]\s+(?:pub )?fn (\w+)", path.read_text(), re.M):
                claims.add(f"Rattle-catalog-crate-theorems.{prefix}{fn}")
        self.assertTrue(claims)
        self.assertLessEqual(claims, set(recheck.CLAIMS))
        baseline = json.loads((ROOT / "verification/engine-statements.json").read_bytes())
        self.assertEqual(set(baseline["statements"]), set(recheck.CLAIMS))
        self.assertEqual(baseline["native_extensions"], recheck.EXTENSIONS)
        for digest in [baseline["content_sha256"], *baseline["statements"].values()]:
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_declared_and_used_axioms_are_distinct(self):
        report = recheck.reconcile(self.log, self.inputs)
        self.assertEqual(report["allowed_declarations"], ["Prim.Axiom.lem", "Prim.Axiom.ac"])
        self.assertEqual(report["axioms_used_by_selected_claims"], [])
        self.assertEqual(report["modules"], 42)
        self.assertEqual(report["duplicates"], 1)
        self.assertEqual(report["native_items"], 37)
        for name in (*report["allowed_declarations"], "Unreviewed"):
            with self.assertRaises(recheck.Problem):
                recheck.reconcile(self.log.replace("axioms: none", "axioms: " + name, 1), self.inputs)

    def test_partial_or_ambiguous_kernel_output(self):
        lines = self.log.splitlines()
        lines[2], lines[3] = lines[3], lines[2]
        with self.assertRaises(recheck.Problem):
            recheck.reconcile("\n".join(lines), self.inputs)
        for old, new in (
            ("kernel: proved", "kernel: new"),
            ("nat, char, string", "nat, char, string, list"),
            ("nat, char, string", "none"),
            ("native code: 37", "native code: 102"),
            ("native extensions enabled:", "missing extensions:"),
            ("kernel: proved\n", ""),
            ("checked: 101 items", "checked: 101 items\nkernel: proved"),
            ("42 modules", "41 modules"),
            ("0 files with statements alone", "1 file with statements alone"),
            ('"objects"', '"other"'),
            ("passed", "unverified"),
            ("passed", "passed\nmore"),
            ("passed", "-- it rests on unknown; axioms: unknown\npassed"),
            ("checked: 101 items", "checked: 0 items"),
            ("accepted-signal", "accepted-signal-other"),
            ("accepted-signal", "accepted-only-after-pass"),
        ):
            with self.subTest(corruption=new), self.assertRaises(recheck.Problem):
                recheck.reconcile(self.log.replace(old, new, 1), self.inputs)


if __name__ == "__main__":
    unittest.main()
