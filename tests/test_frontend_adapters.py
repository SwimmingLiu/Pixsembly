import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills.pixsembly.scripts.pixsembly.frontend import FrontendError, detect_stack, probe_capabilities, select_adapter
from skills.pixsembly.scripts.pixsembly.react_adapter import ReactAdapter
from skills.pixsembly.scripts.pixsembly.static_html_adapter import StaticHtmlAdapter
from skills.pixsembly.scripts.pixsembly.vue_adapter import VueAdapter
from skills.pixsembly.scripts.pixsembly.state import init_project
from skills.pixsembly.scripts.pixsembly.contracts import canonical_json, sha256_file
from skills.pixsembly.scripts.pixsembly.scope import build_authorization
from skills.pixsembly.scripts.pixsembly.confirmations import confirm_project, create_confirmation_request


def write_react_project(root: Path) -> None:
    (root / "package.json").write_text(
        json.dumps(
            {
                "engines": {"node": ">=24 <25"},
                "packageManager": "npm@11.0.0",
                "dependencies": {"react": "19.1.0", "react-dom": "19.1.0", "react-router-dom": "7.6.0"},
                "devDependencies": {"vite": "7.0.0", "typescript": "5.8.0"},
            }
        ),
        encoding="utf-8",
    )
    (root / "package-lock.json").write_text("{}", encoding="utf-8")
    (root / "tsconfig.json").write_text("{}", encoding="utf-8")


