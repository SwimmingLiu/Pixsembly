import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.pixsembly_contracts import (
    atomic_write_json,
    invalidate_downstream,
    read_json,
    sha256_file,
    transition_manifest,
    validate_manifest,
)


def manifest(stage="design", status="not_started", revision=0):
    return {
        "schema_version": "1.0",
        "stage": stage,
        "status": status,
        "mode": "interactive",
        "revision": revision,
        "inputs": [],
        "outputs": [],
        "approval": {"required": False, "status": "not_required", "approved_by": None},
        "errors": [],
        "created_by": "test",
    }


class ContractTests(unittest.TestCase):
    def test_background_contract_is_a_closed_public_versioned_schema(self):
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/background-contract.schema.json").read_text())
        self.assertEqual(schema["properties"]["schema_version"], {"const": "1.0"})
        self.assertIs(schema["additionalProperties"], False)
        self.assertIn("prompt_checksum", schema["required"])
        self.assertIn("reference_checksum", schema["required"])

    def test_manifest_requires_every_public_field(self):
        for field in manifest():
            with self.subTest(field=field):
                value = manifest()
                del value[field]
                with self.assertRaises(ValueError):
                    validate_manifest(value)

    def test_manifest_rejects_unknown_status_and_mode(self):
        for field, value in (("status", "paused"), ("mode", "batch")):
            with self.subTest(field=field):
                candidate = manifest()
                candidate[field] = value
                with self.assertRaises(ValueError):
                    validate_manifest(candidate)

    def test_manifest_rejects_wrong_container_and_revision_types(self):
        invalid_values = {
            "revision": [True, -1, "1"],
            "inputs": [{}, None],
            "outputs": [{}, None],
            "errors": [{}, None],
            "approval": [None, [], "pending"],
        }
        for field, values in invalid_values.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    candidate = manifest()
                    candidate[field] = value
                    with self.assertRaises(ValueError):
                        validate_manifest(candidate)

    def test_approval_has_required_shape_and_consistent_status(self):
        invalid_approvals = [
            {},
            {"required": True, "status": "pending", "approved_by": "user"},
            {"required": False, "status": "approved", "approved_by": "user"},
            {"required": True, "status": "unknown", "approved_by": None},
        ]
        for approval in invalid_approvals:
            with self.subTest(approval=approval):
                candidate = manifest()
                candidate["approval"] = approval
                with self.assertRaises(ValueError):
                    validate_manifest(candidate)

    def test_automatic_approved_manifest_requires_automation_approver(self):
        candidate = manifest()
        candidate["mode"] = "automatic"
        candidate["approval"] = {"required": True, "status": "approved", "approved_by": "user"}
        with self.assertRaises(ValueError):
            validate_manifest(candidate)

        candidate["approval"]["approved_by"] = "automation"
        validate_manifest(candidate)

    def test_every_automatic_manifest_requires_automation_approver(self):
        for required, status in ((False, "not_required"), (True, "pending")):
            with self.subTest(status=status):
                candidate = manifest()
                candidate["mode"] = "automatic"
                candidate["approval"] = {
                    "required": required,
                    "status": status,
                    "approved_by": None,
                }
                with self.assertRaises(ValueError):
                    validate_manifest(candidate)
                candidate["approval"]["approved_by"] = "automation"
                validate_manifest(candidate)

    def test_transition_returns_a_new_incremented_manifest(self):
        original = manifest()
        transitioned = transition_manifest(original, "running")
        self.assertEqual(transitioned["status"], "running")
        self.assertEqual(transitioned["revision"], 1)
        self.assertEqual(original["status"], "not_started")

    def test_atomic_json_round_trip_and_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "value.json"
            atomic_write_json(path, {"b": 2, "a": 1})
            expected = '{\n  "a": 1,\n  "b": 2\n}\n'
            self.assertEqual(path.read_text(encoding="utf-8"), expected)
            self.assertEqual(read_json(path), {"a": 1, "b": 2})
            self.assertEqual(sha256_file(path), hashlib.sha256(expected.encode()).hexdigest())
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_invalidation_updates_only_downstream_manifests_in_order(self):
        stages = ["design", "assets", "ui-ir", "frontend", "verification"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            before = {}
            for stage in stages:
                stage_dir = root / ".pixsembly" / stage
                atomic_write_json(stage_dir / "manifest.json", manifest(stage, "completed", 4))
                artifact = stage_dir / "artifact.txt"
                artifact.write_text(stage, encoding="utf-8")
                before[artifact] = artifact.read_bytes()

            changed = invalidate_downstream(root, "design")

            expected = [root / ".pixsembly" / stage / "manifest.json" for stage in stages[1:]]
            self.assertEqual(changed, expected)
            self.assertEqual(read_json(root / ".pixsembly/design/manifest.json")["status"], "completed")
            for path in expected:
                value = read_json(path)
                self.assertEqual(value["status"], "stale")
                self.assertEqual(value["revision"], 5)
            for artifact, contents in before.items():
                self.assertEqual(artifact.read_bytes(), contents)


if __name__ == "__main__":
    unittest.main()
