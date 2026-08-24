#!/usr/bin/env node

import crypto from "node:crypto";
import fs from "node:fs/promises";
import http from "node:http";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const RENDERER_KEY_ID = process.env.PIXSEMBLY_SCENE_RENDERER_KEY_ID || "pixsembly-v2-scene-renderer-ed25519";
const LIFECYCLE = ["prepare", "load", "ready", "state", "seek", "capture", "teardown"];
const METRICS = ["fps", "frame_ms", "draw_calls", "max_texture_size", "texture_memory_mb", "initial_ready_ms"];

function parseArgs(argv) {
  const values = { testOnly: false };
  for (let index = 0; index < argv.length; index += 1) {
    const key = argv[index];
    if (key === "--test-only") { values.testOnly = true; continue; }
    if (!key.startsWith("--") || index + 1 >= argv.length) throw new Error(`invalid argument: ${key}`);
    values[key.slice(2).replaceAll("-", "_")] = argv[++index];
  }
  for (const key of ["request", "project_copy", "handoff", "registration"]) {
    if (typeof values[key] !== "string" || !path.isAbsolute(values[key])) throw new Error(`--${key.replaceAll("_", "-")} is required and must be absolute`);
  }
  if (values.execution_receipt !== undefined && (!path.isAbsolute(values.execution_receipt))) {
    throw new Error("--execution-receipt must be absolute");
  }
  return values;
}

