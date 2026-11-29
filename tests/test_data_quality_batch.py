"""Synthetic batch inspection tests using temporary copies and a read-only reader."""

import csv
import hashlib
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from sqlalchemy.exc import OperationalError

from backend.data_quality_batch import inspect_quality_batch
from scripts.generate_orders import generate_batch


class QualityBatchTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("backend.data_quality_batch.INCOMING", self.root))
        generate_batch("sample", date(2017, 9, 1), 42, 3, self.root)
        self.batch = self.root / "sample"

    def edit_csv(self, name, edit):
        path = self.batch / name
        with path.open(newline="") as source:
            rows = list(csv.reader(source))
        edit(rows)
        with path.open("w", newline="") as target:
            csv.writer(target).writerows(rows)
        manifest_path = self.batch / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["sha256"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))

    def test_valid_and_reader_identity(self):
        from backend.data_quality_tools import _engine
        engine = _engine()
        try:
            self.assertEqual(engine.url.username, "data_quality_reader")
        finally:
            engine.dispose()
        result = inspect_quality_batch("sample")
        self.assertEqual((result["status"], result["findings"][0]["outcome"]), ("complete", "pass"))
        self.assertEqual(result, inspect_quality_batch("sample"))

    def test_invalid_csv_cases(self):
        cases = [
            ("raw_items.csv", lambda rows: [row.pop() for row in rows], "sku"),
            ("raw_orders.csv", lambda rows: rows[1].__setitem__(4, "12x"), "subtotal"),
            ("raw_orders.csv", lambda rows: rows[2].__setitem__(0, rows[1][0]), "id"),
            ("raw_items.csv", lambda rows: rows[1].__setitem__(2, "unknown-sku"), "sku"),
            ("raw_orders.csv", lambda rows: rows[1].__setitem__(6, "999"), "order_total"),
        ]
        for name, edit, field in cases:
            with self.subTest(field=field):
                original = (self.batch / name).read_bytes()
                original_manifest = (self.batch / "manifest.json").read_bytes()
                self.edit_csv(name, edit)
                result = inspect_quality_batch("sample")
                self.assertEqual((result["status"], result["overall_assessment"]), ("partial", "issues_found"))
                self.assertIsNone(result["findings"][0]["affected_count"])
                self.assertEqual(result["findings"][0]["examples"][0]["field"], field)
                (self.batch / name).write_bytes(original)
                (self.batch / "manifest.json").write_bytes(original_manifest)

    def test_paths_sizes_missing_and_manifest(self):
        for name in ("../sample", "/tmp/sample", "a/b"):
            with self.assertRaises(ValueError):
                inspect_quality_batch(name)
        self.assertEqual(inspect_quality_batch("absent")["status"], "error")
        (self.batch / "raw_items.csv").unlink()
        self.assertEqual(inspect_quality_batch("sample")["status"], "error")
        (self.batch / "raw_items.csv").symlink_to(self.batch / "raw_orders.csv")
        self.assertEqual(inspect_quality_batch("sample")["status"], "error")
        (self.batch / "raw_items.csv").unlink()
        (self.batch / "raw_items.csv").write_bytes(b"x" * 20)
        with patch("backend.data_quality_batch.MAX_FILE_BYTES", 10):
            self.assertEqual(inspect_quality_batch("sample")["status"], "error")
        (self.batch / "manifest.json").write_text("{")
        result = inspect_quality_batch("sample")
        self.assertEqual(result["findings"][0]["examples"][0]["reason"], "invalid manifest JSON")

    def test_unavailable_and_unexpected_errors_are_safe(self):
        for error in (OperationalError("statement", {}, Exception("secret")), RuntimeError("secret")):
            with patch("backend.data_quality_batch._engine", side_effect=error):
                result = inspect_quality_batch("sample")
            self.assertEqual(result["status"], "error")
            self.assertNotIn("secret", str(result))

    def test_batch_directory_symlink_and_total_limit(self):
        (self.root / "linked").symlink_to(self.batch, target_is_directory=True)
        self.assertEqual(inspect_quality_batch("linked")["status"], "error")
        with patch("backend.data_quality_batch.MAX_TOTAL_BYTES", 1):
            result = inspect_quality_batch("sample")
        self.assertEqual(result["status"], "error")
