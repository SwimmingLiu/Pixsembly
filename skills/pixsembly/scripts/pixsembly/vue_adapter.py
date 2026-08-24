"""Vue 3.5/Vite 7 frontend adapter."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

from .frontend import (
    FrontendError,
    _write_candidate_files,
    css_from_tokens,
    detect_stack,
    font_face_css,
    generation_metadata,
    interaction_navigation_route,
    json_literal,
    page_image_assets,
    page_spec_for_page,
    page_spec_nodes,
    page_spec_responsive_css,
    prepare_generation_inputs,
    requirement_records,
    motion_timing,
    scene_data_sha256,
    scene_runtime_status,
    visible_text,
)
from .scene_renderer import scene_css, scene_page_markup, scene_runtime_source


def _safe_key(value: str, fallback: str) -> str:
    result = re.sub(r"[^A-Za-z0-9_]", "_", value)
    return result or fallback


class VueAdapter:
    def generate(
        self,
        target: Path,
        *,
        pages: dict[str, Any],
        design: dict[str, Any] | None = None,
        assets: dict[str, Any] | None = None,
        data_access: Any = None,
        existing_files: dict[str, Any] | None = None,
        corrections: dict[str, Any] | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        root = Path(target)
        if detect_stack(root) != "vue":
            raise FrontendError("VueAdapter requires a supported Vue capability probe")
        pages, design_value, assets_value, initialized, data_access, scene_data = prepare_generation_inputs(
            root, pages, design=design, assets=assets, data_access=data_access
        )
        if initialized and overwrite:
            raise FrontendError("frontend adapters never overwrite an initialized project directly")

        records = [item for item in pages.get("pages", []) if isinstance(item, dict)]
        all_records = requirement_records(pages)
        metadata = generation_metadata(design_value, assets_value, data_access)
        requirement_map: dict[str, list[str]] = {}
        route_map: dict[str, str] = {}
        entrypoint_map: dict[str, str] = {}
        routes: list[str] = []
        blocks: list[str] = []
        state_defaults: dict[str, str] = {}
        focus_by_route: dict[str, dict[str, str]] = {}
        responsive_rules: list[str] = []

        for index, page in enumerate(records):
            route = str(page.get("route", "/"))
            page_id = str(page.get("id", f"page-{index}"))
            page_requirement = str(page.get("requirement_id", ""))
            states = [item for item in page.get("states", []) if isinstance(item, dict)]
            interactions = [item for item in page.get("interactions", []) if isinstance(item, dict)]
            motions = [item for item in page.get("motion", []) if isinstance(item, dict)]
            page_spec = page_spec_for_page(design_value, page)
            spec_nodes = page_spec_nodes(page_spec, framework="vue")
            scene_markup = ""
            page_scene = scene_data.get("pages", {}).get(page_id) if isinstance(scene_data, dict) else None
            if isinstance(page_scene, dict):
                scene_markup = scene_page_markup(page_scene, page_id, "vue")
            page_key = "'" + page_id.replace("\\", "\\\\").replace("'", "\\'") + "'"
            if page_spec:
                responsive_rules.append(
                    page_spec_responsive_css(
                        page_spec,
                        f'[data-page-id="{html.escape(page_id, quote=True)}"]',
                    )
                )
            state_defaults[route] = str(states[0].get("id", "")) if states else ""
            focus_by_route[route] = {str(state.get("id", "")): str(state.get("focus", "main")) for state in states}
            route_expression = html.escape(f"currentPath === {json_literal(route)}", quote=True)
            state_markup: list[str] = []
            for state_index, state in enumerate(states):
                state_id = str(state.get("id", ""))
                visible = state.get("visible", [])
                if not isinstance(visible, list):
                    visible = [visible]
                paragraphs = "".join(f"<p>{visible_text(item)}</p>" for item in visible)
                state_markup.append(
                    f'<div id="pixsembly-state-{_safe_key(page_id, str(index))}-{state_index}" '
                    f'data-requirement-id="{html.escape(str(state.get("requirement_id", "")), quote=True)}" '
                    f'data-state="{html.escape(state_id, quote=True)}" '
                    f'data-focus-id="{html.escape(str(state.get("focus", "main")), quote=True)}" '
                    f'role="status" tabindex="-1" v-show="{html.escape(f"stateByRoute[{json_literal(route)}] === {json_literal(state_id)}", quote=True)}">'
                    f'<strong>{html.escape(str(state.get("kind", state_id)), quote=True)}</strong>{paragraphs}</div>'
                )
            interaction_markup: list[str] = []
            for interaction in interactions:
                requirement_id = str(interaction.get("requirement_id", ""))
                target_name = str(interaction.get("target", "interaction"))
                from_state = str(interaction.get("from_state", ""))
                to_state = str(interaction.get("to_state", ""))
                return_focus = str(interaction.get("return_focus", interaction.get("result_focus", "")))
                navigation_route = interaction_navigation_route(interaction, records)
                assignment = (
                    f"lastInteraction = {json_literal(requirement_id)}; activate({json_literal(route)}, "
                    f"{json_literal(to_state)}, {json_literal(requirement_id)}, {json_literal(return_focus)}, "
                    f"{json_literal(interaction.get('changes', []))}, {json_literal(navigation_route)})"
                )
                condition = f"stateByRoute[{json_literal(route)}] === {json_literal(from_state)}"
                click = html.escape(f"{condition} && ({assignment})", quote=True)
                key_attr = ""
                if interaction.get("type") == "keyboard":
                    key_attr = html.escape(
                        f"event.key === {json_literal(str(interaction.get('key', 'Escape')))} && ({assignment})",
                        quote=True,
                    )
                attrs = (
                    f'data-requirement-id="{html.escape(requirement_id, quote=True)}" '
                    f'data-target="{html.escape(target_name, quote=True)}" '
                    f'data-focus-id="{html.escape(target_name, quote=True)}" '
                    f'data-from-state="{html.escape(from_state, quote=True)}" '
                    f'data-to-state="{html.escape(to_state, quote=True)}" '
                    f'data-changes="{html.escape(json_literal(interaction.get("changes", [])), quote=True)}" '
                    f'@click="{click}"'
                )
                if key_attr:
                    attrs += f' @keydown="{key_attr}"'
                interaction_markup.append(
                    f'<button type="button" id="pixsembly-action-{html.escape(requirement_id, quote=True)}" {attrs}>{visible_text(target_name)}</button>'
                )
                entrypoint_map[requirement_id] = f"route:{route}"
            motion_markup_parts: list[str] = []
            for motion in motions:
                duration, delay, easing, reduced_mode = motion_timing(motion)
                class_name = "pixsembly-motion pixsembly-motion-static" if reduced_mode in {"none", "no_animation"} else "pixsembly-motion"
                style = (
                    f"animation-duration: {duration}ms; animation-delay: {delay}ms; "
                    f"animation-timing-function: {html.escape(easing, quote=True)};"
                )
                motion_markup_parts.append(
                    f'<div data-requirement-id="{html.escape(str(motion.get("requirement_id", "")), quote=True)}" '
                    f'data-motion-target="{html.escape(str(motion.get("target", "")), quote=True)}" '
                    f'data-duration-ms="{duration}" data-delay-ms="{delay}" '
                    f'data-easing="{html.escape(easing, quote=True)}" data-reduced-motion="{reduced_mode}" '
                    f'class="{class_name}" style="{style}">motion</div>'
                )
            motion_markup = "".join(motion_markup_parts)
            images = "".join(
                f'<img data-asset-id="{html.escape(str(asset["id"]), quote=True)}" '
                f'data-requirement-id="{html.escape(page_requirement, quote=True)}" '
                f'src="{html.escape(str(asset["src"]), quote=True)}" alt="{html.escape(str(asset["id"]), quote=True)}" loading="lazy">'
                for asset in page_image_assets(metadata, page)
            )
            blocks.append(
                f'<section v-if="{route_expression}" class="pixsembly-page" data-route="{html.escape(route, quote=True)}" '
                f'data-requirement-id="{html.escape(page_requirement, quote=True)}" '
                f'data-page="{html.escape(page_id, quote=True)}" data-page-id="{html.escape(page_id, quote=True)}" '
                f':data-page-spec="JSON.stringify(PIXSEMBLY_PAGE_SPECS[{page_key}] ?? {{}})" '
                f':data-design-version="PIXSEMBLY_DESIGN_VERSION">'
                f'<h1>{visible_text(page.get("name", page_id))}</h1>'
                f'<div class="pixsembly-page-spec" data-page-spec-id="{html.escape(page_id, quote=True)}">{spec_nodes}</div>{scene_markup}'
                '<div data-testid="pixsembly-data-mode">{{ String(PIXSEMBLY_DATA_ACCESS.mode ?? "none") }}</div><div data-testid="pixsembly-data-status" role="status">{{ dataStatus }}</div><pre data-testid="pixsembly-data-value">{{ dataValue == null ? "" : JSON.stringify(dataValue) }}</pre><div v-if="dataError" data-testid="pixsembly-data-error" role="alert">{{ dataError }}</div>'
                + images + "".join(state_markup) + '<nav aria-label="Page actions">'
                + "".join(interaction_markup) + "</nav>" + motion_markup + "</section>"
            )
            routes.append(route)
            requirement_map[page_requirement] = ["src/App.vue"]
            route_map[page_requirement] = route
            entrypoint_map[page_requirement] = f"route:{route}"

        for record in all_records:
            identifier = str(record.get("requirement_id", ""))
            requirement_map[identifier] = ["src/App.vue"]
            page = record.get("page")
            if isinstance(page, dict):
                route = str(page.get("route", "/"))
                route_map.setdefault(identifier, route)
                entrypoint_map.setdefault(identifier, f"route:{route}")

        app = (
            '<script setup lang="ts">\n'
            "import { computed, nextTick, onMounted, reactive, ref } from 'vue'\n"
            "import { useRoute } from 'vue-router'\n"
            "import { useRouter } from 'vue-router'\n"
            "const route = useRoute()\n"
            "const router = useRouter()\n"
            "const currentPath = computed(() => route.path || '/')\n"
            f"const stateByRoute = reactive<Record<string, string>>({json_literal(state_defaults)})\n"
            f"const focusByRoute = {json_literal(focus_by_route)} as Record<string, Record<string, string>>\n"
            "const lastInteraction = ref('')\n"
            "const dataStatus = ref('loading')\n"
            "const dataValue = ref<unknown>(null)\n"
            "const dataError = ref('')\n"
            f"const PIXSEMBLY_DESIGN_VERSION = {json_literal(metadata['design_version'])}\n"
            f"const PIXSEMBLY_DATA_ACCESS = {json_literal(data_access)}\n"
            f"const PIXSEMBLY_PAGE_SPECS = {json_literal(metadata.get('page_specs', {}))}\n"
            "function focusElement(route: string, focusId: string) {\n"
            "  const elements = Array.from(document.querySelectorAll<HTMLElement>('[data-focus-id]'))\n"
            "  elements.find((element) => element.dataset.focusId === focusId && element.closest('[data-route]')?.getAttribute('data-route') === route)?.focus()\n"
            "}\n"
            "function activate(route: string, state: string, _requirement: string, returnFocus: string, changes: unknown[] = [], nextRoute = '') {\n"
            "  stateByRoute[route] = state\n"
            "  lastInteraction.value = _requirement\n"
            "  if (nextRoute) void router.push(nextRoute)\n"
            "  if (Array.isArray(changes) && changes.length) void submitData({ requirement_id: _requirement, changes })\n"
            "  if (returnFocus) nextTick(() => focusElement(route, returnFocus))\n"
            "}\n"
            "async function loadData() {\n"
            "  dataStatus.value = 'loading'; dataError.value = ''\n"
            "  try {\n"
            "    const fixture = (globalThis as { __PIXSEMBLY_FIXTURE__?: unknown }).__PIXSEMBLY_FIXTURE__\n"
            "    let value: unknown = fixture !== undefined ? fixture : PIXSEMBLY_DATA_ACCESS.data\n"
            "    if (fixture === undefined && PIXSEMBLY_DATA_ACCESS.mode === 'api') {\n"
            "      const response = await fetch(PIXSEMBLY_DATA_ACCESS.endpoint, { method: PIXSEMBLY_DATA_ACCESS.method || 'GET', headers: { Accept: 'application/json' } })\n"
            "      if (!response.ok) throw new Error(`request failed: ${response.status}`)\n"
            "      value = await response.json()\n"
            "    }\n"
            "    if (fixture === undefined && PIXSEMBLY_DATA_ACCESS.mode !== 'api' && value === undefined) throw new Error('data record is not available')\n"
            "    dataValue.value = value; dataStatus.value = 'success'\n"
            "  } catch (error) { dataStatus.value = 'error'; dataError.value = error instanceof Error ? error.message : String(error) }\n"
            "}\n"
            "async function submitData(payload: Record<string, unknown>) {\n"
            "  try {\n"
            "    if (PIXSEMBLY_DATA_ACCESS.mode === 'api' && PIXSEMBLY_DATA_ACCESS.write_endpoint) {\n"
            "      const response = await fetch(PIXSEMBLY_DATA_ACCESS.write_endpoint, { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(payload) })\n"
            "      if (!response.ok) throw new Error(`request failed: ${response.status}`)\n"
            "      dataValue.value = await response.json()\n"
            "    } else { dataValue.value = { ...(dataValue.value && typeof dataValue.value === 'object' ? dataValue.value : {}), ...payload } }\n"
            "    dataStatus.value = 'success'; dataError.value = ''\n"
            "  } catch (error) { dataStatus.value = 'error'; dataError.value = error instanceof Error ? error.message : String(error) }\n"
            "}\n"
            "onMounted(() => { void loadData() })\n"
            "</script>\n\n<template>\n"
            '<main :data-last-interaction="lastInteraction" :data-data-access="JSON.stringify(PIXSEMBLY_DATA_ACCESS)" data-focus-id="main" tabindex="-1">\n'
            + "\n".join(blocks)
            + "\n</main>\n"
        )
        router = (
            "import { createRouter, createWebHistory } from 'vue-router'\n"
            "import App from './App.vue'\n"
            "const routes = [\n"
            + ",\n".join(f"  {{ path: {json_literal(route)}, component: App }}" for route in routes)
            + "\n]\nexport default createRouter({ history: createWebHistory(), routes })\n"
        )
        main = (
            "import { createApp } from 'vue'\n"
            "import App from './App.vue'\n"
            "import router from './router'\n"
            "import './style.css'\n"
            + ("import './pixsembly-scene.js'\n" if scene_data else "")
            + "createApp(App).use(router).mount('#app')\n"
        )
        css = (
            css_from_tokens(metadata.get("tokens"))
            + scene_css()
            + font_face_css(metadata.get("font_faces"))
            + ":root { color: #17202a; background: #fff; }\n"
            "html, body, #app { margin: 0; min-height: 100%; }\n"
            "main { min-height: 100vh; padding: 2rem; box-sizing: border-box; }\n"
            ".pixsembly-page-spec { display: grid; gap: 1rem; }\n"
            ".pixsembly-motion { animation-name: pixsembly-fade; animation-fill-mode: both; }\n"
            ".pixsembly-motion-static { animation: none !important; }\n"
            "@keyframes pixsembly-fade { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }\n"
            "button:focus-visible, [tabindex='-1']:focus-visible { outline: 3px solid #155eef; outline-offset: 3px; }\n"
            "@media (prefers-reduced-motion: reduce) { *, *::before, *::after { animation-duration: 0.001ms !important; transition-duration: 0.001ms !important; } }\n"
            "@media (max-width: 768px) { main { padding: 1rem; } nav { display: grid; gap: .5rem; } }\n"
            + "".join(responsive_rules)
        )
        files = {
            Path("index.html"): '<!doctype html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>Pixsembly page</title></head><body><div id="app"></div><script type="module" src="/src/main.ts"></script></body></html>\n',
            Path("src/App.vue"): app,
            Path("src/router.ts"): router,
            Path("src/main.ts"): main,
            Path("src/style.css"): css,
        }
        if scene_data:
            files[Path("src/pixsembly-scene.js")] = scene_runtime_source(scene_data)
        written = _write_candidate_files(root, root, files, initialized=initialized)
        result = {
            "status": "candidate" if initialized else "passed",
            "files": written,
            "candidate_files": written,
            "write_plan_files": {relative.as_posix(): str(path) for relative, path in zip(files, written)},
            "routes": routes,
            "route_map": route_map,
            "entrypoint_map": entrypoint_map,
            "requirement_map": requirement_map,
            "design_version": metadata["design_version"],
            "asset_ids": metadata["asset_ids"],
            "data_access": data_access,
            "scene_data_sha256": scene_data_sha256(scene_data),
            "scene_runtime_status": scene_runtime_status(scene_data),
        }
        if initialized:
            result["scratch"] = str(written[0].parents[1]) if written else str(root / ".pixsembly/frontend/candidates")
        return result


__all__ = ["VueAdapter"]