function canonical(value) {
  if (value === undefined) return "null";
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

function sha256Bytes(value) {
  return `sha256:${crypto.createHash("sha256").update(value).digest("hex")}`;
}

function sha256Value(value) { return sha256Bytes(Buffer.from(canonical(value), "utf8")); }

function deterministicEnvironmentScript(environment) {
  const seed = Number.isInteger(environment?.random_seed) ? environment.random_seed : null;
  const fixedNow = Number.isFinite(environment?.fixed_now_ms) ? Number(environment.fixed_now_ms) : null;
  const statements = [];
  if (seed !== null) {
    statements.push(`(() => { let seed = ${seed >>> 0}; Math.random = () => { seed = (1664525 * seed + 1013904223) >>> 0; return seed / 4294967296; }; })();`);
  }
  if (fixedNow !== null) {
    statements.push(`(() => { const OriginalDate = Date; const fixedNow = ${fixedNow}; class FixedDate extends OriginalDate { constructor(...args) { super(args.length ? args[0] : fixedNow); } static now() { return fixedNow; } } FixedDate.parse = OriginalDate.parse; FixedDate.UTC = OriginalDate.UTC; globalThis.Date = FixedDate; })();`);
  }
  return statements.join("\n");
}

function safeRelative(value) {
  if (typeof value !== "string" || !value || path.isAbsolute(value) || value.includes("\\")) throw new Error("unsafe relative path");
  const normalized = path.posix.normalize(value);
  if (normalized === "." || normalized.startsWith("../") || normalized.includes("/../")) throw new Error("unsafe relative path");
  return normalized;
}

function count(value, unit, scope, source = "external_service", complete = true, incompleteReason = "") {
  const item = { value: Number.isFinite(value) ? Math.max(0, value) : 0, unit, scope, source, complete };
  if (!complete) item.incomplete_reason = incompleteReason || "measurement is unavailable";
  return item;
}

function snapshot(state, source = "external_service") {
  const result = {
    state,
    resource_counts: {
      images: count(0, "items", "scene", source),
      fonts: count(0, "items", "scene", source),
      buffers: count(0, "items", "scene", source),
      canvases: count(1, "items", "scene", source),
    },
    listeners: count(0, "listeners", "page", source),
    timers: count(0, "active_handles", "page", source),
    textures: { count: count(0, "items", "scene", source), memory_mb: count(0, "MiB", "scene", source) },
  };
  return result;
}

function observation(event, atMs, details = {}, state = "stable", before = null, after = null, source = "external_service") {
  const stable = after || snapshot(state, source);
  const result = {
    schema_version: "1.0",
    event,
    observed: true,
    source,
    state,
    before: before || stable,
    after: stable,
    stable,
    details,
    timestamps: { started_at_ms: atMs, ended_at_ms: atMs, stable_at_ms: atMs },
  };
  return result;
}

const OBSERVATION_INSTALL_SCRIPT = `
(() => {
  const state = {
    contexts: 0,
    webgl1: 0,
    webgl2: 0,
    buffers: 0,
    textures: 0,
    programs: 0,
    shaders: 0,
    draw_calls: 0,
    texture_memory_bytes: 0,
    texture_memory_complete: true,
    listeners: 0,
    timers: 0,
    max_texture_size: 0,
    complete: true,
  };
  const canvasGetContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function patchedGetContext(type, ...args) {
    const context = canvasGetContext.call(this, type, ...args);
    if (context && (type === "webgl" || type === "experimental-webgl" || type === "webgl2")) {
      state.contexts += 1;
      if (type === "webgl2") state.webgl2 += 1; else state.webgl1 += 1;
      try { state.max_texture_size = Math.max(state.max_texture_size, Number(context.getParameter(context.MAX_TEXTURE_SIZE)) || 0); } catch { state.complete = false; }
      if (!context.__pixsemblyWrapped) {
        context.__pixsemblyWrapped = true;
        try {
          const createBuffer = context.createBuffer?.bind(context);
          const deleteBuffer = context.deleteBuffer?.bind(context);
          const createTexture = context.createTexture?.bind(context);
          const deleteTexture = context.deleteTexture?.bind(context);
          const createProgram = context.createProgram?.bind(context);
          const createShader = context.createShader?.bind(context);
          const compileShader = context.compileShader?.bind(context);
          const linkProgram = context.linkProgram?.bind(context);
          const texImage2D = context.texImage2D?.bind(context);
          const texImage3D = context.texImage3D?.bind(context);
          const drawNames = ["drawArrays", "drawElements", "drawArraysInstanced", "drawElementsInstanced", "drawRangeElements"];
          if (createBuffer && deleteBuffer) {
            context.createBuffer = (...values) => { const result = createBuffer(...values); if (result) state.buffers += 1; return result; };
            context.deleteBuffer = (value) => { if (value) state.buffers = Math.max(0, state.buffers - 1); return deleteBuffer(value); };
          }
          if (createTexture && deleteTexture) {
            context.createTexture = (...values) => { const result = createTexture(...values); if (result) state.textures += 1; return result; };
            context.deleteTexture = (value) => { if (value) state.textures = Math.max(0, state.textures - 1); return deleteTexture(value); };
          }
          if (createProgram) context.createProgram = (...values) => { const result = createProgram(...values); if (result) state.programs += 1; return result; };
          if (createShader) context.createShader = (...values) => { const result = createShader(...values); if (result) state.shaders += 1; return result; };
          if (compileShader) context.compileShader = (...values) => {
            const result = compileShader(...values);
            try { if (values[0] && context.getShaderParameter(values[0], context.COMPILE_STATUS) !== true) state.complete = false; } catch { state.complete = false; }
            return result;
          };
          if (linkProgram) context.linkProgram = (...values) => {
            const result = linkProgram(...values);
            try { if (values[0] && context.getProgramParameter(values[0], context.LINK_STATUS) !== true) state.complete = false; } catch { state.complete = false; }
            return result;
          };
          for (const name of drawNames) {
            const draw = context[name]?.bind(context);
            if (draw) context[name] = (...values) => { state.draw_calls += 1; return draw(...values); };
          }
          const estimateTexture = (values) => {
            const numeric = values.filter((value) => Number.isInteger(value) && value > 0);
            const width = numeric.length >= 2 ? numeric[numeric.length - 2] : 0;
            const height = numeric.length >= 1 ? numeric[numeric.length - 1] : 0;
            if (width > 0 && height > 0) state.texture_memory_bytes += width * height * 4;
            else state.texture_memory_complete = false;
          };
          if (texImage2D) context.texImage2D = (...values) => { const result = texImage2D(...values); estimateTexture(values); return result; };
          if (texImage3D) context.texImage3D = (...values) => { const result = texImage3D(...values); estimateTexture(values); return result; };
        } catch { state.complete = false; }
      }
    }
    return context;
  };
  const addEventListener = EventTarget.prototype.addEventListener;
  const removeEventListener = EventTarget.prototype.removeEventListener;
  EventTarget.prototype.addEventListener = function patchedAdd(...values) { state.listeners += 1; return addEventListener.apply(this, values); };
  EventTarget.prototype.removeEventListener = function patchedRemove(...values) { state.listeners = Math.max(0, state.listeners - 1); return removeEventListener.apply(this, values); };
  const setTimeoutValue = window.setTimeout.bind(window);
  const clearTimeoutValue = window.clearTimeout.bind(window);
  window.setTimeout = (...values) => { state.timers += 1; const handle = setTimeoutValue(...values); return handle; };
  window.clearTimeout = (handle) => { state.timers = Math.max(0, state.timers - 1); return clearTimeoutValue(handle); };
  window.__PIXSEMBLY_RUNTIME_OBSERVATION__ = state;
})();
`;

async function runtimeSnapshot(page, state, source = "browser_instrumentation") {
  const observed = await page.evaluate(() => {
    const value = globalThis.__PIXSEMBLY_RUNTIME_OBSERVATION__;
    if (!value) return { complete: false, reason: "browser observation hook is unavailable" };
    return {
      ...value,
      canvases: document.querySelectorAll("canvas").length,
      images: document.images?.length || 0,
      fonts: document.fonts?.size || 0,
      resource_entries: performance.getEntriesByType("resource").length,
    };
  });
  const complete = observed.complete === true;
  const reason = observed.reason || "browser observation is incomplete";
  const measured = (value, unit, scope) => count(value, unit, scope, source, complete, reason);
  const result = {
    state,
    resource_counts: {
      images: measured(observed.images, "items", "scene"),
      fonts: measured(observed.fonts, "items", "scene"),
      buffers: measured(observed.buffers, "items", "scene"),
      canvases: measured(observed.canvases, "items", "scene"),
    },
    listeners: measured(observed.listeners, "listeners", "page"),
    timers: measured(observed.timers, "active_handles", "page"),
      textures: {
      count: measured(observed.textures, "items", "scene"),
      memory_mb: count(
        (Number(observed.texture_memory_bytes) || 0) / (1024 * 1024),
        "MiB",
        "scene",
        source,
        complete && observed.texture_memory_complete === true,
        "texture memory could not be measured by the browser hook",
      ),
    },
  };
  Object.defineProperty(result, "runtime", {
    enumerable: false,
    value: {
      webgl_contexts: observed.contexts || 0,
      webgl1_contexts: observed.webgl1 || 0,
      webgl2_contexts: observed.webgl2 || 0,
      max_texture_size: observed.max_texture_size || 0,
      draw_calls: observed.draw_calls || 0,
      programs: observed.programs || 0,
      shaders: observed.shaders || 0,
      texture_memory_mb: (Number(observed.texture_memory_bytes) || 0) / (1024 * 1024),
      texture_memory_complete: observed.texture_memory_complete === true,
      resource_entries: observed.resource_entries || 0,
      complete,
    },
  });
  return result;
}

function hasLiveResources(value) {
  if (!value || typeof value !== "object") return false;
  const counts = [];
  for (const key of ["images", "fonts", "buffers", "canvases", "listeners", "timers"]) {
    const item = value[key];
    if (typeof item === "number") counts.push(item);
    else if (item && typeof item === "object" && typeof item.count === "number") counts.push(item.count);
    else if (item && typeof item === "object" && typeof item.value === "number") counts.push(item.value);
  }
  const textures = value.textures;
  if (textures && typeof textures === "object") {
    const count = textures.count;
    if (typeof count === "number") counts.push(count);
    else if (count && typeof count.value === "number") counts.push(count.value);
  }
  return counts.some((item) => item > 0);
}

async function readJson(file) { return JSON.parse(await fs.readFile(file, "utf8")); }

function argumentValue(argv, name) {
  const flag = `--${name}`;
  const index = argv.indexOf(flag);
  if (index < 0 || index + 1 >= argv.length) return null;
  return argv[index + 1];
}

function earlyFailureResponse(requestId, error) {
  const message = String(error?.message || error || "renderer startup failed");
  const code = message.startsWith("runtime_unavailable:") ? "runtime_unavailable" : "runner_startup_failed";
  return {
    schema_version: "1.0",
    protocol_version: "1.0",
    request_id: typeof requestId === "string" && requestId ? requestId : "scene-request-runner-error",
    status: "runtime_unavailable",
    actions: [{
      sequence: 0,
      action: "runner",
      status: "failed",
      observed_at_ms: 0,
      error: { code, message },
      observation: {
        schema_version: "1.0",
        event: "runner_startup",
        observed: false,
        source: "external_service",
        state: "runtime_unavailable",
        before: {},
        after: {},
        stable: {},
        details: { code, message },
        timestamps: { started_at_ms: 0, ended_at_ms: 0, stable_at_ms: 0 },
      },
    }],
    outputs: [],
    error: { stage: "executor", code, message, retryable: true },
  };
}

async function writeEarlyFailure(argv, error) {
  const handoffValue = argumentValue(argv, "handoff");
  if (typeof handoffValue !== "string" || !path.isAbsolute(handoffValue)) return;
  const requestValue = argumentValue(argv, "request");
  let requestId = null;
  if (typeof requestValue === "string" && path.isAbsolute(requestValue)) {
    try { requestId = (await readJson(requestValue)).request_id; } catch { /* keep the startup error */ }
  }
  const handoff = path.resolve(handoffValue);
  const responsePath = path.join(handoff, `${typeof requestId === "string" && requestId ? requestId : "scene-request-runner-error"}.json`);
  try {
    await fs.mkdir(handoff, { recursive: true });
    await rejectSymlinkComponents(handoff, "handoff directory contains a symbolic component");
    try { await fs.access(responsePath); return; } catch { /* write a fresh structured failure */ }
    await fs.writeFile(responsePath, `${JSON.stringify(earlyFailureResponse(requestId, error))}\n`, { mode: 0o600 });
  } catch { /* startup failures must still be reported on stderr */ }
}

async function rejectSymlinkComponents(value, message = "path contains a symbolic component", base = null) {
  const absolute = path.resolve(value);
  const basePath = base ? path.resolve(base) : absolute;
  const relative = base ? path.relative(basePath, absolute) : "";
  if (relative.startsWith("..") || path.isAbsolute(relative)) throw new Error(message);
  let current = basePath;
  const parts = relative ? relative.split(path.sep).filter(Boolean) : [];
  if (base) {
    const baseMetadata = await fs.lstat(basePath);
    if (baseMetadata.isSymbolicLink()) throw new Error(message);
  }
  if (!base) {
    const metadata = await fs.lstat(current);
    if (metadata.isSymbolicLink()) throw new Error(message);
  }
  for (const part of parts) {
    current = path.join(current, part);
    try {
      const metadata = await fs.lstat(current);
      if (metadata.isSymbolicLink()) throw new Error(message);
    } catch (error) {
      if (error?.code === "ENOENT") continue;
      throw error;
    }
  }
}

async function fileDigest(root, relative) {
  const safe = safeRelative(relative);
  const file = path.join(root, safe);
  await rejectSymlinkComponents(file, "project copy contains a symbolic component", root);
  const data = await fs.readFile(file);
  return { path: safe, size: data.byteLength, sha256: sha256Bytes(data) };
}

function mimeType(file) {
  const suffix = path.extname(file).toLowerCase();
  return ({ ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".woff2": "font/woff2", ".wasm": "application/wasm" })[suffix] || "application/octet-stream";
}

async function startProjectServer(projectCopy, resourceLog) {
  const server = http.createServer(async (request, response) => {
    try {
      const pathname = decodeURIComponent(new URL(request.url || "/", "http://127.0.0.1").pathname);
      const relative = safeRelative(pathname.replace(/^\/+/, "") || "index.html");
      const file = path.join(projectCopy, relative);
      await rejectSymlinkComponents(file, "project copy contains a symbolic component", projectCopy);
      const data = await fs.readFile(file);
      response.writeHead(200, { "content-type": mimeType(relative), "cache-control": "no-store" });
      response.end(data);
    } catch (error) {
      response.writeHead(404, { "content-type": "text/plain" });
      response.end("not found");
    }
  });
  await new Promise((resolve, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolve); });
  const address = server.address();
  return { server, origin: `http://127.0.0.1:${address.port}` };
}

