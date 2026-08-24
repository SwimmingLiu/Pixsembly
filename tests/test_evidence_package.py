import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.evidence_package import EvidencePackageError, assemble_evidence_package, load_evidence_package
from skills.pixsembly.scripts.pixsembly.contracts import canonical_json


def _write_package(root: Path, execution_id: str = "exec-evidence", run_id: str = "run-evidence") -> None:
    (root / "request.json").write_text(json.dumps({"execution_id": execution_id, "run_id": run_id}), encoding="utf-8")
    files = []
    for path in sorted(root.iterdir()):
        if path.name == "checksums.json":
            continue
        mode = stat.S_IMODE(path.stat().st_mode)
        data = path.read_bytes()
        files.append({"path": path.name, "size": len(data), "mode": mode, "sha256": "sha256:" + hashlib.sha256(data).hexdigest()})
    body = {"schema_version": "1.0", "kind": "evidence_package_checksums", "execution_id": execution_id, "run_id": run_id, "files": files}
    checksums = {**body, "manifest_sha256": "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()}
    (root / "checksums.json").write_text(json.dumps(checksums, sort_keys=True), encoding="utf-8")


class EvidencePackageTests(unittest.TestCase):
    def test_assembler_copies_protected_files_before_indexing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.json"
            source.write_text("{}", encoding="utf-8")
            package = root / "package"
            result = assemble_evidence_package(
                package,
                {"request.json": source},
                execution_id="exec-evidence",
                run_id="run-evidence",
            )
            self.assertEqual(result["files"][0]["path"], "request.json")
            self.assertEqual((package / "request.json").read_text(encoding="utf-8"), "{}")

    def test_loader_recomputes_every_file_and_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_package(root)
            result = load_evidence_package(root, execution_id="exec-evidence", run_id="run-evidence")
            self.assertEqual(result["execution_id"], "exec-evidence")
            self.assertEqual(len(result["files"]), 1)
            (root / "request.json").write_text("tampered", encoding="utf-8")
            with self.assertRaisesRegex(EvidencePackageError, "file changed"):
                load_evidence_package(root, execution_id="exec-evidence", run_id="run-evidence")

    def test_loader_rejects_extra_files_and_symbolic_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_package(root)
            (root / "extra.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(EvidencePackageError, "file list"):
                load_evidence_package(root, execution_id="exec-evidence", run_id="run-evidence")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_package(root)
            link = root / "link.json"
            link.symlink_to(root / "request.json")
            with self.assertRaisesRegex(EvidencePackageError, "unsafe"):
                load_evidence_package(root, execution_id="exec-evidence", run_id="run-evidence")

    def test_package_rejects_a_symbolic_parent_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_parent = root / "real"
            real_parent.mkdir()
            link_parent = root / "linked"
            link_parent.symlink_to(real_parent, target_is_directory=True)
            package = link_parent / "package"
            package.mkdir()
            (package / "request.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(EvidencePackageError, "symbolic"):
                load_evidence_package(package, execution_id="exec-evidence", run_id="run-evidence")


if __name__ == "__main__":
    unittest.main()
