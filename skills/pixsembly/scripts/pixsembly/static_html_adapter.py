"""Static HTML/CSS/ES Module adapter with no package-manager dependency."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from .frontend import (
    FrontendError,
    _write_candidate_files,
    css_from_tokens,
    font_face_css,
    generation_metadata,
    interaction_navigation_route,
    json_literal,
    page_image_assets,
    page_spec_for_page,
    page_spec_nodes,
    page_spec_responsive_css,
    prepare_generation_inputs,
    probe_capabilities,
    requirement_records,
    motion_timing,
    scene_data_sha256,
    scene_runtime_status,
    visible_text,
)
from .scene_renderer import scene_css, scene_page_markup, scene_runtime_source


class StaticHtmlAdapter:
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
        capabilities = probe_capabilities(root)
        if capabilities["stack"] != "static-html":
            raise FrontendError("StaticHtmlAdapter requires a package-free target")
        pages, design_value, assets_value, initialized, data_access, scene_data = prepare_generation_inputs(
            root, pages, design=design, assets=assets, data_access=data_access
        )
        if initialized and overwrite:
            raise FrontendError("frontend adapters never overwrite an initialized project directly")
        records = [item for item in pages.get("pages", []) if isinstance(item, dict)]
        all_records = requirement_records(pages)
        metadata = generation_metadata(design_value, assets_value, data_access)
        blocks: list[str] = []
        routes: list[str] = []
        requirement_map: dict[str, list[str]] = {}
        route_map: dict[str, str] = {}
        entrypoint_map: dict[str, str] = {}
        responsive_rules: list[str] = []
        for page in records:
            route = str(page.get("route", "/"))
            page_id = str(page.get("id", "page"))
            requirement_id = str(page.get("requirement_id", ""))
            states = [item for item in page.get("states", []) if isinstance(item, dict)]
            interactions = [item for item in page.get("interactions", []) if isinstance(item, dict)]
            motions = [item for item in page.get("motion", []) if isinstance(item, dict)]
            page_spec = page_spec_for_page(design_value, page)
            spec_nodes = page_spec_nodes(page_spec, framework="html")
            scene_markup = ""
            page_scene = scene_data.get("pages", {}).get(page_id) if isinstance(scene_data, dict) else None
            if isinstance(page_scene, dict):
                scene_markup = scene_page_markup(page_scene, page_id, "html")
            if page_spec:
                responsive_rules.append(
                    page_spec_responsive_css(
                        page_spec,
                        f'[data-page-id="{html.escape(page_id, quote=True)}"]',
                    )
                )
            initial_state = str(states[0].get("id", "")) if states else ""
            state_markup = []
            for state in states:
                state_id = str(state.get("id", ""))
                visible = state.get("visible", [])
                if not isinstance(visible, list):
                    visible = [visible]
                paragraphs = "".join(f"<p>{visible_text(item)}</p>" for item in visible)
                state_markup.append(
                    f'<div data-requirement-id="{html.escape(str(state.get("requirement_id", "")), quote=True)}" '
                    f'data-state="{html.escape(state_id, quote=True)}" '
                    f'data-focus-id="{html.escape(str(state.get("focus", "main")), quote=True)}" '
                    f'role="status" tabindex="-1"><strong>{html.escape(str(state.get("kind", state_id)), quote=True)}</strong>{paragraphs}</div>'
                )
            interaction_markup = []
            for interaction in interactions:
                interaction_requirement = str(interaction.get("requirement_id", ""))
                target = str(interaction.get("target", "interaction"))
                navigation_route = interaction_navigation_route(interaction, records)
                interaction_markup.append(
                    f'<button type="button" id="pixsembly-action-{html.escape(interaction_requirement, quote=True)}" '
                    f'data-requirement-id="{html.escape(interaction_requirement, quote=True)}" '
                    f'data-target="{html.escape(target, quote=True)}" '
                    f'data-focus-id="{html.escape(target, quote=True)}" '
                    f'data-from-state="{html.escape(str(interaction.get("from_state", "")), quote=True)}" '
                    f'data-to-state="{html.escape(str(interaction.get("to_state", "")), quote=True)}" '
                    f'data-key="{html.escape(str(interaction.get("key", "")), quote=True)}" '
                    f'data-return-focus="{html.escape(str(interaction.get("return_focus", interaction.get("result_focus", ""))), quote=True)}" '
                    f'data-navigate="{html.escape(navigation_route, quote=True)}" '
                    f'data-changes="{html.escape(json_literal(interaction.get("changes", [])), quote=True)}">{visible_text(target)}</button>'
                )
                entrypoint_map[interaction_requirement] = f"route:{route}"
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
                f'data-requirement-id="{html.escape(requirement_id, quote=True)}" '
                f'src="{html.escape(str(asset["src"]), quote=True)}" alt="{html.escape(str(asset["id"]), quote=True)}" loading="lazy">'
                for asset in page_image_assets(metadata, page)
            )
            blocks.append(
                f'<main class="pixsembly-page" data-route="{html.escape(route, quote=True)}" data-page="{html.escape(page_id, quote=True)}" data-page-id="{html.escape(page_id, quote=True)}" '
                f'data-initial-state="{html.escape(initial_state, quote=True)}" '
                f'data-requirement-id="{html.escape(requirement_id, quote=True)}" '
                f'data-design-version="{html.escape(metadata["design_version"], quote=True)}" '
                f'data-data-access="{html.escape(json_literal(data_access), quote=True)}">'
                f'<h1>{visible_text(page.get("name", page_id))}</h1>'
                f'<div class="pixsembly-page-spec" data-page-spec-id="{html.escape(page_id, quote=True)}">{spec_nodes}</div>{scene_markup}'
                '<div data-testid="pixsembly-data-mode"></div><div data-testid="pixsembly-data-status" role="status">loading</div><pre data-testid="pixsembly-data-value"></pre><div data-testid="pixsembly-data-error" role="alert" hidden></div>'
                + images + "".join(state_markup) + '<nav aria-label="Page actions">'
                + "".join(interaction_markup) + "</nav>" + motion_markup + "</main>"
            )
            routes.append(route)
            requirement_map[requirement_id] = ["index.html"]
            route_map[requirement_id] = route
            entrypoint_map[requirement_id] = f"route:{route}"
        for record in all_records:
            identifier = str(record.get("requirement_id", ""))
            requirement_map[identifier] = ["index.html"]
            page = record.get("page")
            if isinstance(page, dict):
                route = str(page.get("route", "/"))
                route_map.setdefault(identifier, route)
                entrypoint_map.setdefault(identifier, f"route:{route}")

        content = (
            '<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Pixsembly page</title><link rel="stylesheet" href="styles.css"></head><body>\n'
            + "\n".join(blocks)
            + '\n<script type="module" src="app.js"></script>'
            + ('<script type="module" src="scene-renderer.js"></script>' if scene_data else '')
            + '</body></html>\n'
        )
        css = (
            css_from_tokens(metadata.get("tokens"))
            + scene_css()
            + font_face_css(metadata.get("font_faces"))
            + "html, body { margin: 0; min-height: 100%; color: #17202a; background: #fff; }\n"
            "main { padding: 2rem; min-height: 100vh; box-sizing: border-box; }\n"
            ".pixsembly-page-spec { display: grid; gap: 1rem; }\n"
            "[hidden] { display: none !important; }\n"
            "button:focus-visible, [tabindex='-1']:focus-visible { outline: 3px solid #155eef; outline-offset: 3px; }\n"
            ".pixsembly-motion { animation-name: pixsembly-fade; animation-fill-mode: both; }\n"
            ".pixsembly-motion-static { animation: none !important; }\n"
            "@keyframes pixsembly-fade { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }\n"
            "@media (prefers-reduced-motion: reduce) { *, *::before, *::after { animation-duration: 0.001ms !important; transition-duration: 0.001ms !important; } }\n"
            "@media (max-width: 768px) { main { padding: 1rem; } nav { display: grid; gap: .5rem; } }\n"
            + "".join(responsive_rules)
        )
        js = f'''const PIXSEMBLY_DATA_ACCESS = {json_literal(data_access)};
const PIXSEMBLY_PAGE_SPECS = {json_literal(metadata.get("page_specs", {}))};
let currentPath = window.location.pathname || '/';
const dataState = {{ status: 'loading', value: null, error: '' }};
function updateDataView(page) {{
  page.querySelector('[data-testid="pixsembly-data-status"]').textContent = dataState.status;
  page.querySelector('[data-testid="pixsembly-data-value"]').textContent = dataState.value == null ? '' : JSON.stringify(dataState.value);
  const error = page.querySelector('[data-testid="pixsembly-data-error"]');
  error.textContent = dataState.error;
  error.hidden = !dataState.error;
}}
function setDataState(page, status, value = null, error = '') {{
  dataState.status = status; dataState.value = value; dataState.error = error; updateDataView(page);
}}
async function readData() {{
  const mode = PIXSEMBLY_DATA_ACCESS.mode || 'none';
  const fixture = globalThis.__PIXSEMBLY_FIXTURE__;
  if (fixture !== undefined) return fixture;
  if (mode !== 'api') {{
    if (PIXSEMBLY_DATA_ACCESS.data === undefined) throw new Error('data record is not available');
    return PIXSEMBLY_DATA_ACCESS.data;
  }}
  const response = await fetch(PIXSEMBLY_DATA_ACCESS.endpoint, {{ method: PIXSEMBLY_DATA_ACCESS.method || 'GET', headers: {{ 'Accept': 'application/json' }} }});
  if (!response.ok) throw new Error(`request failed: ${{response.status}}`);
  return response.json();
}}
async function loadData(page) {{
  setDataState(page, 'loading');
  try {{ setDataState(page, 'success', await readData()); }}
  catch (error) {{ setDataState(page, 'error', null, error instanceof Error ? error.message : String(error)); }}
}}
async function submitData(payload) {{
  if (PIXSEMBLY_DATA_ACCESS.mode !== 'api' || !PIXSEMBLY_DATA_ACCESS.write_endpoint) {{ dataState.value = {{ ...(dataState.value || {{}}), ...payload }}; return dataState.value; }}
  const response = await fetch(PIXSEMBLY_DATA_ACCESS.write_endpoint, {{ method: 'POST', headers: {{ 'Content-Type': 'application/json', 'Accept': 'application/json' }}, body: JSON.stringify(payload) }});
  if (!response.ok) throw new Error(`request failed: ${{response.status}}`);
  dataState.value = await response.json(); return dataState.value;
}}
function focusElement(page, focusId) {{
  const element = Array.from(page.querySelectorAll('[data-focus-id]')).find((candidate) => candidate.dataset.focusId === focusId);
  element?.focus();
}}
function render(page, state) {{
  page.dataset.currentState = state;
  for (const item of page.querySelectorAll('[data-state]')) item.hidden = item.dataset.state !== state;
  page.querySelector('[data-testid="pixsembly-data-mode"]').textContent = String(PIXSEMBLY_DATA_ACCESS.mode ?? 'none');
  updateDataView(page);
}}
function renderRoute() {{
  currentPath = window.location.pathname || '/';
  for (const page of document.querySelectorAll('main[data-route]')) {{
    page.hidden = page.dataset.route !== currentPath;
    if (!page.hidden) {{ render(page, page.dataset.currentState || page.dataset.initialState || ''); loadData(page); }}
  }}
}}
for (const page of document.querySelectorAll('main[data-route]')) {{
  page.hidden = page.dataset.route !== currentPath;
  page.dataset.pageSpec = JSON.stringify(PIXSEMBLY_PAGE_SPECS[page.dataset.page || ''] || {{}});
  if (!page.hidden) {{ render(page, page.dataset.initialState || ''); loadData(page); }}
}}
async function activate(button) {{
  const page = button.closest('main[data-route]');
  if (!page || page.dataset.currentState !== button.dataset.fromState) return;
  render(page, button.dataset.toState || '');
  if (button.dataset.navigate) {{ history.pushState({{}}, '', button.dataset.navigate); renderRoute(); }}
  document.documentElement.dataset.lastInteraction = button.dataset.requirementId || '';
  if (button.dataset.returnFocus) focusElement(page, button.dataset.returnFocus);
  let changes = [];
  try {{ changes = JSON.parse(button.dataset.changes || '[]'); }} catch (_error) {{ changes = []; }}
  if (Array.isArray(changes) && changes.length) {{
    try {{
      await submitData({{ requirement_id: button.dataset.requirementId || '', changes }});
      setDataState(page, 'success', dataState.value);
    }} catch (error) {{
      setDataState(page, 'error', null, error instanceof Error ? error.message : String(error));
    }}
  }}
}}
window.addEventListener('popstate', renderRoute);
for (const button of document.querySelectorAll('button[data-requirement-id]')) {{
  button.addEventListener('click', () => void activate(button));
  button.addEventListener('keydown', (event) => {{
    if (button.dataset.key && event.key === button.dataset.key) {{ event.preventDefault(); void activate(button); }}
  }});
}}
'''
        files = {Path("index.html"): content, Path("styles.css"): css, Path("app.js"): js}
        if scene_data:
            files[Path("scene-renderer.js")] = scene_runtime_source(scene_data)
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
            result["scratch"] = str(written[0].parent) if written else str(root / ".pixsembly/frontend/candidates")
        return result


__all__ = ["StaticHtmlAdapter"]
