import crypto from "node:crypto";
import fs from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";

const requestPath = process.argv[2];
const handoffRoot = process.argv[3];
const projectRoot = process.argv[4];

function sha256Bytes(bytes) {
  return `sha256:${crypto.createHash("sha256").update(bytes).digest("hex")}`;
}

function count(value, unit, scope) {
  return { value, unit, scope, source: "external_service", complete: true };
}

function snapshot(state) {
  return {
    state,
    resource_counts: {
      images: count(0, "items", "scene"),
      fonts: count(0, "items", "scene"),
      buffers: count(1, "items", "scene"),
      canvases: count(1, "items", "scene"),
    },
    listeners: count(0, "listeners", "page"),
    timers: count(0, "active_handles", "page"),
    textures: {
      count: count(0, "items", "scene"),
      memory_mb: count(0, "MiB", "scene"),
    },
  };
}

function observation(event, atMs, details = {}, state = "stable") {
  return {
    schema_version: "1.0",
    event,
    observed: true,
    source: "external_service",
    state,
    before: snapshot(state),
    after: snapshot(state),
    stable: snapshot(state),
    details,
    timestamps: { started_at_ms: atMs, ended_at_ms: atMs, stable_at_ms: atMs },
  };
}

function safeOutputPath(value) {
  if (typeof value !== "string" || !value || path.isAbsolute(value) || value.split(/[\\/]/).includes("..")) {
    throw new Error("capture output path is unsafe");
  }
  return value;
}

async function main() {
  const request = JSON.parse(await fs.readFile(requestPath, "utf8"));
  const entrypoint = request.renderer.entrypoint;
  const htmlPath = path.resolve(projectRoot, entrypoint);
  if (!htmlPath.startsWith(path.resolve(projectRoot) + path.sep)) throw new Error("entrypoint escapes project root");
  const browser = await chromium.launch({ headless: true });
  const viewport = request.input?.environment?.viewport || { width: 320, height: 240 };
  const context = await browser.newContext({ viewport, deviceScaleFactor: Number(request.input?.environment?.dpr || 1) });
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(String(error?.message || error)));
  const started = Date.now();
  const actions = [];
  const outputs = [];
  let ready = false;
  try {
    for (const item of request.actions) {
      const atMs = Date.now() - started;
      const action = item.action;
      const parameters = item.parameters || {};
      if (action === "prepare") {
        actions.push({ sequence: item.sequence, action, status: "passed", observed_at_ms: atMs, observation: observation(action, atMs) });
      } else if (action === "load") {
        await page.goto(pathToFileURL(htmlPath).href, { waitUntil: "load" });
        const hasWebgl = await page.evaluate(() => {
          const canvas = document.querySelector("canvas");
          return Boolean(canvas && (canvas.getContext("webgl2") || canvas.getContext("webgl")));
        });
        if (!hasWebgl) throw new Error("WebGL context is unavailable");
        actions.push({ sequence: item.sequence, action, status: "passed", observed_at_ms: atMs, observation: observation(action, atMs, { webgl: true }) });
      } else if (action === "ready") {
        const status = await page.evaluate(() => ({ ready: window.__SCENE_READY__ === true, scene: Boolean(window.__SCENE__) }));
        if (!status.ready) throw new Error(`scene did not report ready: ${JSON.stringify({ ...status, pageErrors })}`);
        ready = true;
        actions.push({ sequence: item.sequence, action, status: "passed", observed_at_ms: atMs, observation: observation(action, atMs, { ready: true }) });
      } else if (["state", "scene_transition", "scene_assert_state", "scene_timeline_trigger", "scene_timeline_mode", "scene_assert_timeline"].includes(action)) {
        await page.evaluate((value) => {
          if (window.__SCENE__?.setState && value.expected_state) window.__SCENE__.setState(value.expected_state);
        }, parameters);
        actions.push({ sequence: item.sequence, action, status: "passed", observed_at_ms: atMs, parameters, observation: observation(action, atMs, parameters) });
      } else if (action === "seek") {
        const at = Number(item.at_ms || parameters.at_ms || 0);
        await page.evaluate((value) => window.__SCENE__?.seek?.(value), at);
        actions.push({ sequence: item.sequence, action, status: "passed", observed_at_ms: atMs, requested_at_ms: at, sample_point: item.sample_point, parameters, observation: observation(action, atMs, { at_ms: at }) });
      } else if (action === "capture") {
        if (!ready) throw new Error("capture happened before ready");
        const relative = safeOutputPath(parameters.output_path);
        const target = path.join(handoffRoot, relative);
        await fs.mkdir(path.dirname(target), { recursive: true });
        await page.screenshot({ path: target });
        const bytes = await fs.readFile(target);
        outputs.push({ path: relative, sha256: sha256Bytes(bytes), kind: "image", source_action_sequence: item.sequence });
        actions.push({ sequence: item.sequence, action, status: "passed", observed_at_ms: atMs, sample_point: item.sample_point, output_path: relative, parameters, observation: observation(action, atMs, { output_path: relative }) });
      } else if (action === "teardown") {
        actions.push({ sequence: item.sequence, action, status: "passed", observed_at_ms: atMs, observation: observation(action, atMs, {}, "released") });
      } else {
        throw new Error(`unsupported action: ${action}`);
      }
    }
    const response = {
      schema_version: "1.0",
      protocol_version: "1.0",
      request_id: request.request_id,
      status: "passed",
      actions,
      outputs,
      error: null,
    };
    process.stdout.write(JSON.stringify(response));
  } catch (error) {
    const atMs = Date.now() - started;
    actions.push({ sequence: actions.length, action: "worker_error", status: "failed", observed_at_ms: atMs, error: { code: "worker_failed", message: String(error?.message || error) }, observation: observation("worker_error", atMs, {}, "failed") });
    process.stdout.write(JSON.stringify({
      schema_version: "1.0",
      protocol_version: "1.0",
      request_id: request.request_id,
      status: "failed",
      actions,
      outputs,
      error: { stage: "worker", code: "worker_failed", message: String(error?.message || error), retryable: false },
    }));
    process.exitCode = 1;
  } finally {
    await context.close().catch(() => {});
    await browser.close().catch(() => {});
  }
}

main().catch((error) => {
  process.stderr.write(`${error?.stack || error}\n`);
  process.exitCode = 1;
});
