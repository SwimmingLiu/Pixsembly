import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from skills.pixsembly.scripts.pixsembly.assets import AssetError, build_registry, import_image, validate_registry
from skills.pixsembly.scripts.pixsembly.transparency import analyze_edge_residue


class AssetsRegistryTests(unittest.TestCase):
    def test_registry_requires_the_same_visible_elements_as_design_and_page_spec(self) -> None:
        elements = ["hero", "logo"]
        registry = build_registry(
            project_id="project-1",
            design_element_ids=elements,
            page_element_ids=elements,
            assets=[{"element_id": "hero", "implementation": "generated_transparent_image"}, {"element_id": "logo", "implementation": "existing_image"}],
        )

        validate_registry(registry, elements, elements)
        with self.assertRaisesRegex(AssetError, "element"):
            validate_registry(registry, ["hero"], elements)

    def test_import_image_records_source_checksum_usage_and_transparency(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hero.png"
            Image.new("RGBA", (4, 3), (20, 30, 40, 128)).save(path)

            record = import_image(path, asset_id="hero", used_in=["home"], requirement_ids=["req.page.home"])

            self.assertEqual(record["asset_id"], "hero")
            self.assertEqual(record["width"], 4)
            self.assertEqual(record["height"], 3)
            self.assertTrue(record["has_alpha"])
            self.assertTrue(record["sha256"].startswith("sha256:"))
            self.assertEqual(record["used_in"], ["home"])
            self.assertTrue(record["checks"]["dimensions"])
            self.assertTrue(record["checks"]["path"])

    def test_confirmed_image_registry_requires_real_metadata_and_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "hero.png"
            Image.new("RGBA", (4, 3), (20, 30, 40, 128)).save(path)
            record = import_image(path, asset_id="hero", used_in=["home"], requirement_ids=["req.page.home"], source_kind="generated_transparent_image")
            record["implementation"] = "generated_transparent_image"
            registry = {"schema_version": "2.0", "project_id": "project-1", "revision": 1, "confirmed": True, "assets": [record]}
            validate_registry(registry, ["hero"], ["hero"], project_root=root)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(AssetError, "checksum"):
                validate_registry(registry, ["hero"], ["hero"], project_root=root)

    def test_confirmed_image_without_source_record_is_rejected(self) -> None:
        registry = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "confirmed": True,
            "assets": [{"element_id": "hero", "implementation": "existing_image"}],
        }
        with self.assertRaisesRegex(AssetError, "confirmed image fields"):
            validate_registry(registry, ["hero"], ["hero"])

    def test_dynamic_sequence_asset_has_runtime_states_and_no_external_references(self) -> None:
        registry = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "assets": [{
                "element_id": "hero",
                "implementation": "sequence",
                "asset_key": "hero-run",
                "asset_type": "sequence",
                "source_files": [{"path": "assets/hero-run.json", "sha256": "sha256:" + "a" * 64, "role": "manifest"}],
                "runtime": {"format": "png", "version": "browser", "entrypoint": "hero-run", "external_references": False},
                "states": [{
                    "state_id": "run",
                    "source_files": [{"path": "assets/hero-run-000.png", "sha256": "sha256:" + "b" * 64, "role": "frame"}],
                    "transparent_background": True,
                    "frame_count": 1,
                    "frame_rate": 12,
                    "loop": True,
                    "frame_size": {"width": 64, "height": 64},
                    "anchor": [32, 56],
                    "checks": {"dimensions": True, "alpha": True, "anchors": True, "edge_residue": True},
                }],
                "fallback_asset_key": "hero-static",
            }],
        }
        validate_registry(registry, ["hero"], ["hero"])
        registry["assets"][0]["runtime"]["external_references"] = True
        with self.assertRaisesRegex(AssetError, "external_references"):
            validate_registry(registry, ["hero"], ["hero"])

    def test_dynamic_sequence_requires_stable_frame_metadata(self) -> None:
        registry = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "assets": [{
                "element_id": "hero",
                "implementation": "sequence",
                "asset_key": "hero-run",
                "asset_type": "sequence",
                "source_files": [{"path": "assets/hero-run.json", "sha256": "sha256:" + "a" * 64}],
                "runtime": {"format": "png", "version": "browser", "entrypoint": "hero-run", "external_references": False},
                "states": [{
                    "state_id": "run",
                    "source_files": [{"path": "assets/hero-run-000.png", "sha256": "sha256:" + "b" * 64}],
                    "transparent_background": True,
                    "frame_count": 1,
                    "frame_rate": 12,
                    "loop": True,
                    "frame_size": {"width": 64, "height": 64},
                    "anchor": [32, 56],
                    "checks": {"dimensions": True, "alpha": True, "anchors": True, "edge_residue": True},
                }],
                "fallback_asset_key": "hero-static",
            }],
        }
        validate_registry(registry, ["hero"], ["hero"])
        registry["assets"][0]["states"][0].pop("anchor")
        with self.assertRaisesRegex(AssetError, "anchor"):
            validate_registry(registry, ["hero"], ["hero"])

    def test_dynamic_sequence_checks_real_frame_dimensions_and_alpha(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "assets" / "hero-run.json"
            frame = root / "assets" / "hero-run-000.png"
            manifest.parent.mkdir(parents=True, exist_ok=True)
            manifest.write_bytes(b"manifest")
            image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            pixels = image.load()
            for y in range(16, 48):
                for x in range(16, 48):
                    pixels[x, y] = (20, 30, 40, 255)
            image.save(frame)
            residue = analyze_edge_residue(image)
            residue["evidence_sha256"] = "sha256:" + hashlib.sha256(
                json.dumps({key: value for key, value in residue.items() if key != "evidence_sha256"}, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            registry = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "revision": 1,
                "assets": [{
                    "element_id": "hero",
                    "implementation": "sequence",
                    "asset_key": "hero-run",
                    "asset_type": "sequence",
                    "source_files": [{"path": "assets/hero-run.json", "sha256": "sha256:" + hashlib.sha256(manifest.read_bytes()).hexdigest()}],
                    "runtime": {"format": "png", "version": "browser", "entrypoint": "hero-run", "external_references": False},
                    "states": [{
                        "state_id": "run",
                        "source_files": [{"path": "assets/hero-run-000.png", "sha256": "sha256:" + hashlib.sha256(frame.read_bytes()).hexdigest()}],
                        "transparent_background": True,
                        "frame_count": 1,
                        "frame_rate": 12,
                        "loop": True,
                        "frame_size": {"width": 64, "height": 64},
                        "anchor": [32, 56],
                        "checks": {"dimensions": True, "alpha": True, "anchors": True, "edge_residue": {"frames": [residue]}},
                    }],
                    "fallback_asset_key": "hero-static",
                }],
            }
            validate_registry(registry, ["hero"], ["hero"], project_root=root)
            Image.new("RGB", (64, 64), (20, 30, 40)).save(frame)
            registry["assets"][0]["states"][0]["source_files"][0]["sha256"] = "sha256:" + hashlib.sha256(frame.read_bytes()).hexdigest()
            with self.assertRaisesRegex(AssetError, "transparent channel"):
                validate_registry(registry, ["hero"], ["hero"], project_root=root)

    def test_state_images_frame_count_must_match_registered_files(self) -> None:
        registry = {
            "schema_version": "2.0",
            "project_id": "project-1",
            "revision": 1,
            "assets": [{
                "element_id": "hero",
                "implementation": "state_images",
                "asset_key": "hero-states",
                "asset_type": "state_images",
                "source_files": [{"path": "assets/hero.json", "sha256": "sha256:" + "a" * 64}],
                "runtime": {"format": "png", "version": "browser", "entrypoint": "hero", "external_references": False},
                "states": [{
                    "state_id": "idle",
                    "source_files": [{"path": "assets/idle.png", "sha256": "sha256:" + "b" * 64}],
                    "transparent_background": True,
                    "frame_count": 2,
                    "frame_rate": 12,
                    "loop": True,
                    "frame_size": {"width": 64, "height": 64},
                    "anchor": [32, 56],
                    "checks": {"dimensions": True, "alpha": True, "anchors": True, "edge_residue": True},
                }],
                "fallback_asset_key": "hero-static",
            }],
        }
        with self.assertRaisesRegex(AssetError, "frame_count"):
            validate_registry(registry, ["hero"], ["hero"])

    def test_edge_residue_cannot_be_declared_without_matching_pixels(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frame = root / "assets" / "hero.png"
            frame.parent.mkdir(parents=True, exist_ok=True)
            manifest = root / "assets" / "manifest.json"
            manifest.write_bytes(b"manifest")
            image = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
            image.putpixel((0, 0), (0, 0, 0, 255))
            image.save(frame)
            declared = analyze_edge_residue(Image.new("RGBA", (8, 8), (0, 0, 0, 0)))
            declared["evidence_sha256"] = "sha256:" + hashlib.sha256(
                json.dumps(declared, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            registry = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "revision": 1,
                "assets": [{
                    "element_id": "hero",
                    "implementation": "sequence",
                    "asset_key": "hero-run",
                    "asset_type": "sequence",
                    "source_files": [{"path": "assets/manifest.json", "sha256": "sha256:" + hashlib.sha256(manifest.read_bytes()).hexdigest()}],
                    "runtime": {"format": "png", "version": "browser", "entrypoint": "hero", "external_references": False},
                    "states": [{
                        "state_id": "run",
                        "source_files": [{"path": "assets/hero.png", "sha256": "sha256:" + hashlib.sha256(frame.read_bytes()).hexdigest()}],
                        "transparent_background": True,
                        "frame_count": 1,
                        "frame_rate": 12,
                        "loop": True,
                        "frame_size": {"width": 8, "height": 8},
                        "anchor": [4, 7],
                        "checks": {"dimensions": True, "alpha": True, "anchors": True, "edge_residue": {"frames": [declared]}},
                    }],
                    "fallback_asset_key": "hero-static",
                }],
            }
            with self.assertRaisesRegex(AssetError, "edge_residue"):
                validate_registry(registry, ["hero"], ["hero"], project_root=root)


if __name__ == "__main__":
    unittest.main()