class FrontendAdapterTests(unittest.TestCase):
    def test_probe_strictly_accepts_supported_react_versions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_react_project(root)
            capabilities = probe_capabilities(root)

            self.assertTrue(capabilities["supported"])
            self.assertEqual(detect_stack(root), "react")
            self.assertEqual(select_adapter(root), "react")

    def test_other_package_manager_and_mixed_stack_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_react_project(root)
            (root / "pnpm-lock.yaml").write_text("", encoding="utf-8")
            self.assertIsNone(detect_stack(root))
            with self.assertRaises(FrontendError):
                select_adapter(root)

    def test_empty_target_uses_static_adapter_and_generates_requirement_markers(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [{"id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = StaticHtmlAdapter().generate(root, pages=pages)
            self.assertIn(root / "index.html", result["files"])
            self.assertIn("req.page.home", (root / "index.html").read_text(encoding="utf-8"))
            self.assertIn("__PIXSEMBLY_FIXTURE__", (root / "app.js").read_text(encoding="utf-8"))

    def test_react_and_vue_production_adapters_have_no_test_only_fallback(self) -> None:
        pages = {"project_id": "project-1", "pages": [{"id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home"}]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_react_project(root)
            result = ReactAdapter().generate(root, pages=pages)
            self.assertTrue((root / "src/App.tsx").is_file())
            self.assertIn("req.page.home", result["requirement_map"])
            self.assertIn("__PIXSEMBLY_FIXTURE__", (root / "src/App.tsx").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "engines": {"node": ">=24 <25"},
                        "packageManager": "npm@11.0.0",
                        "dependencies": {"vue": "3.5.0", "vue-router": "4.5.0"},
                        "devDependencies": {"vite": "7.0.0", "typescript": "5.8.0"},
                    }
                ),
                encoding="utf-8",
            )
            (root / "package-lock.json").write_text("{}", encoding="utf-8")
            (root / "tsconfig.json").write_text("{}", encoding="utf-8")
            result = VueAdapter().generate(root, pages=pages)
            self.assertTrue((root / "src/App.vue").is_file())
            self.assertIn("req.page.home", result["requirement_map"])
            self.assertIn("__PIXSEMBLY_FIXTURE__", (root / "src/App.vue").read_text(encoding="utf-8"))

    def test_generated_sources_use_registered_images_and_preserve_interaction_syntax(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [{
                "id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home",
                "required": True,
                "states": [{"id": "ready", "requirement_id": "req.state.ready", "required": True, "kind": "ready", "entry": {"url": "/"}, "visible": ["Home"], "focus": "main", "data": {}, "viewports": ["desktop"]}],
                "interactions": [{"id": "open", "requirement_id": "req.interaction.open", "required": True, "from_state": "ready", "event": "click", "target": "open", "steps": ["click open"], "to_state": "ready", "changes": []}, {"id": "escape", "requirement_id": "req.keyboard.escape", "required": True, "type": "keyboard", "from_state": "ready", "event": "keydown", "key": "Escape", "target": "open", "steps": ["press Escape"], "to_state": "ready", "changes": [], "start_focus": "open", "result_focus": "open", "return_focus": "open"}],
                "motion": [],
            }],
        }
        assets = {"assets": [{"element_id": "hero", "implementation": "existing_image", "source_path": "/outside/project/hero.png"}]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_react_project(root)
            result = ReactAdapter().generate(root, pages=pages, assets=assets)
            source = (root / "src/App.tsx").read_text(encoding="utf-8")
            self.assertIn('src="/assets/hero"', source)
            self.assertIn('event.key === "Escape"', source)
            self.assertNotIn("/outside/project", source)
            self.assertIn("req.keyboard.escape", result["requirement_map"])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(json.dumps({"engines": {"node": ">=24 <25"}, "packageManager": "npm@11.0.0", "dependencies": {"vue": "3.5.0", "vue-router": "4.5.0"}, "devDependencies": {"vite": "7.0.0", "typescript": "5.8.0"}}), encoding="utf-8")
            (root / "package-lock.json").write_text("{}", encoding="utf-8")
            (root / "tsconfig.json").write_text("{}", encoding="utf-8")
            VueAdapter().generate(root, pages=pages, assets=assets)
            source = (root / "src/App.vue").read_text(encoding="utf-8")
            self.assertIn('src="/assets/hero"', source)
            self.assertIn("lastInteraction = &quot;req.interaction.open&quot;", source)
            self.assertIn("v-if=", source)
            self.assertNotIn("/outside/project", source)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            StaticHtmlAdapter().generate(root, pages=pages, assets=assets)
            html_source = (root / "index.html").read_text(encoding="utf-8")
            self.assertIn('src="/assets/hero"', html_source)
            self.assertIn("data-route=\"/\"", html_source)
            self.assertNotIn("/outside/project", html_source)
            self.assertIn("currentPath", (root / "app.js").read_text(encoding="utf-8"))

    def test_navigation_and_null_fixture_are_kept_in_all_adapters(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [
                {
                    "id": "home",
                    "route": "/",
                    "name": "Home",
                    "requirement_id": "req.page.home",
                    "interactions": [
                        {
                            "id": "open-settings",
                            "requirement_id": "req.interaction.open-settings",
                            "from_state": "ready",
                            "to_state": "ready",
                            "event": "click",
                            "target": "settings-link",
                            "changes": ["URL changes to /settings"],
                        }
                    ],
                },
                {"id": "settings", "route": "/settings", "name": "Settings", "requirement_id": "req.page.settings"},
            ],
        }
        data_access = {"mode": "static", "data": {"items": []}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_react_project(root)
            ReactAdapter().generate(root, pages=pages, data_access=data_access)
            source = (root / "src/App.tsx").read_text(encoding="utf-8")
            self.assertIn('"/settings"', source)
            self.assertIn("if (nextRoute) navigate(nextRoute);", source)
            self.assertIn("fixture !== undefined", source)
            self.assertNotIn("fixture ||", source)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "engines": {"node": ">=24 <25"},
                        "packageManager": "npm@11.0.0",
                        "dependencies": {"vue": "3.5.0", "vue-router": "4.5.0"},
                        "devDependencies": {"vite": "7.0.0", "typescript": "5.8.0"},
                    }
                ),
                encoding="utf-8",
            )
            (root / "package-lock.json").write_text("{}", encoding="utf-8")
            (root / "tsconfig.json").write_text("{}", encoding="utf-8")
            VueAdapter().generate(root, pages=pages, data_access=data_access)
            source = (root / "src/App.vue").read_text(encoding="utf-8")
            self.assertIn('"/settings"', source)
            self.assertIn("if (nextRoute) void router.push(nextRoute)", source)
            self.assertIn("fixture !== undefined", source)
            self.assertNotIn("fixture ||", source)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            StaticHtmlAdapter().generate(root, pages=pages, data_access=data_access)
            html_source = (root / "index.html").read_text(encoding="utf-8")
            js_source = (root / "app.js").read_text(encoding="utf-8")
            self.assertIn('data-navigate="/settings"', html_source)
            self.assertIn("history.pushState", js_source)
            self.assertIn("fixture !== undefined", js_source)
            self.assertNotIn("fixture ||", js_source)

    def test_browser_driver_distinguishes_unset_fixture_from_null(self) -> None:
        driver = Path("skills/pixsembly/browser-driver.mjs").read_text(encoding="utf-8")
        self.assertIn("let fixtureSet = false;", driver)
        self.assertIn("if (!fixtureSet || !context || !page) return fixture;", driver)
        self.assertIn("fixtureSet = true", driver)

    def test_browser_driver_resolves_semantic_locators_emitted_by_adapters(self) -> None:
        driver = Path("skills/pixsembly/browser-driver.mjs").read_text(encoding="utf-8")
        self.assertIn('[data-target="${trimmed}"]', driver)
        self.assertIn('[data-focus-id="${trimmed}"]', driver)
        self.assertIn('[data-component-id="${trimmed}"]', driver)
        self.assertIn('[data-motion-target="${trimmed}"]', driver)
        self.assertIn('document.activeElement?.getAttribute("data-focus-id") || document.activeElement?.id', driver)

    def test_page_spec_components_and_responsive_rules_reach_all_adapters(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [{"id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home"}],
        }
        design = {
            "design_version": "design-1",
            "page_specs_data": {
                "home": {
                    "components": [{"id": "hero", "type": "section", "text": "Hero title"}],
                    "responsive": {"mobile": {"max_width": "640px", "layout": "stack", "gap": "8px"}},
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_react_project(root)
            ReactAdapter().generate(root, pages=pages, design=design)
            source = (root / "src/App.tsx").read_text(encoding="utf-8")
            css = (root / "src/pixsembly.css").read_text(encoding="utf-8")
            self.assertIn('data-component-id="hero"', source)
            self.assertIn("Hero title", source)
            self.assertIn("flex-direction: column", css)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                json.dumps({
                    "engines": {"node": ">=24 <25"},
                    "packageManager": "npm@11.0.0",
                    "dependencies": {"vue": "3.5.0", "vue-router": "4.5.0"},
                    "devDependencies": {"vite": "7.0.0", "typescript": "5.8.0"},
                }),
                encoding="utf-8",
            )
            (root / "package-lock.json").write_text("{}", encoding="utf-8")
            (root / "tsconfig.json").write_text("{}", encoding="utf-8")
            VueAdapter().generate(root, pages=pages, design=design)
            source = (root / "src/App.vue").read_text(encoding="utf-8")
            css = (root / "src/style.css").read_text(encoding="utf-8")
            self.assertIn('data-component-id="hero"', source)
            self.assertIn("Hero title", source)
            self.assertIn("flex-direction: column", css)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            StaticHtmlAdapter().generate(root, pages=pages, design=design)
            source = (root / "index.html").read_text(encoding="utf-8")
            css = (root / "styles.css").read_text(encoding="utf-8")
            self.assertIn('data-component-id="hero"', source)
            self.assertIn("Hero title", source)
            self.assertIn("flex-direction: column", css)

    def test_measured_font_files_are_injected_as_public_font_faces(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [{"id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home"}],
        }
        design = {
            "design_version": "design-1",
            "font_faces_data": [{
                "font_family": "Measured UI",
                "font_file": "public/assets/fonts/ui.woff2",
                "font_sha256": "sha256:" + "a" * 64,
                "weight": 600,
                "style": "normal",
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_react_project(root)
            ReactAdapter().generate(root, pages=pages, design=design)
            css = (root / "src/pixsembly.css").read_text(encoding="utf-8")
            self.assertIn("@font-face", css)
            self.assertIn("/assets/fonts/ui.woff2", css)

            self.assertIn("Measured UI", css)
            self.assertNotIn(str(root), css)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                json.dumps({
                    "engines": {"node": ">=24 <25"},
                    "packageManager": "npm@11.0.0",
                    "dependencies": {"vue": "3.5.0", "vue-router": "4.5.0"},
                    "devDependencies": {"vite": "7.0.0", "typescript": "5.8.0"},
                }),
                encoding="utf-8",
            )
            (root / "package-lock.json").write_text("{}", encoding="utf-8")
            (root / "tsconfig.json").write_text("{}", encoding="utf-8")
            VueAdapter().generate(root, pages=pages, design=design)
            css = (root / "src/style.css").read_text(encoding="utf-8")
            self.assertIn("@font-face", css)
            self.assertIn("font-family: 'Measured UI'", css)
            self.assertIn("font-weight: 600", css)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            StaticHtmlAdapter().generate(root, pages=pages, design=design)
            css = (root / "styles.css").read_text(encoding="utf-8")
            self.assertIn("@font-face", css)
            self.assertIn("/assets/fonts/ui.woff2", css)

    def test_font_face_paths_cannot_escape_the_project_or_become_remote_urls(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [{"id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home"}],
        }
        for path in ("/tmp/ui.woff2", "../ui.woff2", "https://example.test/ui.woff2", "C:\\fonts\\ui.woff2", "data:font/woff2;base64,AAAA"):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                design = {
                    "design_version": "design-1",
                    "font_faces_data": [{"font_family": "Measured UI", "font_file": path}],
                }
                with self.assertRaisesRegex(FrontendError, "path is unsafe"):
                    StaticHtmlAdapter().generate(Path(directory), pages=pages, design=design)

    def test_confirmed_image_requires_public_path_before_generation(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [{"id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home"}],
        }
        assets = {
            "confirmed": True,
            "assets": [{"element_id": "hero", "implementation": "existing_image"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(FrontendError, "missing public_path"):
                StaticHtmlAdapter().generate(Path(directory), pages=pages, assets=assets)

    def test_initialized_project_uses_confirmed_records_and_private_candidates(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [{"id": "home", "route": "/", "name": "Home", "requirement_id": "req.page.home", "required": True}],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_react_project(root)
            source = root / "product.md"
            source.write_text("product", encoding="utf-8")
            descriptor = root / "project-input.json"
            descriptor.write_text(json.dumps({"project_id": "project-1", "inputs": [{"path": str(source), "kind": "product"}]}), encoding="utf-8")
            init_project(root, descriptor)
            pages_record = {
                "schema_version": "2.0",
                "project_id": "project-1",
                "revision": 0,
                "target_viewports": ["desktop", "mobile"],
                "pages": [{
                    "id": "home", "requirement_id": "req.page.home", "route": "/", "name": "Home", "entry": {"url": "/"}, "required": True, "viewports": ["desktop"],
                    "states": [], "interactions": [], "motion": []
                }],
                "data_access": {"mode": "none"},
            }
            pages_path = root / ".pixsembly/scope/pages.json"
            pages_path.write_text(json.dumps(pages_record, separators=(",", ":")), encoding="utf-8")
            build_authorization(
                root,
                pages_path,
                commands=[],
                allowed_write_paths=["src"],
                allowed_create_paths=["src"],
                isolation={"runtime": "docker", "image": "runner@sha256:" + "a" * 64},
                network={"mode": "none", "destinations": []},
                env_names=[],
                secret_names=[],
                assurance="declared_user_response",
            )
            authorization_path = root / ".pixsembly/scope/authorization.json"
            scope_request = create_confirmation_request(
                root,
                action_id="project-1:scope",
                confirmation_type="scope",
                content={"authorization_sha256": sha256_file(authorization_path)},
                files={".pixsembly/scope/authorization.json": sha256_file(authorization_path)},
            )
            scope_event = root / "scope-event.json"
            scope_event.write_text(json.dumps({
                "event_id": "scope-event",
                "action_id": scope_request["action_id"],
                "nonce": scope_request["nonce"],
                "assurance": "declared_user_response",
                "content_sha256": scope_request["content_sha256"],
                "response_text": "确认范围。",
                "host_message_id": "scope-event",
            }), encoding="utf-8")
            confirm_project(root, scope_request["action_id"], scope_event)
            design_asset_dir = root / ".pixsembly/design/specification/pages"
            prototype_dir = root / ".pixsembly/design/prototypes"
            design_asset_dir.mkdir(parents=True)
            prototype_dir.mkdir(parents=True)
            page_spec = design_asset_dir / "home.json"
            prototype = prototype_dir / "home.desktop.png"
            page_spec.write_text("{}", encoding="utf-8")
            prototype.write_bytes(b"prototype")
            font_path = root / "assets/fonts/ui.woff2"
            font_path.parent.mkdir(parents=True)
            font_path.write_bytes(b"measured-font")
            measurement_dir = root / ".pixsembly/design/measurements"
            measurement_dir.mkdir(parents=True)
            measurement = measurement_dir / "home.json"
            measurement.write_text(json.dumps({
                "measurements": [{
                    "typography": {
                        "font_family": "Measured UI",
                        "font_file": str(font_path.relative_to(root)),
                        "font_sha256": sha256_file(font_path),
                        "font_size_px": 16,
                        "line_height_px": 24,
                        "weight": 400,
                        "letter_spacing_px": 0,
                    }
                }]
            }), encoding="utf-8")
            design_path = root / ".pixsembly/design/version.json"
            design_path.write_text(json.dumps({
                "schema_version": "2.0", "project_id": "project-1", "design_version": "design-1", "confirmed": True,
                "page_specs": [{"id": "home", "path": str(page_spec.relative_to(root)), "sha256": sha256_file(page_spec)}],
                "prototypes": [{"id": "home.desktop", "path": str(prototype.relative_to(root)), "sha256": sha256_file(prototype)}],
                "measurements": [{"id": "home.measurements", "path": str(measurement.relative_to(root)), "sha256": sha256_file(measurement)}],
                "requirement_ids": ["req.page.home"]
            }), encoding="utf-8")
            assets_path = root / ".pixsembly/assets/registry.json"
            assets_path.write_text(json.dumps({"schema_version": "2.0", "project_id": "project-1", "revision": 0, "confirmed": True, "assets": []}), encoding="utf-8")
            confirmation = {
                "schema_version": "2.0", "project_id": "project-1", "action_id": "project-1:design",
                "confirmation_type": "design", "event_id": "design-event", "nonce": "nonce",
                "assurance": "declared_user_response", "content_sha256": "sha256:" + "c" * 64,
                "request_sha256": "sha256:" + "d" * 64,
                "files": {".pixsembly/design/version.json": sha256_file(design_path), ".pixsembly/scope/pages.json": sha256_file(pages_path)},
                "limitations": {"not_cryptographic_proof": True}, "status": "confirmed"
            }
            (root / ".pixsembly/confirmations/project-1:design.confirmation.json").write_text(json.dumps(confirmation), encoding="utf-8")

            with self.assertRaises(FrontendError):
                ReactAdapter().generate(root, pages=pages, design={"confirmed": True, "design_version": "fake"}, assets={"confirmed": True, "assets": []})

            result = ReactAdapter().generate(root, pages=pages_record)
            self.assertEqual(result["status"], "candidate")
            self.assertFalse((root / "src/App.tsx").exists())
            self.assertTrue(all(path.is_file() for path in result["candidate_files"]))
            candidate_css = next(path for path in result["candidate_files"] if path.name == "pixsembly.css")
            css = candidate_css.read_text(encoding="utf-8")
            self.assertIn("@font-face", css)
            self.assertIn("/assets/fonts/ui.woff2", css)
            self.assertIn("Measured UI", css)

    def test_external_scene_generates_unavailable_bridge_candidate(self) -> None:
        pages = {
            "project_id": "project-1",
            "pages": [{
                "id": "home",
                "route": "/",
                "name": "Home",
                "requirement_id": "req.page.home",
            }],
        }
        scene_data = {
            "schema_version": "1.0",
            "pages": {
                "home": {
                    "page_id": "home",
                    "scene": {
                        "scene_id": "scene-home",
                        "renderer": {
                            "implementation": "external",
                            "renderer_id": "external-scene",
                            "version": "1.0.0",
                            "canvas_id": "scene-canvas",
                        },
                    },
                    "entities": [],
                    "timelines": [],
                    "assets": {},
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch(
                "skills.pixsembly.scripts.pixsembly.static_html_adapter.prepare_generation_inputs",
                return_value=(pages, {"design_version": "design-1"}, {"assets": []}, False, {"mode": "none"}, scene_data),
            ):
                result = StaticHtmlAdapter().generate(root, pages=pages)

            self.assertEqual(result["scene_runtime_status"], "runtime_unavailable")
            source = (root / "scene-renderer.js").read_text(encoding="utf-8")
            self.assertIn("function pixsemblyExternalRenderer", source)
            self.assertIn("if (renderer.implementation === \"external\") return pixsemblyExternalRenderer", source)
            self.assertIn("runtime_unavailable", source)
            external_source = source.split("function pixsemblyExternalRenderer", 1)[1].split("function pixsemblyRenderer", 1)[0]
            self.assertNotIn("pixsembly:scene-ready", external_source)


if __name__ == "__main__":
    unittest.main()
