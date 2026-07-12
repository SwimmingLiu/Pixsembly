#!/usr/bin/env python3
"""Execute the authentic offline Aurora Weather public-skill workflow."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "examples/aurora-weather"
SENTINEL = ".pixsembly-aurora-case-owned"
SKILLS = ("using-pixsembly", "writing-design-prompts", "generating-ui-mockups", "planning-image-assets",
          "writing-asset-prompts", "generating-image-assets", "preparing-transparent-assets",
          "extracting-ui-ir", "validating-ui-ir", "generating-frontend", "verifying-visual-fidelity")


def sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_output(path: Path) -> Path:
    path = path.expanduser().absolute()
    if path.is_symlink(): raise RuntimeError("output must not be a symlink")
    if path.exists() and any(path.iterdir()):
        sentinel = path / SENTINEL
        if not sentinel.is_file() or sentinel.read_text(encoding="utf-8") != "aurora-weather-v1\n":
            raise RuntimeError("refusing nonempty unowned output")
        resolved = path.resolve(); parent = resolved.parent
        if resolved == parent or resolved == Path("/"): raise RuntimeError("unsafe output")
        shutil.rmtree(resolved)
    path.mkdir(parents=True, exist_ok=True)
    (path / SENTINEL).write_text("aurora-weather-v1\n", encoding="utf-8")
    return path.resolve()


class Workflow:
    def __init__(self, root: Path):
        self.root = root; self.ledger = {skill: {"skill": skill, "commands": [], "artifacts": []} for skill in SKILLS}

    def command(self, skill: str, argv: list[object], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        command = [str(item) for item in argv]
        process_env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "tests/fakes"), *sys.path]), **(env or {})}
        result = subprocess.run(command, cwd=cwd, env=process_env, text=True, capture_output=True)
        logged = list(command)
        if "--api-key" in logged: logged[logged.index("--api-key") + 1] = "******"
        self.ledger[skill]["commands"].append({"argv": logged, "exit_code": result.returncode,
                                                "stdout_sha256": hashlib.sha256(result.stdout.encode()).hexdigest(),
                                                "stderr_sha256": hashlib.sha256(result.stderr.encode()).hexdigest()})
        if result.returncode: raise RuntimeError(f"command failed: {command!r}: {result.stderr}")
        return result

    def artifact(self, skill: str, path: Path) -> None:
        if not path.is_file(): raise RuntimeError(f"missing owner artifact: {path}")
        self.ledger[skill]["artifacts"].append({"path": path.relative_to(self.root).as_posix()})


def script(relative: str) -> str: return str(ROOT / relative)


def fake_provider():
    spec = importlib.util.spec_from_file_location("aurora_fake", ROOT / "tests/fakes/fake_image_provider.py")
    module = importlib.util.module_from_spec(spec); assert spec.loader is not None; spec.loader.exec_module(module); return module


def chrome_path() -> str:
    candidates = (os.environ.get("PIXSEMBLY_CHROME", ""), "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Chromium.app/Contents/MacOS/Chromium")
    found = next((item for item in candidates if item and Path(item).is_file()), "")
    if not found: raise RuntimeError("local Chrome/Chromium unavailable")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument("--output", type=Path, required=True); args = parser.parse_args()
    out = prepare_output(args.output); flow = Workflow(out); py = sys.executable
    requirement = out / "requirement.json"; candidates = out / "candidates.json"
    shutil.copyfile(CASE / "requirement.json", requirement); shutil.copyfile(CASE / "candidates.json", candidates)

    flow.command("writing-design-prompts", [py, script("skills/writing-design-prompts/scripts/design_prompts.py"), "init", requirement, "--project-root", out])
    flow.command("writing-design-prompts", [py, script("skills/writing-design-prompts/scripts/design_prompts.py"), "write-prompts", "--project-root", out])
    flow.artifact("writing-design-prompts", out / ".pixsembly/design/brief.json"); flow.artifact("writing-design-prompts", out / ".pixsembly/design/prompts/home.md")

    fake = fake_provider()
    with fake.serve(CASE / "mockup.png") as (url, mockup_calls):
        env = {"OPENAI_SUB_BASE_URL": url, "OPENAI_SUB_KEY": "local-fixture-key"}
        flow.command("generating-ui-mockups", [py, script("skills/generating-ui-mockups/scripts/generate_image.py"), "generate-set",
            "--project-root", out, "--screen", "home", "--revision", "1", "--provider", "right-code", "--model", "fake-image"], env=env)
    mockup = out / ".pixsembly/design/mockups/home/1.png"; design_manifest = out / ".pixsembly/design/manifest.json"
    flow.artifact("generating-ui-mockups", mockup); flow.artifact("generating-ui-mockups", design_manifest)
    flow.command("using-pixsembly", [py, script("skills/using-pixsembly/scripts/pixsembly_state.py"), "approve", out, "design", "--approved-by", "user"])
    flow.command("using-pixsembly", [py, script("skills/using-pixsembly/scripts/pixsembly_state.py"), "next", out])
    flow.artifact("using-pixsembly", design_manifest)

    planner = script("skills/planning-image-assets/scripts/asset_plan.py")
    for command in ([py, planner, "init", "--project-root", out, "--project-name", "Aurora Weather", "--screen", f"home={mockup}"],
                    [py, planner, "propose", "--project-root", out, "--candidates", candidates, "--include", "aurora-hero"],
                    [py, planner, "review", "--project-root", out, "--confirm", "aurora-hero"],
                    [py, planner, "crop-refs", "--project-root", out]):
        flow.command("planning-image-assets", command)
    plan = out / ".pixsembly/assets/assets-plan.json"; crop = out / ".pixsembly/assets/refs/home/aurora-hero-crop.png"; assets_manifest = out / ".pixsembly/assets/manifest.json"
    for path in (plan, crop, assets_manifest): flow.artifact("planning-image-assets", path)
    flow.command("using-pixsembly", [py, script("skills/using-pixsembly/scripts/pixsembly_state.py"), "automatic", out])

    flow.command("writing-asset-prompts", [py, script("skills/writing-asset-prompts/scripts/asset_prompts.py"), "write-prompts", "--project-root", out, "--key-color", "#ff00ff"])
    prompt = out / ".pixsembly/assets/prompts/home/aurora-hero.r1.md"; contract = out / ".pixsembly/assets/background-contracts/home/aurora-hero.r1.json"
    flow.artifact("writing-asset-prompts", prompt); flow.artifact("writing-asset-prompts", contract)

    with fake.serve(CASE / "fake-provider-output.png") as (url, asset_calls):
        flow.command("generating-image-assets", [py, script("skills/generating-image-assets/scripts/generate_assets.py"), "generate-assets",
            "--project-root", out, "--provider", "right-code", "--model", "fake-image", "--api-key", "local-fixture-key", "--base-url", url])
    with fake.serve(CASE / "fake-provider-output.png") as (url, resume_calls):
        flow.command("generating-image-assets", [py, script("skills/generating-image-assets/scripts/generate_assets.py"), "generate-assets",
            "--project-root", out, "--provider", "right-code", "--model", "fake-image", "--api-key", "local-fixture-key", "--base-url", url])
    raw = out / ".pixsembly/assets/raw/home/aurora-hero.png"; raw_meta = raw.with_suffix(".png.json")
    flow.artifact("generating-image-assets", raw); flow.artifact("generating-image-assets", raw_meta)
    flow.command("preparing-transparent-assets", [py, script("skills/preparing-transparent-assets/scripts/prepare_image_asset.py"), "prepare-assets", "--project-root", out])
    prepared = out / ".pixsembly/assets/prepared/home/aurora-hero.png"; flow.artifact("preparing-transparent-assets", prepared)

    template = (CASE / "expected/ui-ir-candidate.json").read_text(encoding="utf-8")
    candidate_path = out / "ui-ir-candidate.json"
    candidate_path.write_text(template.replace("__MOCKUP_CHECKSUM__", sha(mockup)).replace("__PREPARED_CHECKSUM__", sha(prepared)), encoding="utf-8")
    flow.command("extracting-ui-ir", [py, script("skills/extracting-ui-ir/scripts/write_ui_ir.py"), "--project-root", out, "--candidate", candidate_path, "--screen-id", "home"])
    ui_ir = out / ".pixsembly/ui-ir/screens/home.json"; flow.artifact("extracting-ui-ir", ui_ir)
    flow.command("validating-ui-ir", [py, script("skills/validating-ui-ir/scripts/validate_ui_ir.py"), "--project-root", out, "--ui-ir", ui_ir, "--screen-id", "home"])
    ui_validation = out / ".pixsembly/ui-ir/validation/home.json"; flow.artifact("validating-ui-ir", ui_validation); flow.artifact("validating-ui-ir", out / ".pixsembly/ui-ir/manifest.json")

    frontend_script = script("skills/generating-frontend/scripts/generate_frontend.py")
    flow.command("generating-frontend", [py, frontend_script, ui_ir, out, "--adapter", "html"])
    index = out / "index.html"; flow.artifact("generating-frontend", index); flow.artifact("generating-frontend", out / ".pixsembly/frontend/manifest.json")
    capture = script("skills/verifying-visual-fidelity/scripts/capture_page.sh"); compare = script("skills/verifying-visual-fidelity/scripts/compare_mockup.py")
    chrome_env = {"PIXSEMBLY_CHROME": chrome_path()}; runs = out / ".pixsembly/verification/runs"
    baseline_png = runs / "render/candidate.png"
    flow.command("verifying-visual-fidelity", [capture, index.as_uri(), "800x600", baseline_png], cwd=out, env=chrome_env)
    flow.command("verifying-visual-fidelity", [py, compare, mockup, baseline_png, "--output-dir", runs / "baseline"], cwd=out)
    shift_input = out / "shift-input.json"; shift_input.write_text('{"styles":{"aurora-home":{"transform":"translateX(24px)"}}}\n')
    flow.command("generating-frontend", [py, frontend_script, ui_ir, out, "--adapter", "html", "--corrections", shift_input, "--overwrite"])
    shifted_png = runs / "shifted-render/candidate.png"
    flow.command("verifying-visual-fidelity", [capture, index.as_uri(), "800x600", shifted_png], cwd=out, env=chrome_env)
    flow.command("verifying-visual-fidelity", [py, compare, mockup, shifted_png, "--output-dir", runs / "shift"], cwd=out)
    correction_route = flow.command("using-pixsembly", [py, script("skills/using-pixsembly/scripts/pixsembly_state.py"), "next", out])
    correction_file = out / json.loads(correction_route.stdout)["correction_file"]
    flow.command("generating-frontend", [py, frontend_script, ui_ir, out, "--adapter", "html", "--corrections", correction_file, "--overwrite"])
    corrected_png = runs / "corrected-render/candidate.png"
    flow.command("verifying-visual-fidelity", [capture, index.as_uri(), "800x600", corrected_png], cwd=out, env=chrome_env)
    flow.command("verifying-visual-fidelity", [py, compare, mockup, corrected_png, "--output-dir", runs / "corrected"], cwd=out)
    stop_path = out / ".pixsembly/verification/loop-decision.json"
    flow.command("verifying-visual-fidelity", [py, script("skills/verifying-visual-fidelity/scripts/verification_loop.py"),
        "--report", runs / "shift/report.json", "--report", runs / "corrected/report.json", "--max-iterations", "2", "--threshold", "1.0", "--output", stop_path])
    for path in (baseline_png, runs / "baseline/report.json", shifted_png, runs / "shift/corrections.json", corrected_png, runs / "corrected/report.json", stop_path):
        flow.artifact("verifying-visual-fidelity", path)

    calls_path = out / "provider-calls.json"; calls_path.write_text(json.dumps({"mockup": mockup_calls, "asset_generation": asset_calls, "resume": resume_calls}, indent=2) + "\n")
    for entry in flow.ledger.values():
        for item in entry["artifacts"]:
            item["checksum"] = sha(out / item["path"])
    report = {"ledger": list(flow.ledger.values()), "provider_calls_path": calls_path.name,
              "visual_scores": [json.loads((runs / name / "report.json").read_text())["score"] for name in ("baseline", "shift", "corrected")],
              "stop": json.loads(stop_path.read_text())}
    (out / "case-report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2)); return 0


if __name__ == "__main__": raise SystemExit(main())
