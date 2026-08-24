"""React 19/Vite 7 frontend adapter.

The adapter emits a small, ordinary React application. Page records remain
the input: generated components do not invent routes or state transitions.
"""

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


def _pages(value: dict[str, Any]) -> list[dict[str, Any]]:
    raw = value.get("pages", [])
    if not isinstance(raw, list):
        raise FrontendError("pages.pages must be an array")
    return [item for item in raw if isinstance(item, dict)]


def _component_name(page_id: Any, index: int) -> str:
    value = re.sub(r"[^A-Za-z0-9_]", "_", str(page_id or "page"))
    return "Page_" + (value or str(index))


def _state_block(state: dict[str, Any], index: int) -> str:
    state_id = str(state.get("id", ""))
    requirement_id = html.escape(str(state.get("requirement_id", "")), quote=True)
    state_name = html.escape(str(state.get("kind", state_id)), quote=True)
    focus_id = html.escape(str(state.get("focus", "main")), quote=True)
    visible = state.get("visible", [])
    if not isinstance(visible, list):
        visible = [visible]
    paragraphs = "".join(f"<p>{visible_text(item)}</p>" for item in visible)
    return (
        f'<div id="pixsembly-state-{index}" data-requirement-id="{requirement_id}" '
        f'data-state="{html.escape(state_id, quote=True)}" data-focus-id="{focus_id}" '
        f'role="status" tabIndex={{-1}} hidden={{currentState !== {json_literal(state_id)}}}>'
        f"<strong>{state_name}</strong>{paragraphs}</div>"
    )


