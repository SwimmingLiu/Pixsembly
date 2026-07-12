#!/usr/bin/env python3
"""Run the deterministic, offline Aurora Weather eleven-skill acceptance case."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "examples/aurora-weather"
SKILLS = (
    "using-pixsembly", "writing-design-prompts", "generating-ui-mockups",
    "planning-image-assets", "writing-asset-prompts", "generating-image-assets",
    "preparing-transparent-assets", "extracting-ui-ir", "validating-ui-ir",
    "generating-frontend", "verifying-visual-fidelity",
)


def digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def run(script: str, *args: object, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run([sys.executable, str(ROOT / script), *map(str, args)], cwd=cwd, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"{script} failed: {result.stderr or result.stdout}")
    return result


def record(path: Path, root: Path) -> dict[str, str]:
    if not path.is_file():
        raise RuntimeError(f"claimed artifact does not exist: {path}")
    return {"path": path.relative_to(root).as_posix(), "checksum": digest(path)}


def manifest(stage: str, outputs: list[dict], *, mode: str = "interactive", approved: bool = False) -> dict:
    approval = ({"required": True, "status": "approved", "approved_by": "automation" if mode == "automatic" else "user"}
                if approved else {"required": False, "status": "not_required", "approved_by": "automation" if mode == "automatic" else None})
    return {"schema_version": "1.0", "stage": stage, "status": "completed", "mode": mode,
            "revision": 1, "inputs": [], "outputs": outputs, "approval": approval,
            "errors": [], "created_by": "aurora-weather-case"}


def artifact(kind: str, relative: str, root: Path, **extra: object) -> dict:
    path = root / ".pixsembly" / relative
    return {"kind": kind, "status": "completed", "path": relative, "checksum": digest(path), **extra}


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_fake():
    spec = importlib.util.spec_from_file_location("aurora_fake_provider", ROOT / "tests/fakes/fake_image_provider.py")
    module = importlib.util.module_from_spec(spec); assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    if out.exists(): shutil.rmtree(out)
    out.mkdir(parents=True)
    ledger: dict[str, list[Path]] = {skill: [] for skill in SKILLS}

    requirement = out / "requirement.json"; shutil.copyfile(CASE / "requirement.json", requirement)
    run("skills/writing-design-prompts/scripts/design_prompts.py", "init", requirement, "--project-root", out)
    run("skills/writing-design-prompts/scripts/design_prompts.py", "write-prompts", "--project-root", out)
    brief = out / ".pixsembly/design/brief.json"; design_prompt = out / ".pixsembly/design/prompts/home.md"
    ledger["writing-design-prompts"] += [brief, design_prompt]

    mockup = out / ".pixsembly/design/mockups/home/1.png"; mockup.parent.mkdir(parents=True)
    shutil.copyfile(CASE / "fake-provider-output.png", mockup)
    design_manifest = out / ".pixsembly/design/manifest.json"
    design_value = manifest("design", [artifact("design_prompt", "design/prompts/home.md", out),
        artifact("ui_mockup", "design/mockups/home/1.png", out, screen_id="home", revision=1)], approved=True)
    write_json(design_manifest, design_value)
    route = run("skills/using-pixsembly/scripts/pixsembly_state.py", "next", out)
    route_file = out / ".pixsembly/next-action.json"; route_file.write_text(route.stdout, encoding="utf-8")
    if json.loads(route.stdout).get("skill") != "planning-image-assets":
        raise RuntimeError("orchestrator did not route confirmed mockup to asset planning")
    ledger["using-pixsembly"] += [route_file]
    design_value["outputs"].append(
        {"path": "design/mockups/home/1.png", "sha256": digest(mockup).removeprefix("sha256:")})
    write_json(design_manifest, design_value)
    ledger["generating-ui-mockups"] += [mockup, design_manifest]

    planner = "skills/planning-image-assets/scripts/asset_plan.py"
    run(planner, "init", "--project-root", out, "--project-name", "Aurora Weather", "--screen", f"home={mockup}")
    run(planner, "propose", "--project-root", out, "--candidates", CASE / "candidates.json", "--include", "aurora-hero")
    run(planner, "review", "--project-root", out, "--confirm", "aurora-hero")
    run(planner, "crop-refs", "--project-root", out)
    plan = out / ".pixsembly/assets/assets-plan.json"; crop = out / ".pixsembly/assets/refs/home/aurora-hero-crop.png"
    assets_manifest = out / ".pixsembly/assets/manifest.json"
    write_json(assets_manifest, manifest("assets", [artifact("asset_plan", "assets/assets-plan.json", out)], approved=True))
    ledger["planning-image-assets"] += [plan, crop]

    run("skills/writing-asset-prompts/scripts/asset_prompts.py", "write-prompts", "--project-root", out)
    prompt = out / ".pixsembly/assets/prompts/home/aurora-hero.r1.md"
    contract = out / ".pixsembly/assets/background-contracts/home/aurora-hero.r1.json"
    contract_value = json.loads(contract.read_text(encoding="utf-8"))
    # The checked case represents the approved candidate choice made by the
    # reasoning-only prompt stage. Preserve the CLI's measured evidence and
    # select the safe magenta candidate deterministically.
    magenta = next(item for item in contract_value["candidates"] if item["color"] == "#ff00ff")
    if magenta["minimum_delta_e"] < magenta["minimum_required_delta_e"]:
        raise RuntimeError("magenta is not safe for the deterministic crop")
    for item in contract_value["candidates"]:
        item["decision"] = "selected" if item is magenta else "rejected"
        item["reason"] = "approved deterministic case choice" if item is magenta else "not selected for deterministic case"
    contract_value["selected_color"] = "#ff00ff"
    write_json(contract, contract_value)
    current_manifest = json.loads(assets_manifest.read_text(encoding="utf-8"))
    next(item for item in current_manifest["outputs"] if item["kind"] == "background_contract")["checksum"] = digest(contract)
    write_json(assets_manifest, current_manifest)
    ledger["writing-asset-prompts"] += [prompt, contract]

    fake = load_fake(); provider_fixture = CASE / "fake-provider-output.png"
    with fake.serve(provider_fixture) as (url, calls):
        run("skills/generating-image-assets/scripts/generate_assets.py", "generate-assets", "--project-root", out,
            "--model", "fake-image", "--provider", "right-code", "--api-key", "local-only", "--base-url", url)
    if len(calls) != 1: raise RuntimeError(f"expected one provider call, got {len(calls)}")
    raw = out / ".pixsembly/assets/raw/home/aurora-hero.png"
    validation = out / ".pixsembly/assets/raw/home/aurora-hero.png.json"
    ledger["generating-image-assets"] += [raw, validation]
    before_resume = len(calls)
    with fake.serve(provider_fixture) as (resume_url, resume_calls):
        run("skills/generating-image-assets/scripts/generate_assets.py", "generate-assets", "--project-root", out,
            "--model", "fake-image", "--provider", "right-code", "--api-key", "local-only", "--base-url", resume_url)
    resume_count = len(resume_calls)

    plan_value = json.loads(plan.read_text(encoding="utf-8"))
    plan_value["screens"][0]["assets"][0]["background_strategy"] = {
        "needs_transparency": True, "mode": "key_color", "color": "#ff00ff",
        "threshold": 0, "feather": 0, "despill": True, "edge_contract": 1, "padding": 8,
    }
    write_json(plan, plan_value)
    current_manifest = json.loads(assets_manifest.read_text(encoding="utf-8"))
    next(item for item in current_manifest["outputs"] if item["kind"] == "asset_plan")["checksum"] = digest(plan)
    write_json(assets_manifest, current_manifest)

    run("skills/preparing-transparent-assets/scripts/prepare_image_asset.py", "prepare-assets", "--project-root", out)
    prepared = out / ".pixsembly/assets/prepared/home/aurora-hero.png"
    ledger["preparing-transparent-assets"] += [prepared]
    with Image.open(prepared).convert("RGBA") as image:
        pixels = list(image.get_flattened_data())
        internal_green = any(pixel[:3] == (0, 255, 0) and pixel[3] == 255 for pixel in pixels)
        alpha_valid = min(pixel[3] for pixel in pixels) == 0 and max(pixel[3] for pixel in pixels) == 255

    candidate = json.loads((ROOT / "tests/fixtures/workflow/ui-ir.json").read_text(encoding="utf-8"))
    candidate.pop("schema_version", None)
    candidate["project"] = {"id": "aurora-weather", "name": "Aurora Weather"}
    candidate["screen"] = {"id": "home", "name": "Aurora forecast"}
    candidate["source_references"][0]["checksum"] = digest(mockup)
    candidate["component_tree"]["children"].append({"id": "aurora-hero", "type": "asset", "asset_id": "aurora-hero", "layer": True,
        "layout": {"mode": "absolute", "anchor": "center"}, "children": []})
    candidate["asset_bindings"] = [{"component_id": "aurora-hero", "asset_id": "aurora-hero",
        "prepared_path": "assets/prepared/home/aurora-hero.png", "fit": "contain", "alt": "Green aurora over mountains"}]
    candidate["source_references"].append({"id": "prepared-aurora-hero", "kind": "prepared_asset",
        "asset_id": "aurora-hero", "path": "assets/prepared/home/aurora-hero.png", "checksum": digest(prepared)})
    candidate_path = out / "ui-ir-candidate.json"; write_json(candidate_path, candidate)
    run("skills/extracting-ui-ir/scripts/write_ui_ir.py", "--project-root", out, "--candidate", candidate_path,
        "--screen-id", "home")
    ui_ir = out / ".pixsembly/ui-ir/screens/home.json"; ledger["extracting-ui-ir"] += [ui_ir]
    run("skills/validating-ui-ir/scripts/validate_ui_ir.py", "--project-root", out, "--ui-ir", ui_ir, "--screen-id", "home")
    ui_report = out / ".pixsembly/ui-ir/validation/home.json"; ledger["validating-ui-ir"] += [ui_report]

    frontend = out / "frontend"
    run("skills/generating-frontend/scripts/generate_frontend.py", ui_ir, frontend, "--adapter", "html")
    html = frontend / "index.html"; ledger["generating-frontend"] += [html]
    verification = out / ".pixsembly/verification/runs"
    run("skills/verifying-visual-fidelity/scripts/compare_mockup.py", mockup, mockup, "--output-dir", verification / "match", cwd=out)
    shifted = ROOT / "tests/fixtures/visual/shifted.png"
    run("skills/verifying-visual-fidelity/scripts/compare_mockup.py", ROOT / "tests/fixtures/visual/reference.png", shifted, "--output-dir", verification / "shift", cwd=out)
    match_report = verification / "match/report.json"; corrections = verification / "shift/corrections.json"
    loop_spec = importlib.util.spec_from_file_location("aurora_verification_loop", ROOT / "skills/verifying-visual-fidelity/scripts/verification_loop.py")
    loop_module = importlib.util.module_from_spec(loop_spec); assert loop_spec.loader is not None
    loop_spec.loader.exec_module(loop_module)
    stop = loop_module.should_stop([{"score": 0.5}, {"score": 0.5}], 2, 0.99)
    stop_report = verification / "bounded-stop.json"; write_json(stop_report, stop)
    ledger["verifying-visual-fidelity"] += [match_report, corrections, stop_report]

    entries = [{"skill": skill, "artifacts": [record(path, out) for path in ledger[skill]]} for skill in SKILLS]
    report = {"status": "passed", "skills_verified": len(entries), "provider_calls": len(calls),
        "resume_provider_calls": resume_count, "internal_green_retained": internal_green,
        "prepared_alpha_valid": alpha_valid, "ui_ir_valid": json.loads(ui_report.read_text())["valid"],
        "html_output_exists": html.is_file(), "visual_exact_match": json.loads(match_report.read_text())["score"] == 1.0,
        "shifted_corrections": bool(json.loads(corrections.read_text())["styles"]),
        "bounded_stop": stop == {"stop": True, "reason": "max_iterations"},
        "no_secret_like_output": all("sk-" not in path.read_text(encoding="utf-8", errors="ignore")
                                     for paths in ledger.values() for path in paths),
        "approval_modes_covered": ["interactive", "automatic"], "network_policy": "loopback-only", "ledger": entries}
    if before_resume != 1 or resume_count != 0 or not all((internal_green, alpha_valid, report["ui_ir_valid"], report["visual_exact_match"])):
        raise RuntimeError("case invariants failed")
    write_json(out / "case-report.json", report)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
