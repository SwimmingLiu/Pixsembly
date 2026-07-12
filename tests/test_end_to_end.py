from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/workflow"
STATE = ROOT / "skills/using-pixsembly/scripts/pixsembly_state.py"
GENERATOR = ROOT / "skills/generating-image-assets/scripts/generate_assets.py"
VALIDATOR = ROOT / "skills/validating-ui-ir/scripts/validate_ui_ir.py"
VERIFIER = ROOT / "skills/verifying-visual-fidelity/scripts/compare_mockup.py"


def load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec); assert spec.loader is not None
    spec.loader.exec_module(module); return module


def cli(script: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(script), *map(str, args)], cwd=cwd, text=True, capture_output=True)


def digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def artifact(kind: str, path: str, file: Path, **extra) -> dict:
    return {"kind": kind, "status": "completed", "path": path, "checksum": digest(file), **extra}


def manifest(stage: str, outputs: list[dict], *, status="completed", mode="interactive", gate=False) -> dict:
    actor = "automation" if mode == "automatic" else None
    return {"schema_version": "1.0", "stage": stage, "status": status, "mode": mode, "revision": 0,
            "inputs": [], "outputs": outputs,
            "approval": {"required": gate, "status": "pending" if gate else "not_required", "approved_by": actor if not gate else None},
            "errors": [], "created_by": "test-end-to-end"}


def write_manifest(root: Path, value: dict) -> Path:
    path = root / ".pixsembly" / value["stage"] / "manifest.json"; path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8"); return path


def approve(root: Path, stage: str, actor="user") -> dict:
    result = cli(STATE, "approve", root, stage, "--approved-by", actor)
    if result.returncode: raise AssertionError(result.stderr)
    return json.loads((root / ".pixsembly" / stage / "manifest.json").read_text())


def next_action(root: Path) -> dict:
    result = cli(STATE, "next", root)
    if result.returncode: raise AssertionError(result.stderr)
    return json.loads(result.stdout)


def write_generation_workspace(root: Path) -> Path:
    assets = root / ".pixsembly/assets"; refs = assets / "refs/home"; prompts = assets / "prompts/home"
    refs.mkdir(parents=True); prompts.mkdir(parents=True); contracts=assets/"background-contracts/home"; contracts.mkdir(parents=True); plan_assets=[]; records=[]
    for asset_id in ("hero-orb", "hero-backdrop"):
        ref=refs/f"{asset_id}-crop.png"; shutil.copyfile(FIXTURES/"mockup.png", ref)
        prompt=prompts/f"{asset_id}.r1.md"; prompt.write_text(f"Render {asset_id}.")
        records.append(artifact("asset_prompt", f"assets/prompts/home/{asset_id}.r1.md", prompt, screen_id="home", asset_id=asset_id))
        candidates=[{"color":color,"minimum_delta_e":50.0,"edge_minimum_delta_e":50.0,"conflict_ratio":0.0,"minimum_required_delta_e":24.0,"dominant_minimum_delta_e":50.0,"protected_minimum_delta_e":50.0,"score":100.0-index,"decision":"selected" if color=="#ff00ff" else "rejected","reason":"safe"} for index,color in enumerate(("#00ff00","#ff00ff","#00ffff","#0000ff","#ff0000","#ffff00"))]
        contract={"schema_version":"1.0","revision":1,"screen_id":"home","asset_id":asset_id,"mode":"key_color","selected_color":"#ff00ff","threshold_delta_e":18.0,"feather_delta_e":8.0,"edge_contract":1,"padding":8,"despill":True,"material_risks":[],"candidates":candidates,"reference_crop":f"assets/refs/home/{asset_id}-crop.png","reference_checksum":digest(ref),"prompt_path":f"assets/prompts/home/{asset_id}.r1.md","prompt_checksum":digest(prompt)}
        contract_path=contracts/f"{asset_id}.r1.json"; contract_path.write_text(json.dumps(contract))
        records.append(artifact("background_contract",f"assets/background-contracts/home/{asset_id}.r1.json",contract_path,screen_id="home",asset_id=asset_id,revision=1))
        plan_assets.append({"id":asset_id,"label":asset_id,"category":"illustration","status":"confirmed","directive":"ai_candidate","rationale":"workflow fixture","storage":{"final_path":f"assets/generated/home/{asset_id}.png"},"reference_crop":f"assets/refs/home/{asset_id}-crop.png","history":[{"round":1,"action":"confirmed","note":"fixture"}]})
    plan={"schema_version":"1.0","stage":"assets","status":"awaiting_approval","review_round":1,"project_name":"Acme","screens":[{"id":"home","source_image":str(FIXTURES/"mockup.png"),"width":80,"height":60,"checksum":digest(FIXTURES/"mockup.png"),"candidate_decisions":[],"assets":plan_assets}]}
    (assets/"assets-plan.json").write_text(json.dumps(plan))
    value=manifest("assets",records,gate=True); value["status"]="completed"; value["approval"]={"required":True,"status":"approved","approved_by":"user"}
    return write_manifest(root,value)


