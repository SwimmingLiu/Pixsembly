import os
import tempfile
import unittest
from pathlib import Path

from skills.pixsembly.scripts.pixsembly.write_plan import create_write_plan
from skills.pixsembly.scripts.pixsembly.scope import ScopeError, build_authorization
from skills.pixsembly.scripts.pixsembly.state import init_project


class SecurityRegressionTests(unittest.TestCase):
    def test_symlink_target_is_rejected_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            pages = root / "pages.json"
            pages.write_text("{}", encoding="utf-8")
            descriptor = root / "input.json"
            descriptor.write_text('{"project_id":"project-1","inputs":[{"path":"product.md","kind":"product"}]}', encoding="utf-8")
            init_project(root, descriptor)
            build_authorization(root, pages, commands=[], allowed_write_paths=["src"], allowed_create_paths=["src"], isolation={"runtime": "docker", "image": "runner@sha256:" + "a" * 64}, network={"mode": "none", "destinations": []}, env_names=[], secret_names=[], assurance="declared_user_response")
            (root / "outside").write_text("outside", encoding="utf-8")
            (root / "src").mkdir()
            os.symlink(root / "outside", root / "src/App.tsx")
            with self.assertRaises(Exception):
                create_write_plan(root, {"src/App.tsx": "new"})


if __name__ == "__main__":
    unittest.main()
