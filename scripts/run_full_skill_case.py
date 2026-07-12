#!/usr/bin/env python3
"""Execute the authentic offline Aurora Weather public-skill workflow."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import ipaddress
import stat
import socketserver
import threading
import tempfile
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
CHROME_SANDBOX_PROFILE = ('(version 1)(allow default)(deny network*)'
    '(allow network-bind)'
    '(allow network-outbound (remote ip "localhost:*"))'
    '(allow network-inbound (local ip "localhost:*"))')


def sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_output(path: Path) -> Path:
    path = path.expanduser().absolute()
    if path.parts[1:2] == ("tmp",) and Path("/tmp").is_symlink():
        info = os.lstat("/tmp")
        if info.st_uid != 0 or not stat.S_ISLNK(info.st_mode) or os.readlink("/tmp") != "private/tmp":
            raise RuntimeError("untrusted /tmp alias")
        path = Path("/private/tmp", *path.parts[2:])
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    descriptors = [os.open("/", flags)]; identities = []
    created = False
    try:
        current = descriptors[0]
        for part in path.parts[1:-1]:
            current = os.open(part, flags, dir_fd=current); descriptors.append(current)
            info = os.fstat(current); identities.append((info.st_dev, info.st_ino))
        try: leaf = os.open(path.name, flags, dir_fd=current)
        except FileNotFoundError:
            os.mkdir(path.name, 0o755, dir_fd=current); created = True
            leaf = os.open(path.name, flags, dir_fd=current)
        descriptors.append(leaf)
        if os.listdir(leaf): raise RuntimeError("refusing nonempty output")
        verify = os.open("/", flags)
        try:
            for index, part in enumerate(path.parts[1:-1]):
                next_fd = os.open(part, flags, dir_fd=verify); os.close(verify); verify = next_fd
                info = os.fstat(verify)
                if identities[index] != (info.st_dev, info.st_ino): raise RuntimeError("output ancestor changed during setup")
        except OSError as error: raise RuntimeError("output ancestor changed during setup") from error
        finally: os.close(verify)
        sentinel = os.open(SENTINEL, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=leaf)
        try: os.write(sentinel, b"aurora-weather-v1\n"); os.fsync(sentinel)
        finally: os.close(sentinel)
    except Exception:
        if created:
            try: os.rmdir(path.name, dir_fd=descriptors[-2])
            except OSError: pass
        raise
    finally:
        for descriptor in reversed(descriptors): os.close(descriptor)
    return path


def _endpoint_host(value: str) -> str | None:
    value = value.strip()
    if value.startswith("[") and "]:" in value: return value[1:value.index("]")]
    if value.count(":") == 1: return value.rsplit(":", 1)[0]
    try: ipaddress.ip_address(value); return value
    except ValueError: return None


def audit_chrome_netlog(value: object) -> list[dict[str, object]]:
    events = value.get("events", []) if isinstance(value, dict) else []
    source_errors: dict[object, int] = {}
    for event in events:
        if not isinstance(event, dict): continue
        params = event.get("params", {}); source = event.get("source", {})
        if isinstance(params, dict) and isinstance(params.get("net_error"), int):
            source_errors[source.get("id")] = params["net_error"]
    blocked: dict[str, int] = {}
    for event in events:
        if not isinstance(event, dict): continue
        params = event.get("params", {}); source = event.get("source", {})
        if not isinstance(params, dict): continue
        for key in ("remote_endpoint", "peer_address", "address"):
            item = params.get(key)
            if not isinstance(item, str): continue
            host = _endpoint_host(item)
            if host is None: continue
            try: allowed = ipaddress.ip_address(host).is_loopback
            except ValueError: allowed = host in {"localhost", ""}
            if allowed: continue
            error = params.get("net_error", source_errors.get(source.get("id")))
            if not isinstance(error, int) or error >= 0:
                raise RuntimeError(f"Chrome observed non-loopback endpoint without blocking error: {item}")
            blocked[item] = error
    return [{"address": address, "net_error": error, "blocked_by": "os_network_sandbox"}
            for address, error in sorted(blocked.items())]


class Workflow:
    def __init__(self, root: Path):
        self.root = root; self.sequence = 0; self.state: dict[str, str] = {}
        self.ledger = {skill: {"skill": skill, "commands": [], "artifacts": []} for skill in ("orchestration-input", *SKILLS)
        }

    def snapshot_paths(self, paths: list[Path]) -> list[dict[str, object]]:
        self.sequence += 1; produced = []
        for path in paths:
            if not path.is_file(): continue
            relative = path.relative_to(self.root).as_posix(); checksum = sha(path)
            if self.state.get(relative) == checksum: continue
            snapshot = self.root / ".pixsembly-audit" / f"{self.sequence:04d}" / relative
            snapshot.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(path, snapshot)
            revision = None
            if path.name == "manifest.json":
                try: revision = json.loads(path.read_text(encoding="utf-8")).get("revision")
                except (OSError, json.JSONDecodeError): pass
            produced.append({"path": relative, "checksum": checksum, "revision": revision,
                             "snapshot_path": snapshot.relative_to(self.root).as_posix(), "snapshot_checksum": sha(snapshot)})
            self.state[relative] = checksum
        return produced

    def orchestration(self, paths: list[Path]) -> None:
        self.ledger["orchestration-input"]["artifacts"].extend(self.snapshot_paths(paths))

    def command(self, skill: str, argv: list[object], expected: list[Path], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        command = [str(item) for item in argv]
        process_env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "tests/fakes"), *sys.path]), **(env or {})}
        result = subprocess.run(command, cwd=cwd, env=process_env, text=True, capture_output=True)
        logged = list(command)
        if "--api-key" in logged: logged[logged.index("--api-key") + 1] = "******"
        produced = self.snapshot_paths(expected)
        self.ledger[skill]["commands"].append({"argv": logged, "exit_code": result.returncode, "produced": produced,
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


def start_deny_proxy() -> tuple[socketserver.TCPServer, str, list[str]]:
    attempts: list[str] = []
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            line = self.rfile.readline(8192).decode("latin-1", errors="replace").strip()
            attempts.append(line)
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"127.0.0.1:{server.server_address[1]}", attempts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument("--output", type=Path, required=True); args = parser.parse_args()
    out = prepare_output(args.output); flow = Workflow(out); py = sys.executable
    requirement = out / "requirement.json"; candidates = out / "candidates.json"
    shutil.copyfile(CASE / "requirement.json", requirement); shutil.copyfile(CASE / "candidates.json", candidates)
    flow.orchestration([out / SENTINEL, requirement, candidates])

    flow.command("writing-design-prompts", [py, script("skills/writing-design-prompts/scripts/design_prompts.py"), "init", requirement, "--project-root", out], [out / ".pixsembly/design/brief.json"])
    flow.command("writing-design-prompts", [py, script("skills/writing-design-prompts/scripts/design_prompts.py"), "write-prompts", "--project-root", out], [out / ".pixsembly/design/prompts/home.md"])
    flow.artifact("writing-design-prompts", out / ".pixsembly/design/brief.json"); flow.artifact("writing-design-prompts", out / ".pixsembly/design/prompts/home.md")

    fake = fake_provider()
    with fake.serve(CASE / "mockup.png") as (url, mockup_calls):
        env = {"OPENAI_SUB_BASE_URL": url, "OPENAI_SUB_KEY": "local-fixture-key"}
        flow.command("generating-ui-mockups", [py, script("skills/generating-ui-mockups/scripts/generate_image.py"), "generate-set",
            "--project-root", out, "--screen", "home", "--revision", "1", "--provider", "right-code", "--model", "fake-image"],
            [out / ".pixsembly/design/mockups/home/1.png", out / ".pixsembly/design/manifest.json"], env=env)
    mockup = out / ".pixsembly/design/mockups/home/1.png"; design_manifest = out / ".pixsembly/design/manifest.json"
    flow.artifact("generating-ui-mockups", mockup); flow.artifact("generating-ui-mockups", design_manifest)
    flow.command("using-pixsembly", [py, script("skills/using-pixsembly/scripts/pixsembly_state.py"), "approve", out, "design", "--approved-by", "user"], [design_manifest])
    flow.command("using-pixsembly", [py, script("skills/using-pixsembly/scripts/pixsembly_state.py"), "next", out], [])
    flow.artifact("using-pixsembly", design_manifest)

    planner = script("skills/planning-image-assets/scripts/asset_plan.py")
    plan = out / ".pixsembly/assets/assets-plan.json"; crop = out / ".pixsembly/assets/refs/home/aurora-hero-crop.png"; assets_manifest = out / ".pixsembly/assets/manifest.json"
    for command in ([py, planner, "init", "--project-root", out, "--project-name", "Aurora Weather", "--screen", f"home={mockup}"],
                    [py, planner, "propose", "--project-root", out, "--candidates", candidates, "--include", "aurora-hero"],
                    [py, planner, "review", "--project-root", out, "--confirm", "aurora-hero"],
                    [py, planner, "crop-refs", "--project-root", out]):
        flow.command("planning-image-assets", command, [plan, crop, assets_manifest])
    for path in (plan, crop, assets_manifest): flow.artifact("planning-image-assets", path)
    flow.command("using-pixsembly", [py, script("skills/using-pixsembly/scripts/pixsembly_state.py"), "automatic", out], [assets_manifest])

    prompt = out / ".pixsembly/assets/prompts/home/aurora-hero.r1.md"; contract = out / ".pixsembly/assets/background-contracts/home/aurora-hero.r1.json"
    flow.command("writing-asset-prompts", [py, script("skills/writing-asset-prompts/scripts/asset_prompts.py"), "write-prompts", "--project-root", out, "--key-color", "#ff00ff"], [prompt, contract])
    flow.artifact("writing-asset-prompts", prompt); flow.artifact("writing-asset-prompts", contract)

    raw = out / ".pixsembly/assets/raw/home/aurora-hero.png"; raw_meta = raw.with_suffix(".png.json")
    with fake.serve(CASE / "fake-provider-output.png") as (url, asset_calls):
        flow.command("generating-image-assets", [py, script("skills/generating-image-assets/scripts/generate_assets.py"), "generate-assets",
            "--project-root", out, "--provider", "right-code", "--model", "fake-image", "--api-key", "local-fixture-key", "--base-url", url], [raw, raw_meta])
    with fake.serve(CASE / "fake-provider-output.png") as (url, resume_calls):
        flow.command("generating-image-assets", [py, script("skills/generating-image-assets/scripts/generate_assets.py"), "generate-assets",
            "--project-root", out, "--provider", "right-code", "--model", "fake-image", "--api-key", "local-fixture-key", "--base-url", url], [raw, raw_meta])
    flow.artifact("generating-image-assets", raw); flow.artifact("generating-image-assets", raw_meta)
    prepared = out / ".pixsembly/assets/prepared/home/aurora-hero.png"
    flow.command("preparing-transparent-assets", [py, script("skills/preparing-transparent-assets/scripts/prepare_image_asset.py"), "prepare-assets", "--project-root", out], [prepared])
    flow.artifact("preparing-transparent-assets", prepared)

    template = (CASE / "expected/ui-ir-candidate.json").read_text(encoding="utf-8")
    candidate_path = out / "ui-ir-candidate.json"
    candidate_path.write_text(template.replace("__MOCKUP_CHECKSUM__", sha(mockup)).replace("__PREPARED_CHECKSUM__", sha(prepared)), encoding="utf-8")
    flow.orchestration([candidate_path])
    ui_ir = out / ".pixsembly/ui-ir/screens/home.json"
    flow.command("extracting-ui-ir", [py, script("skills/extracting-ui-ir/scripts/write_ui_ir.py"), "--project-root", out, "--candidate", candidate_path, "--screen-id", "home"], [ui_ir])
    flow.artifact("extracting-ui-ir", ui_ir)
    ui_validation = out / ".pixsembly/ui-ir/validation/home.json"; ui_manifest = out / ".pixsembly/ui-ir/manifest.json"
    flow.command("validating-ui-ir", [py, script("skills/validating-ui-ir/scripts/validate_ui_ir.py"), "--project-root", out, "--ui-ir", ui_ir, "--screen-id", "home"], [ui_validation, ui_manifest])
    flow.artifact("validating-ui-ir", ui_validation); flow.artifact("validating-ui-ir", ui_manifest)

    frontend_script = script("skills/generating-frontend/scripts/generate_frontend.py")
    index = out / "index.html"; frontend_manifest = out / ".pixsembly/frontend/manifest.json"
    frontend_outputs = [index, out / "styles.css", frontend_manifest, out / ".pixsembly/frontend/generation-report.json",
                        out / ".pixsembly/frontend/evidence/index.html", out / ".pixsembly/frontend/evidence/styles.css"]
    flow.command("generating-frontend", [py, frontend_script, ui_ir, out, "--adapter", "html"], frontend_outputs)
    flow.artifact("generating-frontend", index); flow.artifact("generating-frontend", frontend_manifest)
    capture = script("skills/verifying-visual-fidelity/scripts/capture_page.sh"); compare = script("skills/verifying-visual-fidelity/scripts/compare_mockup.py")
    deny_proxy, proxy_address, proxy_attempts = start_deny_proxy()
    if not Path("/usr/bin/sandbox-exec").is_file(): raise RuntimeError("Chrome network confinement requires /usr/bin/sandbox-exec")
    blocked_external_attempts: list[dict[str, object]] = []; audited_proxy_attempts = 0
    chrome_profile = Path(tempfile.mkdtemp(prefix="pixsembly-chrome-profile-"))
    chrome_env = {"PIXSEMBLY_CHROME": chrome_path(), "PIXSEMBLY_PROXY_SERVER": proxy_address,
                  "PIXSEMBLY_CHROME_PROFILE": str(chrome_profile),
                  "PIXSEMBLY_SANDBOX_PROFILE": CHROME_SANDBOX_PROFILE}; runs = out / ".pixsembly/verification/runs"
    baseline_png = runs / "render/candidate.png"
    baseline_netlog = out / ".pixsembly/verification/baseline-netlog.json"
    flow.command("verifying-visual-fidelity", [capture, index.as_uri(), "800x600", baseline_png], [baseline_png, baseline_netlog], cwd=out, env={**chrome_env, "PIXSEMBLY_NETLOG": str(baseline_netlog)})
    blocked_external_attempts.extend(audit_chrome_netlog(json.loads(baseline_netlog.read_text(encoding="utf-8"))))
    blocked_external_attempts.extend({"address": attempt, "net_error": -403, "blocked_by": "loopback_deny_proxy"} for attempt in proxy_attempts[audited_proxy_attempts:]); audited_proxy_attempts = len(proxy_attempts)
    verification_manifest = out / ".pixsembly/verification/manifest.json"
    def comparison_outputs(name: str) -> list[Path]:
        return [runs / name / leaf for leaf in ("report.json", "diff.png", "candidate.png", "corrections.json", "heatmap.png")] + [verification_manifest]
    flow.command("verifying-visual-fidelity", [py, compare, mockup, baseline_png, "--output-dir", runs / "baseline"], comparison_outputs("baseline"), cwd=out)
    shift_input = out / "shift-input.json"; shift_input.write_text('{"styles":{"aurora-home":{"transform":"translateX(24px)"}}}\n')
    flow.orchestration([shift_input])
    flow.command("generating-frontend", [py, frontend_script, ui_ir, out, "--adapter", "html", "--corrections", shift_input, "--overwrite"], frontend_outputs)
    shifted_png = runs / "shifted-render/candidate.png"
    shifted_netlog = out / ".pixsembly/verification/shifted-netlog.json"
    flow.command("verifying-visual-fidelity", [capture, index.as_uri(), "800x600", shifted_png], [shifted_png, shifted_netlog], cwd=out, env={**chrome_env, "PIXSEMBLY_NETLOG": str(shifted_netlog)})
    blocked_external_attempts.extend(audit_chrome_netlog(json.loads(shifted_netlog.read_text(encoding="utf-8"))))
    blocked_external_attempts.extend({"address": attempt, "net_error": -403, "blocked_by": "loopback_deny_proxy"} for attempt in proxy_attempts[audited_proxy_attempts:]); audited_proxy_attempts = len(proxy_attempts)
    flow.command("verifying-visual-fidelity", [py, compare, mockup, shifted_png, "--output-dir", runs / "shift"], comparison_outputs("shift"), cwd=out)
    correction_route = flow.command("using-pixsembly", [py, script("skills/using-pixsembly/scripts/pixsembly_state.py"), "next", out], [])
    correction_file = out / json.loads(correction_route.stdout)["correction_file"]
    flow.command("generating-frontend", [py, frontend_script, ui_ir, out, "--adapter", "html", "--corrections", correction_file, "--overwrite"], frontend_outputs)
    corrected_png = runs / "corrected-render/candidate.png"
    corrected_netlog = out / ".pixsembly/verification/corrected-netlog.json"
    flow.command("verifying-visual-fidelity", [capture, index.as_uri(), "800x600", corrected_png], [corrected_png, corrected_netlog], cwd=out, env={**chrome_env, "PIXSEMBLY_NETLOG": str(corrected_netlog)})
    blocked_external_attempts.extend(audit_chrome_netlog(json.loads(corrected_netlog.read_text(encoding="utf-8"))))
    blocked_external_attempts.extend({"address": attempt, "net_error": -403, "blocked_by": "loopback_deny_proxy"} for attempt in proxy_attempts[audited_proxy_attempts:])
    deny_proxy.shutdown(); deny_proxy.server_close()
    shutil.rmtree(chrome_profile)
    flow.command("verifying-visual-fidelity", [py, compare, mockup, corrected_png, "--output-dir", runs / "corrected"], comparison_outputs("corrected"), cwd=out)
    stop_path = out / ".pixsembly/verification/loop-decision.json"
    flow.command("verifying-visual-fidelity", [py, script("skills/verifying-visual-fidelity/scripts/verification_loop.py"),
        "--report", runs / "shift/report.json", "--report", runs / "corrected/report.json", "--max-iterations", "2", "--threshold", "1.0", "--output", stop_path], [stop_path])
    for path in (baseline_png, runs / "baseline/report.json", shifted_png, runs / "shift/corrections.json", corrected_png, runs / "corrected/report.json", stop_path):
        flow.artifact("verifying-visual-fidelity", path)

    calls_path = out / "provider-calls.json"; calls_path.write_text(json.dumps({"mockup": mockup_calls, "asset_generation": asset_calls, "resume": resume_calls}, indent=2) + "\n")
    for entry in flow.ledger.values():
        for item in entry["artifacts"]:
            item["checksum"] = sha(out / item["path"])
    provider_accounting = {"provider_calls_total": len(mockup_calls) + len(asset_calls) + len(resume_calls),
        "asset_provider_calls": len(asset_calls), "mockup_provider_calls": len(mockup_calls), "resume_provider_calls": len(resume_calls)}
    report = {"ledger": list(flow.ledger.values()), "provider_calls_path": calls_path.name, "provider_accounting": provider_accounting,
              "network_accounting": {"sandbox_enforced": True, "successful_external_connections": 0,
                                     "blocked_external_attempts": blocked_external_attempts},
              "visual_scores": [json.loads((runs / name / "report.json").read_text())["score"] for name in ("baseline", "shift", "corrected")],
              "stop": json.loads(stop_path.read_text())}
    (out / "case-report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2)); return 0


if __name__ == "__main__": raise SystemExit(main())