def write_valid_ui_ir(root: Path, *, mode="interactive") -> Path:
    mockup=root/".pixsembly/design/mockups/home/1.png"; mockup.parent.mkdir(parents=True,exist_ok=True)
    if not mockup.exists(): shutil.copyfile(FIXTURES/"mockup.png",mockup)
    ir=root/".pixsembly/ui-ir/screens/home.json"; ir.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(FIXTURES/"ui-ir.json",ir)
    result=cli(VALIDATOR,"--project-root",root,"--ui-ir",ir,"--screen-id","home")
    if result.returncode: raise AssertionError(result.stderr)
    report=root/".pixsembly/ui-ir/validation/home.json"
    return write_manifest(root,manifest("ui-ir",[artifact("ui_ir","ui-ir/screens/home.json",ir),artifact("ui_ir_validation","ui-ir/validation/home.json",report)],mode=mode))


def write_prepared_assets(root: Path, *, mode="interactive") -> Path:
    prepared=root/".pixsembly/assets/prepared/home/hero.png"; prepared.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(FIXTURES/"mockup.png",prepared)
    value=manifest("assets",[artifact("prepared_asset","assets/prepared/home/hero.png",prepared)],mode=mode,gate=True)
    value["approval"]={"required":True,"status":"approved","approved_by":"automation" if mode=="automatic" else "user"}
    return write_manifest(root,value)


class EndToEndWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = load("workflow_fake", "tests/fakes/fake_image_provider.py")

    def test_interactive_cli_pauses_at_both_gates_until_user_approval_is_recorded(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); mockup=root/".pixsembly/design/mockups/home/1.png"; mockup.parent.mkdir(parents=True); shutil.copyfile(FIXTURES/"mockup.png",mockup)
            prompt=root/".pixsembly/design/prompts/home.md"; prompt.parent.mkdir(parents=True,exist_ok=True); prompt.write_text("home")
            write_manifest(root,manifest("design",[artifact("design_prompt","design/prompts/home.md",prompt),artifact("ui_mockup","design/mockups/home/1.png",mockup)],status="awaiting_approval",gate=True))
            self.assertEqual(next_action(root)["action"],"request_mockup_approval")
            self.assertEqual(approve(root,"design")["approval"]["approved_by"],"user")
            plan=root/".pixsembly/assets/assets-plan.json"; plan.parent.mkdir(parents=True); plan.write_text("{}")
            write_manifest(root,manifest("assets",[artifact("asset_plan","assets/assets-plan.json",plan)],status="awaiting_approval",gate=True))
            self.assertEqual(next_action(root)["action"],"request_asset_plan_approval")
            self.assertEqual(approve(root,"assets")["approval"]["approved_by"],"user")
            self.assertEqual(next_action(root)["skill"],"writing-asset-prompts")

    def test_automatic_cli_records_automation_at_both_gates_and_reaches_verification(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for stage, kinds in (("design",("design_prompt","ui_mockup")),("assets",("asset_plan",))):
                outputs=[]
                for kind in kinds:
                    p=root/".pixsembly"/stage/f"{kind}.json"; p.parent.mkdir(parents=True,exist_ok=True); p.write_text("{}")
                    outputs.append(artifact(kind,f"{stage}/{kind}.json",p))
                write_manifest(root,manifest(stage,outputs,status="awaiting_approval",gate=True))
                result=cli(STATE,"automatic",root); self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(json.loads(result.stdout)["approved_by"],"automation")
            for stage,kinds in (("assets",("asset_plan","asset_prompt","raw_asset","prepared_asset")),("ui-ir",("ui_ir","ui_ir_validation")),("frontend",("frontend_source",))):
                if stage=="ui-ir":
                    write_valid_ui_ir(root,mode="automatic")
                    continue
                outputs=[]
                for kind in kinds:
                    p=root/".pixsembly"/stage/f"{kind}.json"; p.parent.mkdir(parents=True,exist_ok=True)
                    if kind=="prepared_asset": shutil.copyfile(FIXTURES/"mockup.png",p)
                    else: p.write_text("{}")
                    outputs.append(artifact(kind,f"{stage}/{kind}.json",p))
                value=manifest(stage,outputs,mode="automatic"); value["approval"]["approved_by"]="automation"
                if stage=="assets": value["approval"]={"required":True,"status":"approved","approved_by":"automation"}
                write_manifest(root,value)
            self.assertEqual(next_action(root)["skill"],"verifying-visual-fidelity")

    def test_generation_cli_resumes_only_missing_output_and_preserves_valid_raw(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); mp=write_generation_workspace(root); raw=root/".pixsembly/assets/raw/home"; raw.mkdir(parents=True)
            existing=raw/"hero-orb.png"; shutil.copyfile(FIXTURES/"mockup.png",existing); existing_meta=existing.with_suffix(".png.json"); existing_meta.write_text("{\"existing\":true}")
            value=json.loads(mp.read_text()); value["outputs"].append(artifact("asset_raw","assets/raw/home/hero-orb.png",existing,screen_id="home",asset_id="hero-orb")); mp.write_text(json.dumps(value)); before=(existing.read_bytes(),existing_meta.read_bytes())
            generated=root/"provider.png"; Image.new("RGB",(80,60),"#ff00ff").save(generated)
            image=Image.open(generated); image.paste("#123456",(20,15,60,45)); image.save(generated)
            with self.fake.serve(generated) as (url,calls):
                result=cli(GENERATOR,"generate-assets","--project-root",root,"--model","gpt-image-2","--provider","right-code","--api-key","fake","--base-url",url)
            self.assertEqual(result.returncode,0,result.stderr); self.assertEqual(len(calls),1); self.assertIn("hero-backdrop",calls[0]["prompt"])
            self.assertEqual((existing.read_bytes(),existing_meta.read_bytes()),before); self.assertTrue((raw/"hero-backdrop.png").is_file())

    def test_changed_mockup_checksum_detected_by_next_cli_marks_downstream_stale(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); mockup=root/".pixsembly/design/mockups/home/1.png"; mockup.parent.mkdir(parents=True); shutil.copyfile(FIXTURES/"mockup.png",mockup)
            design=manifest("design",[artifact("ui_mockup","design/mockups/home/1.png",mockup)],gate=True); design["approval"]={"required":True,"status":"approved","approved_by":"user"}; write_manifest(root,design)
            for stage in ("assets","ui-ir","frontend","verification"): write_manifest(root,manifest(stage,[]))
            Image.new("RGB",(80,60),"black").save(mockup); next_action(root)
            for stage in ("assets","ui-ir","frontend","verification"):
                value=json.loads((root/".pixsembly"/stage/"manifest.json").read_text()); self.assertEqual((value["status"],value["revision"]),("stale",1))

    def test_confirmed_existing_mockup_enters_asset_planning_but_missing_claim_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); path=root/".pixsembly/design/mockups/home/1.png"; path.parent.mkdir(parents=True); shutil.copyfile(FIXTURES/"mockup.png",path)
            value=manifest("design",[artifact("ui_mockup","design/mockups/home/1.png",path,revision=1)],gate=True); value["revision"]=1; value["approval"]={"required":True,"status":"approved","approved_by":"user"}; write_manifest(root,value)
            self.assertEqual(next_action(root)["skill"],"planning-image-assets")
            path.unlink(); self.assertNotEqual(next_action(root).get("skill"),"planning-image-assets")

    def test_prepared_asset_plus_cli_validated_ui_ir_enters_frontend_but_missing_claim_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); write_prepared_assets(root); write_valid_ui_ir(root)
            self.assertEqual(next_action(root)["skill"],"generating-frontend")
            prepared=root/".pixsembly/assets/prepared/home/hero.png"
            prepared.unlink(); self.assertNotEqual(next_action(root).get("skill"),"generating-frontend")

    def test_arbitrary_frontend_entry_rejects_noncompleted_or_wrongly_approved_manifests(self):
        cases=(
            ("assets-status-failed",lambda a,u:a.update(status="failed")),
            ("assets-status-stale",lambda a,u:a.update(status="stale")),
            ("assets-status-awaiting",lambda a,u:a.update(status="awaiting_approval")),
            ("ui-ir-status-failed",lambda a,u:u.update(status="failed")),
            ("ui-ir-status-stale",lambda a,u:u.update(status="stale")),
            ("approval-pending",lambda a,u:a.update(approval={"required":True,"status":"pending","approved_by":None})),
            ("approval-rejected",lambda a,u:a.update(approval={"required":True,"status":"rejected","approved_by":None})),
            ("interactive-wrong-actor",lambda a,u:a.update(approval={"required":True,"status":"approved","approved_by":"automation"})),
            ("schema-extra-field",lambda a,u:a.update(unexpected=True)),
            ("schema-wrong-stage",lambda a,u:a.update(stage="frontend")),
            ("schema-bad-created-by",lambda a,u:a.update(created_by=7)),
        )
        for name,mutate in cases:
            with self.subTest(name=name),tempfile.TemporaryDirectory() as d:
                root=Path(d); ap=write_prepared_assets(root); up=write_valid_ui_ir(root)
                assets=json.loads(ap.read_text()); ui_ir=json.loads(up.read_text()); mutate(assets,ui_ir)
                ap.write_text(json.dumps(assets)); up.write_text(json.dumps(ui_ir))
                self.assertNotEqual(next_action(root).get("skill"),"generating-frontend")
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); ap=write_prepared_assets(root,mode="automatic"); write_valid_ui_ir(root,mode="automatic")
            assets=json.loads(ap.read_text()); assets["approval"]["approved_by"]="user"; ap.write_text(json.dumps(assets))
            self.assertNotEqual(next_action(root).get("skill"),"generating-frontend")

    def test_sequential_route_revalidates_ui_ir_evidence_before_frontend(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); mockup=root/".pixsembly/design/mockups/home/1.png"; mockup.parent.mkdir(parents=True); shutil.copyfile(FIXTURES/"mockup.png",mockup)
            prompt=root/".pixsembly/design/prompts/home.md"; prompt.parent.mkdir(parents=True); prompt.write_text("home")
            design=manifest("design",[artifact("design_prompt","design/prompts/home.md",prompt),artifact("ui_mockup","design/mockups/home/1.png",mockup)],gate=True); design["approval"]={"required":True,"status":"approved","approved_by":"user"}; write_manifest(root,design)
            assets_path=write_prepared_assets(root); assets=json.loads(assets_path.read_text())
            for kind in ("asset_plan","asset_prompt","raw_asset"):
                p=root/".pixsembly/assets"/f"{kind}.json"; p.write_text("{}")
                assets["outputs"].append(artifact(kind,f"assets/{kind}.json",p))
            assets_path.write_text(json.dumps(assets)); ui_path=write_valid_ui_ir(root)
            report=root/".pixsembly/ui-ir/validation/home.json"; value=json.loads(report.read_text()); value["valid"]=False; report.write_text(json.dumps(value))
            ui=json.loads(ui_path.read_text()); next(item for item in ui["outputs"] if item["kind"]=="ui_ir_validation")["checksum"]=digest(report); ui_path.write_text(json.dumps(ui))
            self.assertEqual(next_action(root)["skill"],"validating-ui-ir")

    def test_verifier_cli_publishes_match_and_shift_corrections_and_routes_public_artifact(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); runs=root/".pixsembly/verification/runs"
            match=cli(VERIFIER,FIXTURES/"mockup.png",FIXTURES/"mockup.png","--output-dir",runs/"match",cwd=root); self.assertEqual(match.returncode,0,match.stderr); self.assertEqual(json.loads(match.stdout)["score"],1.0)
            shifted=cli(VERIFIER,FIXTURES/"mockup.png",ROOT/"tests/fixtures/visual/shifted.png","--output-dir",runs/"shift",cwd=root); self.assertEqual(shifted.returncode,0,shifted.stderr)
            correction=runs/"shift/corrections.json"; self.assertTrue(json.loads(correction.read_text())["styles"])
            # Real completed prerequisite artifacts are persisted before correction routing.
            for stage,kinds in (("design",("design_prompt","ui_mockup")),("assets",("asset_plan","asset_prompt","raw_asset","prepared_asset")),("frontend",("frontend_source",))):
                outs=[]
                for kind in kinds:
                    p=root/".pixsembly"/stage/f"{kind}.json"; p.parent.mkdir(parents=True,exist_ok=True); p.write_text("{}")
                    outs.append(artifact(kind,f"{stage}/{kind}.json",p))
                value=manifest(stage,outs)
                if stage in {"design","assets"}: value["approval"]={"required":True,"status":"approved","approved_by":"user"}
                write_manifest(root,value)
            write_valid_ui_ir(root)
            write_manifest(root,manifest("verification",[artifact("visual_corrections","verification/runs/shift/corrections.json",correction,schema_version="1.0")],status="failed"))
            action=next_action(root); self.assertEqual(action["skill"],"generating-frontend"); self.assertEqual(action["correction_file"],".pixsembly/verification/runs/shift/corrections.json")


if __name__ == "__main__": unittest.main()
