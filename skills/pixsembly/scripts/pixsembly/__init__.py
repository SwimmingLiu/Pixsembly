"""Public CLI parser and command dispatch."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .confirmations import confirm_project, reject_project
from .contracts import atomic_write_json, read_json, validate_document
from .delivery import DeliveryError, verify_manifest
from .frontend import FrontendError, load_authoritative_inputs, select_adapter
from .state import StateError, claim_action, init_project, next_action, recover_project, record_action
from .workflow import WorkflowError, build_delivery_manifest, build_final_report, publish_frontend, run_verification_cases, save_generation_snapshot
from .renderer_admission import RendererAdmissionError


COMMANDS = (
    "init",
    "next",
    "claim",
    "execute",
    "record",
    "confirm",
    "reject",
    "status",
    "recover",
    "generate",
    "publish",
    "build-cases",
    "run-cases",
    "report",
    "build-manifest",
    "renderer-admission",
    "renderer-attach-receipt",
    "runtime-preflight",
    "check",
    "complete",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pixsembly",
        description="保存 Pixsembly 项目记录并按确认范围推进下一项工作。",
        allow_abbrev=False,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in COMMANDS:
        subparser = subparsers.add_parser(command, allow_abbrev=False)
        subparser.add_argument("--project-root", required=True)
        if command == "init":
            subparser.add_argument("--project-file", required=True)
        elif command == "claim":
            subparser.add_argument("--action-id", required=True)
        elif command == "execute":
            subparser.add_argument("--execution-id", required=True)
        elif command == "generate":
            subparser.add_argument("--adapter", choices=["react", "vue", "static-html", "static", "html", "static_html"])
        elif command == "run-cases":
            subparser.add_argument("--base-url", default="http://127.0.0.1:4173")
            subparser.add_argument("--case-id")
            subparser.add_argument("--execution-id", required=True)
            subparser.add_argument("--action-spec-sha256")
            subparser.add_argument("--renderer-response-dir")
            subparser.add_argument("--renderer-wait-ms", type=int)
        elif command == "renderer-admission":
            subparser.add_argument("--request", required=True)
            subparser.add_argument("--registration", required=True)
            subparser.add_argument("--response", required=True)
            subparser.add_argument("--execution-receipt", required=True)
            subparser.add_argument("--build-manifest", required=True)
            subparser.add_argument("--browser-resources", required=True)
            subparser.add_argument("--browser-session-receipt", required=True)
            subparser.add_argument("--gpu-capabilities", required=True)
            subparser.add_argument("--evidence-root", required=True)
            subparser.add_argument("--runtime-root", required=True)
            subparser.add_argument("--report-path")
            subparser.add_argument("--allowed-origin", action="append", default=[])
            subparser.add_argument("--test-only", action="store_true")
        elif command == "renderer-attach-receipt":
            subparser.add_argument("--response", required=True)
            subparser.add_argument("--execution-receipt", required=True)
        elif command == "runtime-preflight":
            subparser.add_argument("--registration")
            subparser.add_argument("--network-policy-receipt")
            subparser.add_argument("--gpu-capabilities")
        elif command == "record":
            subparser.add_argument("--execution-id", required=True)
            subparser.add_argument("--result", required=True)
        elif command in {"confirm", "reject"}:
            subparser.add_argument("--action-id", required=True)
            subparser.add_argument("--event", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = Path(args.project_root)
        if args.command == "init":
            result = init_project(root, Path(args.project_file))
        elif args.command == "next":
            result = next_action(root)
        elif args.command == "claim":
            result = claim_action(root, args.action_id)
        elif args.command == "record":
            result = record_action(root, args.execution_id, Path(args.result))
        elif args.command == "execute":
            from .execution import execute_action

            result = execute_action(root, args.execution_id)
        elif args.command == "generate":
            from .react_adapter import ReactAdapter
            from .static_html_adapter import StaticHtmlAdapter
            from .vue_adapter import VueAdapter

            inputs = load_authoritative_inputs(root)
            selected = select_adapter(root, args.adapter)
            implementation = {
                "react": ReactAdapter,
                "vue": VueAdapter,
                "static-html": StaticHtmlAdapter,
            }[selected]()
            result = implementation.generate(root, pages=inputs["pages"])
            # Keep generation and publication separate, but make the public
            # command produce the checked write plan that the next isolated
            # action consumes.  The plan contains candidate bytes and the
            # current authorization checksum; it never writes user source
            # files directly.
            if result.get("status") == "candidate":
                from .write_plan import create_write_plan

                plan_files = {
                    relative: Path(candidate)
                    for relative, candidate in result.get("write_plan_files", {}).items()
                }
                if not plan_files:
                    raise FrontendError("frontend generation produced no write-plan files")
                plan = create_write_plan(root, plan_files)
                result["write_plan"] = {
                    "path": ".pixsembly/frontend/write-plan.json",
                    "plan_id": plan["plan_id"],
                    "status": plan["status"],
                }
                result["generation"] = save_generation_snapshot(root, result)
        elif args.command == "publish":
            result = publish_frontend(root)
        elif args.command == "build-cases":
            from .cases import expand_cases
            from .verification import VerificationError

            pages = read_json(root / ".pixsembly/scope/pages.json")
            criteria = read_json(root / ".pixsembly/verification/criteria.json")
            design = None
            design_path = root / ".pixsembly/design/version.json"
            if design_path.is_file() and not design_path.is_symlink():
                design = read_json(design_path)
            acceptance_records = None
            acceptance_path = root / ".pixsembly/verification/acceptance.json"
            if acceptance_path.is_symlink():
                raise FrontendError("verification acceptance record must not be a symbolic link")
            if acceptance_path.is_file():
                acceptance = read_json(acceptance_path)
                if not isinstance(acceptance, dict) or acceptance.get("project_id") != pages.get("project_id"):
                    raise VerificationError("acceptance record project_id does not match pages")
                if acceptance.get("revision", pages.get("revision", 0)) != pages.get("revision", 0):
                    raise VerificationError("acceptance record revision does not match pages")
                acceptance_records = acceptance.get("records")
                if not isinstance(acceptance_records, list):
                    raise VerificationError("acceptance record must contain records")
            elif (root / ".pixsembly/project.json").is_file():
                raise VerificationError("initialized projects must provide verification/acceptance.json before building cases")
            experience_records = None
            if isinstance(design, dict) and any(
                isinstance(page, dict)
                and page.get("required") is True
                and page.get("render_mode", "dom") in {"canvas_2d", "webgl_3d", "mixed"}
                for page in pages.get("pages", [])
            ):
                from .scene_renderer import load_scene_records

                try:
                    experience_records = load_scene_records(root, design)
                except Exception as exc:
                    raise VerificationError("structured scene records cannot be loaded") from exc
            cases = {
                "schema_version": "2.0",
                "project_id": pages.get("project_id"),
                "revision": pages.get("revision"),
                "cases": expand_cases(
                    pages,
                    criteria,
                    acceptance_records=acceptance_records,
                    design=design,
                    experience_records=experience_records,
                    project_root=root,
                ),
            }
            validate_document(cases, "verification.schema.json")
            atomic_write_json(root / ".pixsembly/verification/cases.json", cases)
            result = {"status": "written", "path": ".pixsembly/verification/cases.json", "case_count": len(cases["cases"])}
        elif args.command == "run-cases":
            result = run_verification_cases(
                root,
                base_url=args.base_url,
                case_id=args.case_id,
                execution_id=args.execution_id,
                action_spec_sha256=args.action_spec_sha256,
                renderer_response_dir=args.renderer_response_dir,
                renderer_wait_ms=args.renderer_wait_ms,
            )
        elif args.command == "report":
            result = build_final_report(root)
        elif args.command == "build-manifest":
            result = build_delivery_manifest(root)
        elif args.command == "renderer-admission":
            from .renderer_admission import evaluate_renderer_admission

            request = read_json(Path(args.request))
            registration = read_json(Path(args.registration))
            response = read_json(Path(args.response))
            execution_receipt = read_json(Path(args.execution_receipt))
            build_manifest = read_json(Path(args.build_manifest))
            browser_resources = read_json(Path(args.browser_resources))
            browser_session_receipt = read_json(Path(args.browser_session_receipt))
            gpu_capabilities = read_json(Path(args.gpu_capabilities))
            if not isinstance(browser_resources, list):
                raise ValueError("browser resources must be an array")
            result = evaluate_renderer_admission(
                request=request,
                registration=registration,
                response=response,
                execution_receipt=execution_receipt,
                build_manifest=build_manifest,
                build_root=root,
                browser_resources=browser_resources,
                allowed_origins=args.allowed_origin,
                browser_session_receipt=browser_session_receipt,
                gpu_capabilities=gpu_capabilities,
                test_only=args.test_only,
                evidence_root=Path(args.evidence_root) if args.evidence_root else None,
                runtime_root=Path(args.runtime_root) if args.runtime_root else None,
            )
            result = {**result, "evidence_package_path": str(Path(args.evidence_root).resolve())}
            if args.report_path:
                report_path = Path(args.report_path)
                if report_path.is_absolute() or ".." in report_path.parts or "." in report_path.parts or "\\" in str(args.report_path):
                    raise ValueError("renderer admission report path is unsafe")
                report_target = root / report_path
                report_target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_json(report_target, result)
                result = {**result, "report_path": report_path.as_posix()}
        elif args.command == "renderer-attach-receipt":
            from .renderer_bridge import attach_execution_receipt

            execution_receipt = read_json(Path(args.execution_receipt))
            result = attach_execution_receipt(Path(args.response), execution_receipt)
        elif args.command == "runtime-preflight":
            from .runtime_preflight import evaluate_runtime_preflight

            result = evaluate_runtime_preflight(
                root,
                registration_path=Path(args.registration) if args.registration else None,
                network_policy_receipt_path=Path(args.network_policy_receipt) if args.network_policy_receipt else None,
                gpu_capabilities_path=Path(args.gpu_capabilities) if args.gpu_capabilities else None,
            )
        elif args.command == "check":
            manifest_path = root / ".pixsembly/delivery/manifest.json"
            manifest = read_json(manifest_path)
            verify_manifest(root, manifest)
            report = read_json(root / str(manifest.get("report_path", "")))
            from .delivery import verify_completion_evidence

            evidence = verify_completion_evidence(root, report, manifest)
            result = {"status": "passed", "evidence": evidence}
        elif args.command == "complete":
            from .completion import mark_completed

            result = mark_completed(root)
        elif args.command == "confirm":
            result = confirm_project(root, args.action_id, Path(args.event))
        elif args.command == "reject":
            result = reject_project(root, args.action_id, Path(args.event))
        elif args.command == "recover":
            result = recover_project(root)
        elif args.command == "status":
            from .state import status_project

            result = status_project(root)
        else:
            result = {"command": args.command, "status": "not_ready"}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (StateError, ValueError, FrontendError, DeliveryError, WorkflowError, RendererAdmissionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


__all__ = ["COMMANDS", "build_parser", "main"]
