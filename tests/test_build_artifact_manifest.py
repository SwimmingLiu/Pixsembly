import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.build_artifact_manifest import (
    BuildArtifactError,
    build_artifact_manifest,
    compare_build_to_browser,
    verify_artifact_manifest,
)
from skills.pixsembly.scripts.pixsembly.contracts import sha256_file


class BuildArtifactManifestTests(unittest.TestCase):
    def test_build_manifest_records_served_urls_and_rechecks_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "dist/app.js"
            file.parent.mkdir(parents=True)
            file.write_text("console.log('ok')", encoding="utf-8")
            frontend = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "status": "passed",
                "files": [{"path": "dist/app.js", "sha256": sha256_file(file), "requirement_ids": ["req.home"]}],
                "artifact_closures": {"home": ["dist/app.js"]},
            }
            manifest = build_artifact_manifest(root, frontend, page_id="home", revision=1)
            self.assertEqual(manifest["files"][0]["url"], "/dist/app.js")
            self.assertEqual(verify_artifact_manifest(root, manifest)["manifest_sha256"], manifest["manifest_sha256"])
            file.write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(BuildArtifactError, "changed"):
                verify_artifact_manifest(root, manifest)

    def test_build_browser_compare_rejects_same_bytes_from_another_origin(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "app.js"
            file.write_text("app", encoding="utf-8")
            frontend = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "status": "passed",
                "files": [{"path": "app.js", "sha256": sha256_file(file), "requirement_ids": ["req.home"]}],
            }
            manifest = build_artifact_manifest(root, frontend, page_id=None)
            with self.assertRaisesRegex(BuildArtifactError, "differ"):
                compare_build_to_browser(
                    manifest,
                    [{"url": "https://untrusted.example/app.js", "sha256": sha256_file(file), "content_type": "text/javascript", "size": 3}],
                    allowed_origins=["https://app.example"],
                )

    def test_manifest_does_not_silently_drop_an_unpublished_closure_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "app.js"
            file.write_text("app", encoding="utf-8")
            frontend = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "status": "passed",
                "files": [{"path": "app.js", "sha256": sha256_file(file), "requirement_ids": ["req.home"]}],
                "artifact_closures": {"home": ["app.js", "missing.js"]},
            }
            with self.assertRaisesRegex(BuildArtifactError, "unknown files"):
                build_artifact_manifest(root, frontend, page_id="home")


if __name__ == "__main__":
    unittest.main()