class ReactAdapter:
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
        if detect_stack(root) != "react":
            raise FrontendError("ReactAdapter requires a supported React capability probe")
        pages, design_value, assets_value, initialized, data_access, scene_data = prepare_generation_inputs(
            root, pages, design=design, assets=assets, data_access=data_access
        )
        if initialized and overwrite:
            raise FrontendError("frontend adapters never overwrite an initialized project directly")

        records = _pages(pages)
        all_records = requirement_records(pages)
        metadata = generation_metadata(design_value, assets_value, data_access)
        requirement_map: dict[str, list[str]] = {}
        route_map: dict[str, str] = {}
        entrypoint_map: dict[str, str] = {}
        route_items: list[str] = []
        components: list[str] = []
        responsive_rules: list[str] = []

        for index, page in enumerate(records):
            route_value = str(page.get("route", "/"))
            page_id = str(page.get("id", f"page-{index}"))
            component = _component_name(page_id, index)
            page_requirement = str(page.get("requirement_id", ""))
            states = [item for item in page.get("states", []) if isinstance(item, dict)]
            interactions = [item for item in page.get("interactions", []) if isinstance(item, dict)]
            motions = [item for item in page.get("motion", []) if isinstance(item, dict)]
            page_spec = page_spec_for_page(design_value, page)
            spec_nodes = page_spec_nodes(page_spec, framework="react")
            scene_markup = ""
            page_scene = scene_data.get("pages", {}).get(page_id) if isinstance(scene_data, dict) else None
            if isinstance(page_scene, dict):
                scene_markup = scene_page_markup(page_scene, page_id, "react")
            if page_spec:
                responsive_rules.append(
                    page_spec_responsive_css(
                        page_spec,
                        f'[data-page-id="{html.escape(page_id, quote=True)}"]',
                    )
                )
            initial_state = str(states[0].get("id", "")) if states else ""
            focus_by_state = {str(state.get("id", "")): str(state.get("focus", "main")) for state in states}
            state_markup = "".join(_state_block(state, state_index) for state_index, state in enumerate(states))
            interaction_markup: list[str] = []
            for interaction in interactions:
                interaction_requirement = str(interaction.get("requirement_id", ""))
                target_name = str(interaction.get("target", "interaction"))
                from_state = str(interaction.get("from_state", ""))
                to_state = str(interaction.get("to_state", ""))
                key = str(interaction.get("key", ""))
                changes = json_literal(interaction.get("changes", []))
                navigation_route = interaction_navigation_route(interaction, records)
                target_id = html.escape(target_name, quote=True)
                requirement_attr = html.escape(interaction_requirement, quote=True)
                handler = (
                    f'activate({json_literal(to_state)}, {json_literal(interaction_requirement)}, '
                    f'{json_literal(interaction.get("return_focus", interaction.get("result_focus", "")))}, {changes}, '
                    f'{json_literal(navigation_route)})'
                )
                key_handler = ""
                if interaction.get("type") == "keyboard":
                    key_handler = (
                        f' onKeyDown={{(event) => event.key === {json_literal(key)} && '
                        f'(event.preventDefault(), currentState === {json_literal(from_state)} && {handler})}}'
                    )
                click_handler = (
                    f' onClick={{() => currentState === {json_literal(from_state)} && {handler}}}'
                    if interaction.get("type") != "keyboard"
                    else ""
                )
                interaction_markup.append(
                    f'<button type="button" id="pixsembly-action-{requirement_attr}" '
                    f'data-requirement-id="{requirement_attr}" data-target="{target_id}" '
                    f'data-focus-id="{target_id}" data-from-state={json_literal(from_state)} '
                    f'data-to-state={json_literal(to_state)} data-changes={{{changes}}}'
                    f'{click_handler}{key_handler}>{visible_text(target_name)}</button>'
                )
                entrypoint_map[interaction_requirement] = f"route:{route_value}"
            motion_markup_parts: list[str] = []
            for motion in motions:
                duration, delay, easing, reduced_mode = motion_timing(motion)
                class_name = "pixsembly-motion pixsembly-motion-static" if reduced_mode in {"none", "no_animation"} else "pixsembly-motion"
                motion_style = (
                    "style={{ animationDuration: "
                    + json_literal(f"{duration}ms")
                    + ", animationDelay: "
                    + json_literal(f"{delay}ms")
                    + ", animationTimingFunction: "
                    + json_literal(easing)
                    + " }}"
                )
                motion_markup_parts.append(
                    f'<div data-requirement-id="{html.escape(str(motion.get("requirement_id", "")), quote=True)}" '
                    f'data-motion-target="{html.escape(str(motion.get("target", "")), quote=True)}" '
                    f'data-duration-ms="{duration}" data-delay-ms="{delay}" '
                    f'data-easing="{html.escape(easing, quote=True)}" '
                    f'data-reduced-motion="{reduced_mode}" className="{class_name}" {motion_style}>motion</div>'
                )
            motion_markup = "".join(motion_markup_parts)
            image_markup = "".join(
                f'<img data-asset-id="{html.escape(str(asset["id"]), quote=True)}" '
                f'data-requirement-id="{html.escape(page_requirement, quote=True)}" '
                f'src={json_literal(str(asset["src"]))} alt={json_literal(str(asset["id"]))} loading="lazy" />'
                for asset in page_image_assets(metadata, page)
            )
            component_source = f'''function {component}() {{
  const navigate = useNavigate();
  const [currentState, setCurrentState] = useState({json_literal(initial_state)});
  const [lastInteraction, setLastInteraction] = useState("");
  const [dataStatus, setDataStatus] = useState("loading");
  const [dataValue, setDataValue] = useState<unknown>(null);
  const [dataError, setDataError] = useState("");
  const rootRef = useRef<HTMLElement>(null);
  const focusByState: Record<string, string> = {json_literal(focus_by_state)};
  const focusElement = (focusId: string) => {{
    const elements = rootRef.current?.querySelectorAll<HTMLElement>("[data-focus-id]") ?? [];
    const element = Array.from(elements).find((candidate) => candidate.dataset.focusId === focusId);
    element?.focus();
  }};
  useEffect(() => {{
    const focusId = focusByState[currentState];
    if (focusId) requestAnimationFrame(() => focusElement(focusId));
  }}, [currentState]);
  useEffect(() => {{
    let active = true;
    const loadData = async () => {{
      setDataStatus("loading"); setDataError("");
      try {{
        const fixture = (globalThis as {{ __PIXSEMBLY_FIXTURE__?: unknown }}).__PIXSEMBLY_FIXTURE__;
        let value: unknown = fixture !== undefined ? fixture : PIXSEMBLY_DATA_ACCESS.data;
        if (fixture === undefined && PIXSEMBLY_DATA_ACCESS.mode === "api") {{
          const response = await fetch(PIXSEMBLY_DATA_ACCESS.endpoint, {{ method: PIXSEMBLY_DATA_ACCESS.method || "GET", headers: {{ Accept: "application/json" }} }});
          if (!response.ok) throw new Error(`request failed: ${{response.status}}`);
          value = await response.json();
        }}
        if (fixture === undefined && PIXSEMBLY_DATA_ACCESS.mode !== "api" && value === undefined) throw new Error("data record is not available");
        if (active) {{ setDataValue(value); setDataStatus("success"); }}
      }} catch (error) {{ if (active) {{ setDataStatus("error"); setDataError(error instanceof Error ? error.message : String(error)); }} }}
    }};
    void loadData();
    return () => {{ active = false; }};
  }}, []);
  const submitData = async (payload: Record<string, unknown>) => {{
    try {{
      if (PIXSEMBLY_DATA_ACCESS.mode === "api" && PIXSEMBLY_DATA_ACCESS.write_endpoint) {{
        const response = await fetch(PIXSEMBLY_DATA_ACCESS.write_endpoint, {{ method: "POST", headers: {{ "Content-Type": "application/json", Accept: "application/json" }}, body: JSON.stringify(payload) }});
        if (!response.ok) throw new Error(`request failed: ${{response.status}}`);
        setDataValue(await response.json());
      }} else {{ setDataValue((current) => ({{ ...(typeof current === "object" && current ? current : {{}}), ...payload }})); }}
      setDataStatus("success"); setDataError("");
    }} catch (error) {{ setDataStatus("error"); setDataError(error instanceof Error ? error.message : String(error)); }}
  }};
  const activate = (nextState: string, requirement: string, returnFocus: string, changes: unknown[] = [], nextRoute: string = "") => {{
    setCurrentState(nextState);
    setLastInteraction(requirement);
    if (nextRoute) navigate(nextRoute);
    if (Array.isArray(changes) && changes.length) void submitData({{ requirement_id: requirement, changes }});
    if (returnFocus) requestAnimationFrame(() => focusElement(returnFocus));
  }};
  return <main ref={{rootRef}} data-route={json_literal(route_value)} data-state={{currentState}}
    data-last-interaction={{lastInteraction}} data-focus-id="main" tabIndex={{-1}}
    data-data-access={{JSON.stringify(PIXSEMBLY_DATA_ACCESS)}}>
    <section className="pixsembly-page" data-requirement-id={json_literal(page_requirement)} data-page={json_literal(page_id)} data-page-id={json_literal(page_id)}
      data-page-spec={{JSON.stringify(PIXSEMBLY_PAGE_SPECS[{json_literal(page_id)}] ?? {{}})}}
      data-design-version={{PIXSEMBLY_DESIGN_VERSION}}>
      <h1>{visible_text(page.get("name", page_id))}</h1>
      <div className="pixsembly-page-spec" data-page-spec-id={json_literal(page_id)}>{spec_nodes}</div>
      {scene_markup}
      <div data-testid="pixsembly-data-mode">{{String(PIXSEMBLY_DATA_ACCESS.mode ?? "none")}}</div>
      <div data-testid="pixsembly-data-status" role="status">{{dataStatus}}</div>
      <pre data-testid="pixsembly-data-value">{{dataValue == null ? "" : JSON.stringify(dataValue)}}</pre>
      {{dataError && <div data-testid="pixsembly-data-error" role="alert">{{dataError}}</div>}}
      {image_markup}
      {state_markup}
      <nav aria-label="Page actions">{''.join(interaction_markup)}</nav>
      {motion_markup}
    </section>
  </main>;
}}
'''
            components.append(component_source)
            route_items.append(f"<Route path={json_literal(route_value)} element={{<{component} />}} />")
            requirement_map[page_requirement] = ["src/App.tsx"]
            route_map[page_requirement] = route_value
            entrypoint_map[page_requirement] = f"route:{route_value}"

        for record in all_records:
            identifier = str(record.get("requirement_id", ""))
            requirement_map[identifier] = ["src/App.tsx"]
            page = record.get("page")
            if isinstance(page, dict):
                route_value = str(page.get("route", "/"))
                route_map.setdefault(identifier, route_value)
                entrypoint_map.setdefault(identifier, f"route:{route_value}")

        app = (
            "import { BrowserRouter, Routes, Route, useNavigate } from 'react-router-dom';\n"
            "import { useEffect, useRef, useState } from 'react';\n"
            "import './pixsembly.css';\n\n"
            f"const PIXSEMBLY_DESIGN_VERSION = {json_literal(metadata['design_version'])};\n"
            f"const PIXSEMBLY_DATA_ACCESS = {json_literal(data_access)};\n\n"
            f"const PIXSEMBLY_PAGE_SPECS = {json_literal(metadata.get('page_specs', {}))};\n\n"
            + "\n".join(components)
            + "\nexport default function App() {\n  return <BrowserRouter><Routes>\n    "
            + "\n    ".join(route_items)
            + "\n  </Routes></BrowserRouter>;\n}\n"
        )
        main = (
            "import React from 'react';\n"
            "import { createRoot } from 'react-dom/client';\n"
            "import App from './App';\n\n"
            + ("import './pixsembly-scene.js';\n" if scene_data else "")
            + "createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>);\n"
        )
        css = (
            _css_from_tokens(metadata.get("tokens"))
            + scene_css()
            + font_face_css(metadata.get("font_faces"))
            + ":root { color: #17202a; background: #fff; }\n"
            "html, body, #root { margin: 0; min-height: 100%; }\n"
            "main { min-height: 100vh; padding: 2rem; box-sizing: border-box; }\n"
            ".pixsembly-page-spec { display: grid; gap: 1rem; }\n"
            "[hidden] { display: none !important; }\n"
            "button:focus-visible, [tabindex='-1']:focus-visible { outline: 3px solid #155eef; outline-offset: 3px; }\n"
            ".pixsembly-motion { animation-name: pixsembly-fade; animation-fill-mode: both; }\n"
            ".pixsembly-motion-static { animation: none !important; }\n"
            "@keyframes pixsembly-fade { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }\n"
            "@media (prefers-reduced-motion: reduce) { *, *::before, *::after { animation-duration: 0.001ms !important; animation-iteration-count: 1 !important; transition-duration: 0.001ms !important; } }\n"
            "@media (max-width: 768px) { main { padding: 1rem; } nav { display: grid; gap: .5rem; } }\n"
            + "".join(responsive_rules)
        )
        files = {
            Path("index.html"): '<!doctype html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>Pixsembly page</title></head><body><div id="root"></div><script type="module" src="/src/main.tsx"></script></body></html>\n',
            Path("src/App.tsx"): app,
            Path("src/main.tsx"): main,
            Path("src/pixsembly.css"): css,
        }
        if scene_data:
            files[Path("src/pixsembly-scene.js")] = scene_runtime_source(scene_data)
        written = _write_candidate_files(root, root, files, initialized=initialized)
        result = {
            "status": "candidate" if initialized else "passed",
            "files": written,
            "candidate_files": written,
            "write_plan_files": {relative.as_posix(): str(path) for relative, path in zip(files, written)},
            "routes": [page.get("route", "/") for page in records],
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


def _css_from_tokens(tokens: Any) -> str:
    """Keep adapter output valid if token data contains non-CSS values."""

    try:
        return css_from_tokens(tokens)
    except (TypeError, ValueError):
        return ""


__all__ = ["ReactAdapter"]