function responseBinding(response) {
  const withoutReceipt = Object.fromEntries(Object.entries(response).filter(([key]) => key !== "receipt" && key !== "execution_receipt"));
  const actions = (response.actions || []).map((action) => ({
    sequence: action.sequence,
    sha256: sha256Value({ action: action.action, status: action.status, parameters: action.parameters, requested_at_ms: action.requested_at_ms, sample_point: action.sample_point, output_path: action.output_path, error: action.error, observation: action.observation }),
  })).sort((a, b) => a.sequence - b.sequence);
  const outputs = (response.outputs || []).map((output) => ({ path: output.path, sha256: output.sha256, kind: output.kind, size: output.size, source_action_sequence: output.source_action_sequence }));
  return { response_payload_sha256: sha256Value(withoutReceipt), action_observation_sha256s: actions, output_manifest_sha256: sha256Value(outputs) };
}

function percentile(values, fraction) {
  if (!Array.isArray(values) || values.length === 0) return 0;
  const sorted = values.slice().sort((a, b) => a - b);
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(sorted.length * fraction) - 1));
  return sorted[index];
}

async function samplePerformance(page, performanceRequest, rendererId) {
  if (!performanceRequest || performanceRequest.required !== true) return null;
  const warmupMs = Number(performanceRequest.warmup_ms);
  const windowMs = Number(performanceRequest.sample_window_ms);
  const minSamples = Number(performanceRequest.min_sample_count);
  await page.waitForTimeout(warmupMs);
  const frameSamples = await page.evaluate(async (duration) => new Promise((resolve) => {
    const values = [];
    let previous = performance.now();
    const started = previous;
    const tick = (now) => {
      if (now > previous) values.push(now - previous);
      previous = now;
      if (now - started >= duration) resolve(values);
      else requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }), windowMs);
  if (!Array.isArray(frameSamples) || frameSamples.length < minSamples) {
    throw new Error(`performance sample count is below the requested minimum: ${frameSamples?.length || 0}`);
  }
  return {
    measurement_source: `scene-renderer/${rendererId}`,
    sampled_at_ms: Date.now(),
    warmup_ms: warmupMs,
    sample_window_ms: windowMs,
    metric_sample_window_ms: Number(performanceRequest.metric_sample_window_ms),
    sample_count: frameSamples.length,
    frame_samples_ms: frameSamples,
    frame_statistic: "p95",
  };
}

function signReceipt(payload) {
  const privateKey = process.env.PIXSEMBLY_SCENE_RENDERER_PRIVATE_KEY;
  if (!privateKey) throw new Error("renderer signing key is unavailable");
  const unsigned = { ...payload, source: "pixsembly-scene-renderer", receipt_payload_version: "1.0" };
  const digestPayload = { ...unsigned };
  delete digestPayload.signature;
  delete digestPayload.key_id;
  delete digestPayload.receipt_payload_sha256;
  unsigned.receipt_payload_sha256 = sha256Value(digestPayload);
  const signature = crypto.sign(null, Buffer.from(canonical(unsigned), "utf8"), crypto.createPrivateKey(privateKey)).toString("base64");
  return { ...unsigned, key_id: RENDERER_KEY_ID, signature };
}

function verifyRegistration(record, testOnly) {
  if (testOnly) return;
  const publicKey = process.env.PIXSEMBLY_SCENE_RENDERER_REGISTRATION_PUBLIC_KEY_PEM;
  if (!publicKey) throw new Error("renderer registration public key is unavailable");
  if (record.source !== "pixsembly-renderer-registry" || record.key_id !== "pixsembly-v2-scene-renderer-registration-ed25519" || typeof record.signature !== "string") throw new Error("renderer registration signature metadata is invalid");
  const payload = { ...record };
  delete payload.signature;
  delete payload.key_id;
  delete payload.registration_payload_sha256;
  if (record.registration_payload_sha256 !== sha256Value({ ...payload, source: record.source })) throw new Error("renderer registration payload digest is invalid");
  if (!crypto.verify(null, Buffer.from(canonical(payload), "utf8"), crypto.createPublicKey(publicKey), Buffer.from(record.signature, "base64"))) throw new Error("renderer registration signature is invalid");
}

async function run() {
  const args = parseArgs(process.argv.slice(2));
  const requestBytes = await fs.readFile(args.request);
  const request = JSON.parse(requestBytes.toString("utf8"));
  const requestSha256 = sha256Bytes(requestBytes);
  const registrationBytes = await fs.readFile(args.registration);
  const registrationDigest = sha256Bytes(registrationBytes);
  const registration = JSON.parse(registrationBytes.toString("utf8"));
  const projectCopy = path.resolve(args.project_copy);
  const handoff = path.resolve(args.handoff);
  await rejectSymlinkComponents(projectCopy, "project copy contains a symbolic component");
  await rejectSymlinkComponents(handoff, "handoff directory contains a symbolic component");
  const registrationPath = path.resolve(args.registration);
  await rejectSymlinkComponents(registrationPath, "renderer registration contains a symbolic component");
  if (!args.testOnly && (registrationPath === projectCopy || registrationPath.startsWith(`${projectCopy}${path.sep}`))) throw new Error("production renderer registration must be outside the project copy");
  const renderer = request.renderer || {};
  verifyRegistration(registration, args.testOnly);
  if (typeof renderer.registration_sha256 === "string" && registrationDigest !== renderer.registration_sha256) throw new Error("renderer registration bytes do not match request");
  if (registration.registration_id !== renderer.registration_id || registration.renderer_id !== renderer.renderer_id || registration.version !== renderer.version || registration.entrypoint !== renderer.entrypoint || registration.runtime_sha256 !== renderer.runtime_sha256 || (renderer.browser_entrypoint && registration.browser_entrypoint !== renderer.browser_entrypoint) || (renderer.browser_runtime_sha256 && registration.browser_runtime_sha256 !== renderer.browser_runtime_sha256) || (renderer.image_digest && registration.image_digest !== renderer.image_digest)) throw new Error("renderer registration does not match request");
  if (!args.testOnly && (!registration.image_digest || process.env.PIXSEMBLY_RENDERER_IMAGE_DIGEST !== registration.image_digest)) throw new Error("runtime_unavailable: renderer image identity does not match registration");
  const requestedDependencies = [{ path: renderer.entrypoint, sha256: renderer.runtime_sha256, role: "entrypoint" }, ...(renderer.runtime_dependencies || [])];
  const registeredDependencies = [{ path: registration.entrypoint, sha256: registration.runtime_sha256, role: "entrypoint" }, ...(registration.dependencies || [])];
  if (canonical(registeredDependencies) !== canonical(requestedDependencies)) throw new Error("renderer registration dependencies do not match request");
  const entrypoint = safeRelative(renderer.entrypoint);
  const entry = await fileDigest(projectCopy, entrypoint);
  if (entry.sha256 !== renderer.runtime_sha256) throw new Error("renderer entrypoint bytes do not match request");
  const dependencies = [];
  for (const dependency of renderer.runtime_dependencies || []) {
    const actual = await fileDigest(projectCopy, dependency.path);
    if (actual.sha256 !== dependency.sha256) throw new Error(`renderer dependency bytes changed: ${dependency.path}`);
    dependencies.push({ ...actual, role: dependency.role });
  }
  const actualDependencies = [{ ...entry, role: "entrypoint" }, ...dependencies];
  const resourceLog = [];
  const serverInfo = await startProjectServer(projectCopy, resourceLog);
  let chromium;
  try { ({ chromium } = await import("playwright")); } catch { throw new Error("playwright is unavailable"); }
  const browser = await chromium.launch({ headless: true });
  const environment = request.input?.environment || {};
  const browserDriverSha256 = process.env.PIXSEMBLY_BROWSER_DRIVER_SHA256 || "";
  const browserImageDigest = process.env.PIXSEMBLY_BROWSER_IMAGE_DIGEST || "";
  const viewport = environment.viewport || { width: 1280, height: 720 };
  const contextOptions = { viewport, deviceScaleFactor: Number(environment.dpr || 1) };
  if (typeof environment.locale === "string" && environment.locale) contextOptions.locale = environment.locale;
  if (typeof environment.timezone === "string" && environment.timezone) contextOptions.timezoneId = environment.timezone;
  if (["dark", "light", "no-preference"].includes(environment.theme)) contextOptions.colorScheme = environment.theme === "no-preference" ? undefined : environment.theme;
  const context = await browser.newContext(contextOptions);
  const browserRuntimeIdentity = {
    browser_version: browser.version(),
    driver_sha256: browserDriverSha256,
    image_digest: browserImageDigest,
    context_id: crypto.randomUUID(),
  };
  await context.addInitScript({ content: OBSERVATION_INSTALL_SCRIPT });
  const deterministicScript = deterministicEnvironmentScript(environment);
  if (deterministicScript) await context.addInitScript({ content: deterministicScript });
  const page = await context.newPage();
  const networkPolicy = request.network_policy || { mode: "offline" };
  if (!args.testOnly && !Array.isArray(networkPolicy.allowed_origins)) throw new Error("runtime_unavailable: request allowed origins are missing");
  const allowedOrigins = new Set([serverInfo.origin, ...(Array.isArray(networkPolicy.allowed_origins) ? networkPolicy.allowed_origins : [])]);
  if (!args.testOnly && networkPolicy.mode !== "offline" && networkPolicy.policy_receipt_required !== false && !process.env.PIXSEMBLY_NETWORK_POLICY_RECEIPT) {
    throw new Error("runtime_unavailable: network controller receipt is unavailable");
  }
  await page.route("**/*", async (route) => {
    const url = route.request().url();
    const origin = (() => { try { return new URL(url).origin; } catch { return ""; } })();
    const permitted = origin === serverInfo.origin || (networkPolicy.mode === "allowlist" && allowedOrigins.has(origin));
    if (!permitted) {
      resourceLog.push({ url, status: 0, content_type: "", size: 0, sha256: sha256Bytes(Buffer.alloc(0)), failed: true, error: "network policy denied request" });
      await route.abort("blockedbyclient");
      return;
    }
    await route.continue();
  });
  const pendingResources = [];
  page.on("response", (response) => {
    pendingResources.push((async () => {
      try {
        const body = await response.body();
        resourceLog.push({ url: response.url(), status: response.status(), content_type: response.headers()["content-type"] || "", size: body.byteLength, sha256: sha256Bytes(body) });
      } catch (error) {
        resourceLog.push({ url: response.url(), status: response.status(), failed: true, error: String(error?.message || error) });
      }
    })());
  });
  const actions = [];
  const outputs = [];
  const started = Date.now();
  let ready = false;
  let readyAt = 0;
  let performanceObservation = null;
  let state = "loading";
  const pushPassed = async (item, details = {}, nextState = state) => {
    const atMs = Date.now() - started;
    const before = await runtimeSnapshot(page, state);
    state = nextState;
    const after = await runtimeSnapshot(page, state);
    actions.push({ sequence: item.sequence, action: item.action, status: "passed", observed_at_ms: atMs, ...(item.at_ms !== undefined ? { requested_at_ms: item.at_ms } : {}), ...(item.sample_point ? { sample_point: item.sample_point } : {}), ...(item.parameters ? { parameters: item.parameters } : {}), observation: observation(item.action, atMs, details, state, before, after) });
  };
  try {
    for (const item of request.actions || []) {
      const parameters = item.parameters || {};
      if (item.action === "prepare") await pushPassed(item, {} , "prepared");
      else if (item.action === "load") {
        await page.goto(`${serverInfo.origin}/${entrypoint}`, { waitUntil: "load" });
        await page.evaluate(async () => { if (document.fonts?.ready) await document.fonts.ready; });
        const value = await page.evaluate(() => {
          const canvas = document.querySelector("canvas");
          const renderer = globalThis.__SCENE_RENDERER__ || globalThis.__SCENE__?.renderer || null;
          const context = canvas && (canvas.getContext("webgl2") || canvas.getContext("webgl") || null);
          return { webgl: Boolean(context), webgl_version: context ? (context instanceof WebGL2RenderingContext ? "webgl2" : "webgl1") : null, canvas: Boolean(canvas), renderer };
        });
        if (["webgl_3d", "mixed"].includes(request.input?.scene?.render_mode || request.renderer?.type) && value.webgl !== true) throw new Error("target scene did not create a WebGL context");
        await pushPassed(item, value, "loaded");
      }
      else if (item.action === "ready") {
        const value = await page.evaluate(() => ({ ready: globalThis.__SCENE_READY__ === true, state: globalThis.__SCENE__?.state || null }));
        const observed = await runtimeSnapshot(page, state);
        if (!value.ready) throw new Error("scene did not report ready");
        if (["webgl_3d", "mixed"].includes(request.input?.scene?.render_mode || request.renderer?.type) && (
          observed.runtime.webgl_contexts < 1
          || observed.runtime.draw_calls < 1
          || observed.runtime.programs < 1
          || observed.runtime.shaders < 1
          || observed.runtime.complete !== true
          || observed.runtime.texture_memory_complete !== true
        )) throw new Error("scene ready state has no complete WebGL drawing observation");
        ready = true;
        readyAt = Date.now() - started;
        performanceObservation = await samplePerformance(page, request.input?.performance, renderer.renderer_id);
        await pushPassed(item, { ...value, runtime: observed.runtime }, "ready");
      }
      else if (["state", "scene_transition", "scene_assert_state", "scene_timeline_trigger", "scene_timeline_mode", "scene_assert_timeline"].includes(item.action)) {
        if (["scene_assert_state", "scene_assert_timeline"].includes(item.action)) {
          const interfaceAvailable = await page.evaluate(({ action }) => {
            const scene = globalThis.__SCENE__;
            return action === "scene_assert_state" ? typeof scene?.getState === "function" : typeof scene?.getTimelineState === "function";
          }, { action: item.action });
          if (!interfaceAvailable) throw new Error(`scene observation interface is unavailable: ${item.action}`);
        }
        const value = await page.evaluate(async ({ action, params }) => {
          const scene = globalThis.__SCENE__;
          if (!scene) return { present: false };
          let result = true;
          if (action === "scene_transition") result = await scene.transition?.(params.entity_id, params.event);
          if (action === "scene_timeline_trigger") result = await scene.trigger?.(params.timeline_id, params.event);
          if (action === "scene_timeline_mode") result = await scene.setMotionMode?.(params.timeline_id, params.mode);
          if (action === "state" && typeof scene.getState === "function") result = await scene.getState(params.entity_id);
          const actualState = typeof scene.getState === "function" ? await scene.getState(params.entity_id) : (scene.entities?.[params.entity_id]?.state ?? scene.state ?? null);
          const actualTimeline = typeof scene.getTimelineState === "function" ? await scene.getTimelineState(params.timeline_id) : (scene.timelines?.[params.timeline_id] ?? null);
          return { present: true, result, state: actualState, timeline: actualTimeline };
        }, { action: item.action, params: parameters });
        if (!value.present) throw new Error("scene state interface is unavailable");
        if (item.action === "scene_assert_state" && parameters.expected_state !== undefined && value.state !== parameters.expected_state) throw new Error("scene state assertion did not observe the target state");
        if (item.action === "scene_assert_timeline" && parameters.expected_value !== undefined && value.timeline?.value !== parameters.expected_value) throw new Error("scene timeline assertion did not observe the target value");
        if (["scene_transition", "scene_timeline_trigger", "scene_timeline_mode"].includes(item.action) && value.result === false) throw new Error(`scene action did not execute: ${item.action}`);
        await pushPassed(item, { ...parameters, result: value.result, observed_state: value.state, observed_timeline: value.timeline }, parameters.expected_state || state);
      } else if (item.action === "seek") { const at = Number(item.at_ms ?? parameters.at_ms ?? 0); const value = await page.evaluate(async ({ atMs, params }) => { const scene = globalThis.__SCENE__; if (!scene?.seek) return { present: false }; const result = await scene.seek(atMs); const timeline = typeof scene.getTimelineState === "function" ? await scene.getTimelineState(params.timeline_id) : null; return { present: true, result, timeline }; }, { atMs: at, params: parameters }); if (!value.present) throw new Error("scene seek interface is unavailable"); await pushPassed(item, { at_ms: at, observed_timeline: value.timeline }); }
      else if (item.action === "capture") { if (!ready) throw new Error("capture happened before ready"); const relative = safeRelative(parameters.output_path); const outputPath = path.join(handoff, relative); await fs.mkdir(path.dirname(outputPath), { recursive: true }); await page.screenshot({ path: outputPath }); const bytes = await fs.readFile(outputPath); outputs.push({ path: relative, size: bytes.byteLength, sha256: sha256Bytes(bytes), kind: "image", source_action_sequence: item.sequence }); await pushPassed(item, { output_path: relative }); actions[actions.length - 1].output_path = relative; }
      else if (item.action === "inject_failure") {
        const failureType = parameters.type || "injected_failure";
        const stateValue = await page.evaluate(async ({ type, params }) => {
          const scene = globalThis.__SCENE__;
          if (scene?.injectFailure) return await scene.injectFailure(type, params);
          if (type === "webgl_unavailable") return Boolean(document.querySelector("canvas")?.getContext("webgl"));
          return { state: scene?.state ?? null, type };
        }, { type: failureType, params: parameters.parameters || {} });
        if (failureType === "webgl_unavailable" && stateValue === true) throw new Error("WebGL remained available after failure injection");
        await pushPassed(item, { type: failureType, result: stateValue }, request.input?.failure?.expected_state || "failed");
      }
      else if (item.action === "lifecycle") {
        const lifecycle = parameters.event || "lifecycle";
        const value = await page.evaluate(async ({ event, params }) => {
          const scene = globalThis.__SCENE__;
          if (scene?.lifecycle) return await scene.lifecycle(event, params);
          if (event === "page_hidden") { document.dispatchEvent(new Event("visibilitychange")); return { event, state: scene?.state ?? null }; }
          if (event === "route_leave") { window.dispatchEvent(new Event("pagehide")); return { event, state: scene?.state ?? null }; }
          if (event === "release" || event === "context_loss") return { event, state: scene?.state ?? null };
          return null;
        }, { event: lifecycle, params: parameters.parameters || {} });
        if (value === null) throw new Error(`scene lifecycle interface is unavailable: ${lifecycle}`);
        await pushPassed(item, { event: lifecycle, result: value }, lifecycle === "release" ? "released" : state);
      }
      else if (item.action === "teardown") {
        const release = await page.evaluate(async () => {
          const scene = globalThis.__SCENE__;
          if (!scene?.teardown) return { present: false };
          await scene.teardown();
          const snapshot = typeof scene.resourceSnapshot === "function" ? await scene.resourceSnapshot() : globalThis.__SCENE_RESOURCE_SNAPSHOT__;
          return { present: snapshot !== undefined && snapshot !== null, snapshot };
        });
        const observedRelease = await runtimeSnapshot(page, "released");
        if (request.input?.require_release_snapshot === true && (!release.present || !observedRelease.runtime.complete || hasLiveResources(observedRelease))) throw new Error("scene teardown did not produce a complete released resource snapshot");
        await pushPassed(item, { release_snapshot: release.snapshot || null, runtime_release: observedRelease }, "released");
      }
      else throw new Error(`unsupported action: ${item.action}`);
    }
  } catch (error) {
    const atMs = Date.now() - started;
    const failureSnapshot = await runtimeSnapshot(page, "failed").catch(() => snapshot("failed"));
    const failedItem = request.actions?.[actions.length] || { sequence: actions.length, action: "runner" };
    actions.push({ sequence: failedItem.sequence, action: failedItem.action, status: "failed", observed_at_ms: atMs, error: { code: "runner_failed", message: String(error?.message || error) }, observation: observation(failedItem.action, atMs, {}, "failed", failureSnapshot, failureSnapshot) });
    for (const item of (request.actions || []).slice(actions.length)) actions.push({ sequence: item.sequence, action: item.action, status: "not_run", observed_at_ms: atMs, error: { code: "previous_action_failed", message: "previous action failed" }, observation: observation(item.action, atMs, {}, "not_run", failureSnapshot, failureSnapshot) });
  }
  await Promise.allSettled(pendingResources);
  const status = actions.length === (request.actions || []).length && actions.every((item) => item.status === "passed") ? "passed" : "failed";
  const response = { schema_version: "1.0", protocol_version: "1.0", request_id: request.request_id, status, actions, outputs, error: status === "passed" ? null : { stage: "renderer", code: "runner_failed", message: "one or more renderer actions failed", retryable: false } };
  const downgrade = (code, message) => {
    response.status = "runtime_unavailable";
    response.error = { stage: "executor", code, message, retryable: true };
    const terminal = response.actions[response.actions.length - 1];
    if (terminal && terminal.status === "passed") {
      terminal.status = "failed";
      terminal.error = { code, message };
    }
  };
  if (!args.testOnly && response.status === "passed" && (!browserRuntimeIdentity.driver_sha256 || !browserRuntimeIdentity.image_digest)) {
    downgrade("browser_identity_missing", "fixed browser driver and image identity are required");
  }
  if (response.status === "passed" && request.input?.failure) {
    response.failure = { kind: request.input.failure.kind, observed: true, state: request.input.failure.expected_state, restore_observed: request.input.failure.kind === "context_loss" };
  }
  const finalRuntime = await runtimeSnapshot(page, state).catch(() => ({ runtime: {} }));
  const frameMs = performanceObservation ? percentile(performanceObservation.frame_samples_ms, 0.95) : 0;
  const metrics = {
    fps: frameMs > 0 ? 1000 / frameMs : 0,
    frame_ms: frameMs,
    draw_calls: finalRuntime.runtime?.draw_calls || 0,
    max_texture_size: finalRuntime.runtime?.max_texture_size || 0,
    texture_memory_mb: finalRuntime.runtime?.texture_memory_mb || 0,
    initial_ready_ms: readyAt,
  };
  if (status === "passed") {
    const now = new Date();
    try {
      response.receipt = signReceipt({ project_id: request.project_id, revision: request.revision, execution_id: request.execution_id, run_id: request.run_id, case_id: request.case_id, scene_id: request.scene_id, renderer_id: renderer.renderer_id, renderer_version: renderer.version, service_instance_id: renderer.service_instance_id, runtime_sha256: renderer.runtime_sha256, ...(renderer.image_digest ? { image_digest: renderer.image_digest } : {}), asset_sha256s: [], asset_dependencies: [], font_sha256s: [], scene_input_sha256: request.input.scene_input_sha256, scene_payload_sha256: request.input.scene_payload_sha256, renderer_payload_sha256: request.input.renderer_payload_sha256, request_id: request.request_id, request_sha256: requestSha256, runtime_dependencies: renderer.runtime_dependencies || [], actual_dependencies: actualDependencies, browser_runtime: browserRuntimeIdentity, lifecycle: LIFECYCLE, metrics, ...(performanceObservation ? { performance: performanceObservation } : {}), issued_at: now.toISOString(), expires_at: new Date(now.getTime() + 10 * 60 * 1000).toISOString(), ...responseBinding(response), ...(args.testOnly ? { test_only: true } : {}), resource_log: resourceLog });
    } catch (error) { downgrade("signing_unavailable", String(error?.message || error)); delete response.receipt; }
  }
  if (!args.testOnly && status === "passed") {
    let executionReceipt = null;
    let executionReceiptError = "independent execution receipt is required";
    if (typeof args.execution_receipt === "string") {
      try {
        await rejectSymlinkComponents(args.execution_receipt, "execution receipt contains a symbolic component");
        executionReceipt = await readJson(args.execution_receipt);
      } catch (error) {
        executionReceiptError = String(error?.message || error);
      }
    }
    if (executionReceipt && response.receipt) {
      response.execution_receipt = executionReceipt;
      response.status = "passed";
      response.error = null;
    } else if (response.receipt) {
      response.status = "runtime_unavailable";
      response.error = { stage: "executor", code: "execution_receipt_pending", message: executionReceiptError, retryable: true };
    }
  }
  await fs.mkdir(handoff, { recursive: true });
  await fs.writeFile(path.join(handoff, `${request.request_id}.json`), `${JSON.stringify(response)}\n`, { mode: 0o600 });
  await context.close().catch(() => {});
  await browser.close().catch(() => {});
  await new Promise((resolve) => serverInfo.server.close(resolve));
}

run().catch(async (error) => {
  await writeEarlyFailure(process.argv.slice(2), error);
  process.stderr.write(`${error?.stack || error}\n`);
  process.exitCode = 2;
});
