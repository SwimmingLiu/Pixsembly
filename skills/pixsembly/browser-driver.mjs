import crypto from "node:crypto";
import readline from "node:readline";
import { spawn } from "node:child_process";
import { chromium, firefox, webkit } from "playwright";

const browsers = { chromium, firefox, webkit };
let browser = null;
let context = null;
let page = null;
let browserId = null;
let browserVersion = null;
let sessionId = null;
let viewport = { width: 1280, height: 720 };
let dpr = 1;
let fixture = undefined;
let fixtureSet = false;
let pageServer = null;
let executionId = null;
let runId = null;
let failureInjection = null;
const failureRoutes = new Set();
const consoleErrors = [];
const resourceRecords = new Map();
const failedResourceRecords = new Map();

function stableJson(value) {
  if (Array.isArray(value)) return `[${value.map(stableJson).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stableJson(value[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

function jsonHash(value) {
  const serialized = stableJson(value);
  return `sha256:${crypto.createHash("sha256").update(serialized).digest("hex")}`;
}

function locator(value) {
  if (typeof value !== "string" || !value) throw new Error("locator is required");
  const trimmed = value.trim();
  if (/^[A-Za-z_][A-Za-z0-9_-]*$/.test(trimmed)) {
    // Acceptance records use names such as "settings-link" and "hero".
    // Resolve those names against the attributes emitted by every adapter;
    // callers can still pass a normal CSS selector when they need one.
    return page.locator(
      `[data-target="${trimmed}"], [data-focus-id="${trimmed}"], ` +
      `[data-component-id="${trimmed}"], [data-motion-target="${trimmed}"], ` +
      `#${trimmed}, ${trimmed}`,
    );
  }
  return page.locator(trimmed);
}

async function installInstrumentation() {
  if (!context) return;
  await context.addInitScript(() => {
    if (window.__PIXSEMBLY_INSTRUMENTATION__) return;
    const listeners = new Map();
    const timerTokens = new Map();
    const intervalTokens = new Map();
    const animationTokens = new Map();
    let nextId = 1;
    const targetIds = new WeakMap();
    const callbackIds = new WeakMap();
    const targetId = (target) => {
      if (!targetIds.has(target)) targetIds.set(target, nextId++);
      return targetIds.get(target);
    };
    const callbackId = (callback) => {
      if (!callbackIds.has(callback)) callbackIds.set(callback, nextId++);
      return callbackIds.get(callback);
    };
    const listenerKey = (target, type, callback, options) => {
      const capture = typeof options === "boolean" ? options : Boolean(options?.capture);
      return `${targetId(target)}:${type}:${callbackId(callback)}:${capture}`;
    };
    const originalAdd = EventTarget.prototype.addEventListener;
    const originalRemove = EventTarget.prototype.removeEventListener;
    EventTarget.prototype.addEventListener = function patchedAdd(type, callback, options) {
      if (callback) listeners.set(listenerKey(this, type, callback, options), true);
      return originalAdd.call(this, type, callback, options);
    };
    EventTarget.prototype.removeEventListener = function patchedRemove(type, callback, options) {
      if (callback) listeners.delete(listenerKey(this, type, callback, options));
      return originalRemove.call(this, type, callback, options);
    };
    const originalSetTimeout = window.setTimeout.bind(window);
    const originalClearTimeout = window.clearTimeout.bind(window);
    window.setTimeout = (callback, delay, ...args) => {
      let handle;
      const token = {};
      handle = originalSetTimeout(() => {
        timerTokens.delete(handle);
        if (typeof callback === "function") callback(...args);
      }, delay);
      timerTokens.set(handle, token);
      return handle;
    };
    window.clearTimeout = (handle) => {
      timerTokens.delete(handle);
      return originalClearTimeout(handle);
    };
    const originalSetInterval = window.setInterval.bind(window);
    const originalClearInterval = window.clearInterval.bind(window);
    window.setInterval = (callback, delay, ...args) => {
      const handle = originalSetInterval(() => {
        if (typeof callback === "function") callback(...args);
      }, delay);
      intervalTokens.set(handle, true);
      return handle;
    };
    window.clearInterval = (handle) => {
      intervalTokens.delete(handle);
      return originalClearInterval(handle);
    };
    const originalRequestAnimationFrame = window.requestAnimationFrame?.bind(window);
    const originalCancelAnimationFrame = window.cancelAnimationFrame?.bind(window);
    if (originalRequestAnimationFrame && originalCancelAnimationFrame) {
      window.requestAnimationFrame = (callback) => {
        let handle;
        handle = originalRequestAnimationFrame((timestamp) => {
          animationTokens.delete(handle);
          callback(timestamp);
        });
        animationTokens.set(handle, true);
        return handle;
      };
      window.cancelAnimationFrame = (handle) => {
        animationTokens.delete(handle);
        return originalCancelAnimationFrame(handle);
      };
    }
    window.__PIXSEMBLY_INSTRUMENTATION__ = {
      snapshot: () => ({
        listeners: listeners.size,
        timers: timerTokens.size + intervalTokens.size + animationTokens.size,
        source: "browser_instrumentation",
        complete: true,
      }),
    };
  });
}

async function start(request) {
  browserId = request.browser || "chromium";
  resourceRecords.clear();
  failedResourceRecords.clear();
  const type = browsers[browserId];
  if (!type) throw new Error(`unsupported browser: ${browserId}`);
  if (request.server_command) {
    const serverCommand = request.server_command;
    if (!Array.isArray(serverCommand.argv) || serverCommand.argv.length === 0 || serverCommand.argv.some((item) => typeof item !== "string" || !item)) {
      throw new Error("runtime_unavailable: page server command is invalid");
    }
    const cwd = typeof serverCommand.cwd === "string" && serverCommand.cwd ? `/workspace/${serverCommand.cwd === "." ? "" : serverCommand.cwd}` : "/workspace";
    pageServer = spawn(serverCommand.argv[0], serverCommand.argv.slice(1), { cwd, stdio: "ignore" });
    await waitForPageServer(request.server_url);
  }
  if (typeof request.expected_driver_sha256 !== "string" || request.expected_driver_sha256 !== request.driver_sha256) {
    throw new Error("runtime_unavailable: browser driver identity is not trusted");
  }
  if (!request.session_receipt || request.session_receipt.source !== "playwright-container" ||
      typeof request.session_receipt.key_id !== "string" || typeof request.session_receipt.signature !== "string") {
    throw new Error("runtime_unavailable: browser service signature is missing");
  }
  if (typeof request.session_receipt.session_id !== "string" || !request.session_receipt.session_id) {
    throw new Error("runtime_unavailable: browser service session id is missing");
  }
  sessionId = request.session_receipt.session_id;
  executionId = request.session_receipt.execution_id;
  runId = request.session_receipt.run_id;
  browser = await type.launch({ headless: true });
  browserVersion = browser.version();
  if (request.session_receipt.browser_id !== browserId || request.session_receipt.browser_version !== browserVersion) {
    throw new Error("runtime_unavailable: browser service receipt does not match the browser");
  }
  context = await browser.newContext({ viewport, deviceScaleFactor: dpr });
  await installInstrumentation();
  failureRoutes.clear();
  page = await context.newPage();
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.on("pageerror", (error) => consoleErrors.push(String(error)));
  page.on("response", (response) => {
    void recordResourceResponse(response);
  });
  page.on("requestfailed", (requestValue) => {
    const url = requestValue.url();
    if (!/^https?:/i.test(url)) return;
    failedResourceRecords.set(url, {
      url,
      method: requestValue.method(),
      failure: requestValue.failure()?.errorText || "request_failed",
    });
  });
  return { ...request.session_receipt };
}

async function recordResourceResponse(response) {
  const url = response.url();
  if (!/^https?:/i.test(url)) return;
  try {
    const body = await response.body();
    const headers = response.headers();
    resourceRecords.set(url, {
      url,
      method: response.request().method(),
      status: response.status(),
      content_type: headers["content-type"] || "",
      size: body.length,
      sha256: `sha256:${crypto.createHash("sha256").update(body).digest("hex")}`,
      failed: response.status() >= 400,
    });
  } catch (error) {
    resourceRecords.set(url, {
      url,
      method: response.request().method(),
      status: response.status(),
      content_type: response.headers()["content-type"] || "",
      size: null,
      sha256: null,
      failed: true,
      error: String(error),
    });
  }
}

async function resourceClosure() {
  await new Promise((resolve) => setTimeout(resolve, 50));
  const resources = [...resourceRecords.values()].sort((left, right) => left.url.localeCompare(right.url));
  const failures = [...failedResourceRecords.values()].sort((left, right) => left.url.localeCompare(right.url));
  return {
    schema_version: "1.0",
    source: "playwright-container",
    resources,
    failures,
    resource_closure_sha256: jsonHash({ resources, failures }),
    sampled_at_ms: Date.now(),
  };
}

async function waitForPageServer(url) {
  if (typeof url !== "string" || !url) throw new Error("runtime_unavailable: page server URL is missing");
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    if (pageServer && pageServer.exitCode !== null) {
      throw new Error("runtime_unavailable: page server exited before becoming ready");
    }
    try {
      await fetch(url);
      return;
    } catch (_error) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }
  throw new Error("runtime_unavailable: page server did not become ready");
}

async function exposeFixture() {
  if (!fixtureSet || !context || !page) return fixture;
  await context.addInitScript((value) => {
    window.__PIXSEMBLY_FIXTURE__ = value;
  }, fixture);
  await page.evaluate((value) => {
    window.__PIXSEMBLY_FIXTURE__ = value;
  }, fixture);
  return fixture;
}

async function setViewport(value) {
  if (typeof value === "string") {
    value = value === "mobile" ? { width: 390, height: 844 } : value === "desktop" ? { width: 1440, height: 900 } : viewport;
  }
  if (!value || typeof value.width !== "number" || typeof value.height !== "number") throw new Error("viewport is invalid");
  viewport = { width: value.width, height: value.height };
  await context.setViewportSize(viewport);
  return viewport;
}

async function setDpr(value) {
  if (typeof value !== "number" || value <= 0) throw new Error("DPR is invalid");
  dpr = value;
  // Device scale factor is fixed when a context is created. Recreate it and
  // preserve the current URL so the requested case cannot silently use 1x.
  const currentUrl = page ? page.url() : "about:blank";
  await context.close();
  context = await browser.newContext({ viewport, deviceScaleFactor: dpr });
  await installInstrumentation();
  page = await context.newPage();
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("pageerror", (error) => consoleErrors.push(String(error)));
  await exposeFixture();
  if (currentUrl && currentUrl !== "about:blank") await page.goto(currentUrl, { waitUntil: "networkidle" });
  return dpr;
}

async function visible(selector, expected) {
  const node = locator(selector);
  if (!(await node.first().isVisible())) return false;
  const text = await node.first().innerText().catch(() => "");
  return Array.isArray(expected) ? expected.every((item) => text.includes(String(item))) : true;
}

async function fontStatus(expectedFaces = [], timeoutMs = 10000) {
  if (!page || !page.evaluate) throw new Error("font status requires a page");
  if (!Array.isArray(expectedFaces)) throw new Error("font faces are invalid");
  const result = await page.evaluate(async ({ expected, timeout }) => {
    const startedAt = performance.now();
    const faces = expected.map((face) => ({
      family: String(face.family || "").trim(),
      weight: String(face.weight || "400"),
      style: String(face.style || "normal"),
      url: String(face.url || ""),
      font_file: String(face.font_file || ""),
      sha256: face.sha256 || null,
      target: face.target ? String(face.target) : null,
      font_size_px: face.font_size_px,
      line_height_px: face.line_height_px,
      letter_spacing_px: face.letter_spacing_px,
    }));
    const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const loadFace = async (face) => {
      const descriptor = `${face.style} ${face.weight} 16px "${face.family.replaceAll('"', '')}"`;
      try {
        const loaded = await document.fonts.load(descriptor);
        const target = face.target ? document.querySelector(face.target) : null;
        if (face.target && !target) return { ...face, loaded_count: loaded.length, target_status: "missing" };
        if (!target) return { ...face, loaded_count: loaded.length };
        const style = getComputedStyle(target);
        const computed = {
          font_family: style.fontFamily,
          font_size: style.fontSize,
          font_weight: style.fontWeight,
          line_height: style.lineHeight,
          letter_spacing: style.letterSpacing,
        };
        const family = String(style.fontFamily || "").split(",", 1)[0].trim().replaceAll('"', "").toLowerCase();
        const expectedFamily = face.family.replaceAll('"', "").toLowerCase();
        const cssNumber = (value, allowNormal = false) => {
          if (allowNormal && value === "normal") return 0;
          const parsed = Number.parseFloat(String(value).replace(/px$/, ""));
          return Number.isFinite(parsed) ? parsed : null;
        };
        const numbersMatch = (expectedValue, actualValue, allowNormal = false) => {
          if (expectedValue === undefined || expectedValue === null) return true;
          const parsed = cssNumber(actualValue, allowNormal);
          return parsed !== null && Math.abs(parsed - Number(expectedValue)) <= 0.01;
        };
        const matched = family === expectedFamily
          && String(style.fontWeight) === face.weight
          && numbersMatch(face.font_size_px, style.fontSize)
          && numbersMatch(face.line_height_px, style.lineHeight)
          && numbersMatch(face.letter_spacing_px, style.letterSpacing, true);
        return { ...face, loaded_count: loaded.length, target_status: matched ? "matched" : "mismatch", computed };
      } catch (error) {
        return { ...face, loaded_count: 0, error: String(error) };
      }
    };
    let loaded = [];
    while (performance.now() - startedAt <= timeout) {
      if (document.fonts && document.fonts.ready) await document.fonts.ready;
      loaded = await Promise.all(faces.map(loadFace));
      const allLoaded = loaded.every((face) => {
        if (!face.family || face.loaded_count < 1) return false;
        const loadedInDocument = Array.from(document.fonts || []).some((candidate) =>
          (candidate.family === `"${face.family}"` || candidate.family === face.family)
            && String(candidate.weight) === face.weight
            && candidate.style === face.style
            && candidate.status === "loaded",
        );
        return loadedInDocument && (!face.target || face.target_status === "matched");
      });
      if (allLoaded) {
        return {
          status: "loaded",
          sampled_at_ms: performance.now(),
          wait_ms: performance.now() - startedAt,
          faces: loaded.map((face) => ({ ...face, status: "loaded" })),
          document_status: document.fonts?.status || "unsupported",
        };
      }
      await wait(50);
    }
    return {
      status: "failed",
      sampled_at_ms: performance.now(),
      wait_ms: performance.now() - startedAt,
      faces: loaded.map((face) => ({ ...face, status: face.loaded_count > 0 ? "loaded" : "error" })),
      document_status: document.fonts?.status || "unsupported",
    };
  }, { expected: expectedFaces, timeout: timeoutMs });
  if (!result || result.status !== "loaded") throw new Error("declared fonts did not load");
  return result;
}

async function accessibilitySnapshot() {
  const domInventory = await page.locator("body").evaluate((body) => {
    const implicitRoles = {
      A: "link",
      BUTTON: "button",
      H1: "heading",
      H2: "heading",
      H3: "heading",
      IMG: "img",
      INPUT: "textbox",
      MAIN: "main",
      NAV: "navigation",
    };
    const selectors = "*";
    const isFocusable = (node) => {
      if (!(node instanceof HTMLElement) || node.hasAttribute("disabled") || node.getAttribute("aria-disabled") === "true") return false;
      const tabIndex = node.getAttribute("tabindex");
      if (tabIndex !== null) return Number(tabIndex) >= 0;
      return ["A", "BUTTON", "INPUT", "SELECT", "TEXTAREA", "SUMMARY"].includes(node.tagName);
    };
    const nodes = Array.from(body.querySelectorAll(selectors))
      .filter((node) => node.getAttribute("aria-hidden") !== "true")
      .map((node) => {
        const role = node.getAttribute("role") || implicitRoles[node.tagName] || node.tagName.toLowerCase();
        const labelledBy = node.getAttribute("aria-labelledby");
        const labelledText = labelledBy
          ? labelledBy.split(/\s+/).map((id) => document.getElementById(id)?.textContent || "").join(" ")
          : "";
        const name = (node.getAttribute("aria-label") || labelledText || node.getAttribute("alt") || node.getAttribute("title") || (isFocusable(node) ? node.textContent : "") || "").trim();
        const requiredName = ["button", "link", "img", "textbox", "checkbox", "radio", "combobox", "heading", "tab"].includes(role);
        return {
          role,
          name,
          tag: node.tagName.toLowerCase(),
          id: node.id || null,
          required_name: requiredName,
          focusable: isFocusable(node),
          tab_index: node.getAttribute("tabindex"),
          labelled_by: labelledBy || null,
          expanded: node.getAttribute("aria-expanded"),
          pressed: node.getAttribute("aria-pressed"),
          selected: node.getAttribute("aria-selected"),
        };
      });
    const relationshipErrors = nodes.flatMap((node) => (node.labelled_by || "").split(/\s+/).filter(Boolean).filter((id) => !document.getElementById(id)));
    const named = nodes.filter((node) => !node.required_name || node.name);
    const focusOrder = nodes.filter((node) => node.focusable).map((node) => node.id || `${node.role}:${node.name}`);
    return {
      // This is a full DOM-derived inventory, not the browser's accessibility
      // tree. It is useful for diagnostics but cannot pass production a11y.
      complete: false,
      source: "dom-derived",
      role: "document",
      name: document.title || "",
      tree_node_count: nodes.length,
      interactive_count: nodes.filter((node) => node.required_name).length,
      missing_name_count: nodes.filter((node) => node.required_name && !node.name).length,
      focusable_count: focusOrder.length,
      focus_order: focusOrder,
      focus_path_complete: false,
      relationship_errors: [...new Set(relationshipErrors)],
      children: named,
    };
  });
  const accessibilityApi = page.accessibility;
  if (!accessibilityApi || typeof accessibilityApi.snapshot !== "function") return domInventory;
  try {
    const tree = await accessibilityApi.snapshot({ interestingOnly: false });
    if (!tree) return domInventory;
    const requiredRoles = new Set(["button", "link", "img", "textbox", "checkbox", "radio", "combobox", "heading", "tab"]);
    let treeNodeCount = 0;
    let missingNameCount = 0;
    const visit = (node) => {
      if (!node || typeof node !== "object") return;
      treeNodeCount += 1;
      if (requiredRoles.has(node.role) && !(typeof node.name === "string" && node.name.trim())) missingNameCount += 1;
      for (const child of Array.isArray(node.children) ? node.children : []) visit(child);
    };
    visit(tree);
    return {
      ...domInventory,
      complete: true,
      source: "playwright-accessibility",
      role: tree.role || "document",
      name: tree.name || domInventory.name,
      tree_node_count: treeNodeCount,
      interactive_count: domInventory.interactive_count,
      missing_name_count: missingNameCount,
      focus_path_complete: true,
      tree,
    };
  } catch (_error) {
    return domInventory;
  }
}

async function animationTrace(selector, reducedMotion, capturePoints, capturePointTimes, suppliedDurationMs, suppliedDelayMs) {
  await context.emulateMedia({ reducedMotion: reducedMotion ? "reduce" : "no-preference" });
  const trace = await locator(selector).first().evaluate(async (node, timing) => {
    const canvas = node instanceof HTMLCanvasElement ? node : node.querySelector("canvas");
    const sceneHost = node instanceof Element
      ? (node.closest("[data-scene-id]") || node)
      : null;
    const sceneRenderer = sceneHost?.__PIXSEMBLY_SCENE_RENDERER__ || null;
    const canvasSample = () => {
      if (!canvas) return null;
      const width = canvas.width;
      const height = canvas.height;
      let values = [];
      try {
        const context2d = canvas.getContext("2d");
        if (context2d && width > 0 && height > 0) {
          values = Array.from(context2d.getImageData(0, 0, width, height).data);
        } else {
          const gl = canvas.getContext("webgl2") || canvas.getContext("webgl") || canvas.getContext("experimental-webgl");
          if (gl && width > 0 && height > 0) {
            const pixels = new Uint8Array(width * height * 4);
            gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
            values = Array.from(pixels);
          }
        }
      } catch (_error) {
        values = [];
      }
      let hash = 0;
      for (const value of values) hash = ((hash * 31) + value) >>> 0;
      return { width, height, sample_hash: hash, readable: values.length > 0 };
    };
    const traceStartedAt = performance.now();
    const read = () => {
      const sampledAt = performance.now();
      const style = getComputedStyle(node);
      const rect = node.getBoundingClientRect();
      return {
        sampled_at_ms: sampledAt,
        elapsed_ms: Math.max(0, sampledAt - traceStartedAt),
        opacity: style.opacity,
        transform: style.transform,
        animationName: style.animationName,
        animationDuration: style.animationDuration,
        animationDelay: style.animationDelay,
        animationTimingFunction: style.animationTimingFunction,
        x: rect.x,
        y: rect.y,
        width: rect.width,
        height: rect.height,
        resource_state: {
          document_ready: document.readyState,
          fonts: document.fonts ? {
            status: document.fonts.status,
            faces: Array.from(document.fonts).map((font) => ({
              family: font.family,
              style: font.style,
              weight: font.weight,
              stretch: font.stretch,
              status: font.status,
            })).sort((left, right) => `${left.family}/${left.weight}`.localeCompare(`${right.family}/${right.weight}`)),
          } : { status: "unsupported", faces: [] },
          images: Array.from(document.images).reduce((state, image) => {
            state.total += 1;
            if (!image.complete) state.pending += 1;
            else if (image.naturalWidth === 0) state.failed += 1;
            return state;
          }, { total: 0, pending: 0, failed: 0 }),
        },
        canvas: canvasSample(),
      };
    };
    const first = read();
    const cssTimeMs = (value) => {
      const match = /^(-?(?:\d+\.?\d*|\.\d+))(ms|s)$/.exec(String(value).split(",")[0].trim());
      if (!match) return 0;
      const amount = Number(match[1]);
      return Number.isFinite(amount) ? amount * (match[2] === "s" ? 1000 : 1) : 0;
    };
    const cssDurationMs = Math.max(0, cssTimeMs(first.animationDuration));
    const cssDelayMs = Math.max(0, cssTimeMs(first.animationDelay));
    const hasProvidedDuration = typeof timing?.duration_ms === "number" && Number.isFinite(timing.duration_ms) && timing.duration_ms >= 0;
    const hasProvidedDelay = typeof timing?.delay_ms === "number" && Number.isFinite(timing.delay_ms) && timing.delay_ms >= 0;
    const durationMs = hasProvidedDuration ? timing.duration_ms : (canvas ? 0 : cssDurationMs);
    const delayMs = hasProvidedDelay ? timing.delay_ms : (canvas ? 0 : cssDelayMs);
    const frameMs = 1000 / 60;
    const requested = Array.isArray(capturePoints)
      ? capturePoints.filter((point) => typeof point === "string" && point.trim())
      : [];
    const normalPoints = requested.filter((point) => point !== "reduced_motion");
    const points = reducedMotion
      ? (normalPoints.length ? normalPoints : ["reduced_motion"])
      : (normalPoints.length ? normalPoints : ["start", "trigger", "mid", "end"]);
    const targetFor = (point) => {
      if (capturePointTimes && typeof capturePointTimes === "object" &&
          Number.isFinite(Number(capturePointTimes[point]))) {
        return Math.max(0, Number(capturePointTimes[point]));
      }
      if (point === "start" || point === "reduced_motion") return 0;
      if (point === "trigger") return frameMs;
      if (point === "mid") return Math.max(frameMs, delayMs + durationMs / 2);
      if (point === "end") return Math.max(frameMs, delayMs + durationMs);
      return frameMs;
    };
    const scheduled = points
      .map((point, index) => ({ point, index, target_ms: targetFor(point) }))
      .sort((left, right) => left.target_ms - right.target_ms || left.index - right.index);
    const waitUntil = async (targetMs) => {
      while (performance.now() - traceStartedAt < targetMs) {
        const remaining = targetMs - (performance.now() - traceStartedAt);
        if (remaining > frameMs) {
          await new Promise((resolve) => setTimeout(resolve, Math.max(0, remaining - frameMs / 2)));
        } else {
          await new Promise((resolve) => requestAnimationFrame(() => resolve()));
        }
      }
    };
    const samples = [];
    let previousTarget = 0;
    for (const { point, target_ms: targetMs } of scheduled) {
      const target = Math.max(previousTarget, targetMs);
      await waitUntil(target);
      if (sceneRenderer && typeof sceneRenderer.seek === "function") sceneRenderer.seek(target);
      samples.push({ point, ...read() });
      previousTarget = target;
    }
    if (!samples.length) samples.push({ point: "start", ...first });
    return {
      duration_ms: durationMs,
      render_surface: canvas ? "canvas" : "dom",
      samples,
    };
  }, { duration_ms: suppliedDurationMs, delay_ms: suppliedDelayMs });
  const samples = trace.samples.map((sample) => {
    const content = { ...sample };
    delete content.point;
    delete content.sampled_at_ms;
    delete content.elapsed_ms;
    delete content.content_sha256;
    return { ...sample, content_sha256: jsonHash(content) };
  });
  return {
    ...trace,
    samples,
    changed: new Set(samples.map((sample) => sample.content_sha256)).size > 1,
  };
}

async function performanceSnapshot(selector) {
  return locator(selector).first().evaluate(async (node) => {
    const warmupMs = 500;
    const sampleWindowMs = 1000;
    const minimumSamples = 30;
    const warmupStarted = performance.now();
    await new Promise((resolve) => {
      const wait = (timestamp) => {
        if (timestamp - warmupStarted >= warmupMs) resolve();
        else requestAnimationFrame(wait);
      };
      requestAnimationFrame(wait);
    });
    const sceneHost = node instanceof Element
      ? (node.closest("[data-scene-id]") || node)
      : null;
    const sceneRenderer = sceneHost?.__PIXSEMBLY_SCENE_RENDERER__ || null;
    if (sceneRenderer && typeof sceneRenderer.resetMetrics === "function") {
      sceneRenderer.resetMetrics();
    }
    const sampleStarted = performance.now();
    const frameSamples = await new Promise((resolve) => {
      const samples = [];
      let previous = null;
      const collect = (timestamp) => {
        if (previous !== null) samples.push(timestamp - previous);
        previous = timestamp;
        if (timestamp - sampleStarted >= sampleWindowMs && samples.length >= minimumSamples) resolve(samples);
        else requestAnimationFrame(collect);
      };
      requestAnimationFrame(collect);
    });
    const sampleEnded = performance.now();
    const firstFrame = frameSamples.length ? sampleStarted + frameSamples[0] : null;
    const navigation = performance.getEntriesByType("navigation")[0];
    const canvas = node instanceof HTMLCanvasElement ? node : node.querySelector("canvas");
    const meanFrameMs = frameSamples.length
      ? frameSamples.reduce((sum, value) => sum + value, 0) / frameSamples.length
      : null;
    const fps = meanFrameMs && meanFrameMs > 0 ? 1000 / meanFrameMs : null;
    const sortedFrameSamples = [...frameSamples].sort((left, right) => left - right);
    const percentile = (values, fraction) => values.length
      ? values[Math.min(values.length - 1, Math.floor((values.length - 1) * fraction))]
      : null;
    const frameMsP95 = percentile(sortedFrameSamples, 0.95);
    const longTasks = performance.getEntriesByType("longtask").map((entry) => ({
      start_time: entry.startTime,
      duration_ms: entry.duration,
    }));
    const webglCanvas = document.createElement("canvas");
    const gl = webglCanvas.getContext("webgl2") || webglCanvas.getContext("webgl") || webglCanvas.getContext("experimental-webgl");
    const maxTextureSize = gl ? gl.getParameter(gl.MAX_TEXTURE_SIZE) : null;
    const paint = performance.getEntriesByName("first-contentful-paint")[0]
      || performance.getEntriesByName("first-paint")[0];
    const initialReadyMs = paint && typeof paint.startTime === "number"
      ? paint.startTime
      : null;
    const rendererMetrics = sceneRenderer && typeof sceneRenderer.getMetrics === "function"
      ? sceneRenderer.getMetrics()
      : null;
    const rendererReceipt = sceneRenderer && typeof sceneRenderer.getReceipt === "function"
      ? sceneRenderer.getReceipt()
      : null;
    if (rendererReceipt && rendererReceipt.source === "pixsembly-scene-renderer" &&
        (rendererReceipt.execution_id !== executionId || rendererReceipt.run_id !== runId)) {
      throw new Error("scene renderer receipt is not bound to this browser session");
    }
    const rendererDrawCalls = rendererMetrics && Number.isFinite(rendererMetrics.draw_calls)
      ? rendererMetrics.draw_calls
      : null;
    const rendererTextureSize = rendererMetrics && Number.isFinite(rendererMetrics.max_texture_size)
      ? rendererMetrics.max_texture_size
      : null;
    const rendererTextureMemory = rendererMetrics && Number.isFinite(rendererMetrics.texture_memory_mb)
      ? rendererMetrics.texture_memory_mb
      : null;
    const rendererReadyMs = rendererMetrics && Number.isFinite(rendererMetrics.initial_ready_ms)
      ? rendererMetrics.initial_ready_ms
      : null;
    return {
      fps,
      frame_ms: frameMsP95,
      frame_statistic: "p95",
      mean_frame_ms: meanFrameMs,
      long_tasks: longTasks,
      draw_calls: rendererDrawCalls,
      max_texture_size: rendererTextureSize ?? maxTextureSize,
      texture_memory_mb: rendererTextureMemory,
      initial_ready_ms: rendererReadyMs ?? initialReadyMs,
      canvas: canvas ? { width: canvas.width, height: canvas.height } : null,
      frame_samples_ms: frameSamples,
      sample_count: frameSamples.length,
      navigation: navigation ? {
        dom_content_loaded_ms: navigation.domContentLoadedEventEnd,
        load_event_ms: navigation.loadEventEnd,
      } : null,
      sampled_at_ms: sampleStarted,
      warmup_ms: warmupMs,
      sample_window_ms: sampleEnded - sampleStarted,
      metric_sample_start_ms: sampleStarted,
      metric_sample_end_ms: sampleEnded,
      metric_sample_window_ms: sampleEnded - sampleStarted,
      first_frame_ms: firstFrame === null ? null : firstFrame - sampleStarted,
      renderer_receipt: rendererReceipt,
      renderer_metrics: rendererMetrics,
      // The driver independently samples frame timing. Renderer-owned
      // metrics are still required for a production performance pass.
      measurement_source: "browser-driver-frame-sampling",
    };
  });
}

async function sceneHost(sceneId) {
  if (typeof sceneId !== "string" || !sceneId) throw new Error("scene_id is required");
  const host = page.locator(`[data-scene-id="${sceneId.replaceAll('"', '\\"')}"]`).first();
  if (!(await host.count())) throw new Error(`scene was not found: ${sceneId}`);
  return host;
}

async function sceneTransition(sceneId, entityId, event) {
  const host = await sceneHost(sceneId);
  return host.evaluate((node, input) => {
    const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
    if (!renderer || typeof renderer.transition !== "function") throw new Error("scene renderer is unavailable");
    const accepted = renderer.transition(input.entityId, input.event);
    if (!accepted) throw new Error("scene transition was rejected");
    return { accepted: true, state_id: renderer.state()?.[input.entityId] || null };
  }, { entityId, event });
}

async function sceneState(sceneId, entityId) {
  const host = await sceneHost(sceneId);
  return host.evaluate((node, input) => {
    const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
    if (!renderer || typeof renderer.state !== "function") throw new Error("scene renderer is unavailable");
    const states = renderer.state();
    return { scene_id: input.sceneId, entity_id: input.entityId, state_id: states?.[input.entityId] || null };
  }, { sceneId, entityId });
}

async function injectFailure(failureKind, parameters = {}) {
  if (typeof failureKind !== "string" || !failureKind || !parameters || typeof parameters !== "object") {
    throw new Error("controlled failure injection is invalid");
  }
  failureInjection = { protocol_version: "1.0", type: failureKind, parameters };
  if (!["resource_failure", "webgl_unavailable", "context_loss", "page_hidden", "route_leave", "release"].includes(failureKind)) {
    throw new Error(`controlled failure type is unsupported: ${failureKind}`);
  }
  if (failureKind === "resource_failure" && context) {
    const pattern = typeof parameters.url_pattern === "string" && parameters.url_pattern
      ? parameters.url_pattern
      : "**/assets/**";
    if (!failureRoutes.has(pattern)) {
      await context.route(pattern, (route) => route.abort("failed").catch(() => {}));
      failureRoutes.add(pattern);
    }
  }
  if (failureKind === "webgl_unavailable" && context) {
    await context.addInitScript(() => {
      const originalGetContext = HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext = function getContext(kind, ...args) {
        if (typeof kind === "string" && /^(webgl|experimental-webgl)/i.test(kind)) return null;
        return originalGetContext.call(this, kind, ...args);
      };
    });
  }
  if (context) {
    await context.addInitScript((value) => {
      window.__PIXSEMBLY_FAILURE_INJECTION__ = value;
    }, failureInjection);
  }
  if (page) {
    await page.evaluate((value) => {
      window.__PIXSEMBLY_FAILURE_INJECTION__ = value;
    }, failureInjection);
  }
  return { ...failureInjection, applied: true, test_only: true };
}

async function sceneTimelineTrigger(sceneId, timelineId, event) {
  const host = await sceneHost(sceneId);
  return host.evaluate((node, input) => {
    const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
    if (!renderer || typeof renderer.trigger !== "function") throw new Error("scene renderer cannot trigger timelines");
    const result = renderer.trigger(input.timelineId, input.event);
    if (result === false) throw new Error("scene timeline trigger was rejected");
    return { triggered: true, timeline_id: input.timelineId, event: input.event, state: renderer.state?.() || {} };
  }, { timelineId, event });
}

async function sceneTimelineMode(sceneId, timelineId, mode) {
  const host = await sceneHost(sceneId);
  return host.evaluate((node, input) => {
    const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
    if (!renderer || typeof renderer.setMotionMode !== "function") throw new Error("scene renderer cannot set motion mode");
    const result = renderer.setMotionMode(input.timelineId, input.mode);
    if (result === false) throw new Error("scene timeline mode was rejected");
    return { mode: input.mode, timeline_id: input.timelineId };
  }, { timelineId, mode });
}

async function waitForStableLifecycle() {
  if (!page) return;
  await page.evaluate(() => new Promise((resolve) => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      resolve();
    };
    const frame = () => requestAnimationFrame(() => requestAnimationFrame(finish));
    frame();
    setTimeout(finish, 100);
  }));
}

async function sceneSeek(sceneId, timelineId, atMs, samplePoint = null) {
  const host = await sceneHost(sceneId);
  return host.evaluate((node, input) => {
    const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
    if (!renderer || typeof renderer.seek !== "function") throw new Error("scene renderer cannot seek timelines");
    const elapsed = renderer.seek(input.atMs);
    const capture = typeof renderer.capture === "function" ? renderer.capture() : "";
    const receipt = typeof renderer.getReceipt === "function" ? renderer.getReceipt() : null;
    const canvas = node.querySelector("canvas");
    return {
      scene_id: input.sceneId,
      timeline_id: input.timelineId,
      sample_point: input.samplePoint,
      at_ms: elapsed,
      state: typeof renderer.state === "function" ? renderer.state() : {},
      timeline_values: typeof renderer.timelineValues === "function"
        ? renderer.timelineValues(input.timelineId)
        : [],
      canvas: canvas ? {
        width: canvas.width,
        height: canvas.height,
        dpr: window.devicePixelRatio || 1,
      } : null,
      content_sha256: jsonHash(capture),
      receipt,
    };
  }, { sceneId, timelineId, atMs, samplePoint });
}

async function sceneAssertFailure(sceneId, failureKind, expectedState) {
  const host = await sceneHost(sceneId);
  return host.evaluate((node, input) => {
    const state = node.dataset.sceneState || "";
    const resources = node.dataset.sceneResources || "";
    const lifecycle = node.dataset.sceneLifecycle || "";
    const receipt = node.__PIXSEMBLY_SCENE_RENDERER__?.getReceipt?.() || null;
    const observed = state === "fallback"
      ? "fallback"
      : lifecycle === "page_hidden"
        ? "paused"
        : resources === "released" ? "released" : state;
    if (observed !== input.expectedState) {
      throw new Error(`scene failure state ${observed || "unknown"} does not match ${input.expectedState}`);
    }
    return { scene_id: input.sceneId, failure_kind: input.failureKind, expected_state: input.expectedState, state: observed, receipt };
  }, { sceneId, failureKind, expectedState });
}

async function sceneLifecycle(sceneId, event) {
  const host = await sceneHost(sceneId);
  const availability = await host.evaluate((node, input) => {
    const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
    if (!renderer || typeof renderer.lifecycle !== "function") {
      return { scene_id: input.sceneId, event: input.event, supported: false, observed: false };
    }
    return { scene_id: input.sceneId, event: input.event, supported: true, observed: false };
  }, { sceneId, event });
  if (!availability.supported) return availability;

  if (event === "page_hidden") {
    await page.evaluate(() => {
      try {
        Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
      } catch (_error) {
        window.__PIXSEMBLY_VISIBILITY_OVERRIDE__ = "hidden";
      }
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await waitForStableLifecycle();
    return host.evaluate((node, input) => {
      const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
      const observation = renderer?.stabilizeLifecycle?.()
        || renderer?.lifecycleEvents?.().slice(-1)[0]
        || null;
      const observed = node.dataset.sceneLifecycle === "page_hidden" && node.dataset.sceneLifecycleObserved === "true";
      return {
        scene_id: input.sceneId,
        event: input.event,
        supported: true,
        observed,
        state: observed ? "paused" : null,
        source: "visibilitychange",
        observation,
        lifecycle_events: renderer?.lifecycleEvents?.() || [],
        resources: node.dataset.sceneResources || null,
        receipt: renderer?.getReceipt?.() || null,
      };
    }, { sceneId, event });
  }

  if (event === "route_leave") {
    await page.evaluate(() => {
      const eventObject = typeof PageTransitionEvent === "function"
        ? new PageTransitionEvent("pagehide", { persisted: false })
        : new Event("pagehide");
      window.dispatchEvent(eventObject);
    });
    await waitForStableLifecycle();
    return host.evaluate((node, input) => {
      const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
      const observation = renderer?.stabilizeLifecycle?.()
        || renderer?.lifecycleEvents?.().slice(-1)[0]
        || null;
      const observed = node.dataset.sceneLifecycle === "route_leave" && node.dataset.sceneLifecycleObserved === "true";
      return {
        scene_id: input.sceneId,
        event: input.event,
        supported: true,
        observed,
        state: observed ? "released" : null,
        source: "pagehide",
        observation,
        lifecycle_events: renderer?.lifecycleEvents?.() || [],
        resources: node.dataset.sceneResources || null,
        receipt: renderer?.getReceipt?.() || null,
      };
    }, { sceneId, event });
  }

  return host.evaluate(async (node, input) => {
    const renderer = node.__PIXSEMBLY_SCENE_RENDERER__;
    if (!renderer || typeof renderer.lifecycle !== "function") {
      return { scene_id: input.sceneId, event: input.event, supported: false, observed: false };
    }
    if (input.event === "context_loss") {
      const canvas = node.querySelector("canvas");
      const context = canvas?.getContext("webgl2") || canvas?.getContext("webgl") || canvas?.getContext("experimental-webgl");
      const extension = context?.getExtension("WEBGL_lose_context");
      if (!context || !extension) {
        return {
          scene_id: input.sceneId,
          event: input.event,
          supported: false,
          observed: false,
          reason: "the page did not expose a WebGL context-loss extension",
        };
      }
      return new Promise((resolve) => {
        const timer = setTimeout(() => resolve({
          scene_id: input.sceneId,
          event: input.event,
          supported: false,
          observed: false,
          reason: "WebGL context loss was not observed",
        }), 1000);
        let lossResult = null;
        let restored = false;
        const finish = (restoreResult = null) => {
          clearTimeout(timer);
          resolve({
            scene_id: input.sceneId,
            event: input.event,
            supported: lossResult?.supported !== false,
            observed: lossResult?.observed === true,
            state: lossResult?.state || null,
            observation: lossResult?.observation || null,
            restore_supported: restoreResult?.supported !== false,
            restore_observed: restoreResult?.observed === true,
            restore_observation: restoreResult?.observation || null,
            resources: node.dataset.sceneResources || null,
            receipt: renderer.getReceipt?.() || null,
          });
        };
        canvas.addEventListener("webglcontextlost", () => {
          lossResult = renderer.lifecycle(input.event);
          try {
            extension.restoreContext();
          } catch (_error) {
            finish();
          }
        }, { once: true });
        canvas.addEventListener("webglcontextrestored", () => {
          if (restored) return;
          restored = true;
          const restoreResult = typeof renderer.lifecycle === "function"
            ? renderer.lifecycle("context_restore")
            : { supported: false, observed: false };
          finish(restoreResult);
        }, { once: true });
        extension.loseContext();
      });
    }
    const result = renderer.lifecycle(input.event);
    await new Promise((resolve) => setTimeout(resolve, 0));
    const observation = renderer.stabilizeLifecycle?.() || result?.observation || null;
    return {
      scene_id: input.sceneId,
      event: input.event,
      supported: result?.supported !== false,
      observed: result?.observed === true,
      state: result?.state || null,
      observation,
      resources: node.dataset.sceneResources || null,
      receipt: renderer.getReceipt?.() || null,
    };
  }, { sceneId, event });
}

async function handle(request) {
  switch (request.action) {
    case "start": return start(request);
    case "set_viewport": return setViewport(request.value);
    case "set_device_scale_factor": return setDpr(request.value);
    case "set_fixture": fixture = request.value; fixtureSet = true; return exposeFixture();
    case "navigate": await page.goto(request.value, { waitUntil: "networkidle" }); return page.url();
    case "click": await locator(request.value).first().click(); return true;
    case "fill": await locator(request.locator).first().fill(String(request.value ?? "")); return true;
    case "press": await page.keyboard.press(String(request.value || "")); return true;
    case "focus": await locator(request.value).first().focus(); return await page.evaluate(() => document.activeElement?.getAttribute("data-focus-id") || document.activeElement?.id || document.activeElement?.tagName.toLowerCase() || "");
    case "url": return page.url();
    case "visible": return visible(request.locator, request.expected);
    case "font_status": return fontStatus(request.faces || [], request.timeout_ms);
    case "screenshot": {
      const value = request.value && typeof request.value === "object"
        ? request.value
        : { path: request.value, mode: "full-page" };
      const mode = value.mode || "full-page";
      if (!["viewport", "element", "full-page"].includes(mode)) throw new Error("screenshot mode is invalid");
      if (typeof value.path !== "string" || !value.path) throw new Error("screenshot path is missing");
      if (mode === "element") {
        if (typeof value.locator !== "string" || !value.locator) throw new Error("element screenshot locator is missing");
        await page.locator(value.locator).first().screenshot({ path: value.path });
      } else {
        await page.screenshot({ path: value.path, fullPage: mode === "full-page" });
      }
      return { mode, locator: mode === "element" ? value.locator : null };
    }
    case "accessibility_snapshot": return accessibilitySnapshot();
    case "console_errors": return consoleErrors;
    case "resource_closure": return resourceClosure();
    case "animation_trace": return animationTrace(
      request.value,
      request.reduced_motion === true,
      request.capture_points,
      request.capture_point_times,
      request.duration_ms,
      request.delay_ms,
    );
    case "performance_snapshot": return performanceSnapshot(request.value);
    case "scene_transition": return sceneTransition(request.scene_id, request.entity_id, request.event);
    case "scene_state": return sceneState(request.scene_id, request.entity_id);
    case "inject_failure": return injectFailure(request.failure_kind, request.parameters || {});
    case "scene_timeline_trigger": return sceneTimelineTrigger(request.scene_id, request.timeline_id, request.event);
    case "scene_timeline_mode": return sceneTimelineMode(request.scene_id, request.timeline_id, request.mode);
    case "scene_seek": return sceneSeek(request.scene_id, request.timeline_id, request.at_ms, request.sample_point || null);
    case "scene_assert_timeline": return sceneSeek(request.scene_id, request.timeline_id, request.at_ms, request.sample_point || null);
    case "scene_assert_failure": return sceneAssertFailure(request.scene_id, request.failure_kind, request.expected_state);
    case "scene_lifecycle": return sceneLifecycle(request.scene_id, request.event);
    case "browser_version": return browserVersion;
    case "focus_value": return await page.evaluate(() => document.activeElement?.getAttribute("data-focus-id") || document.activeElement?.id || document.activeElement?.tagName.toLowerCase() || "");
    case "receipt": return request.receipt;
    case "close":
      await browser?.close();
      if (pageServer) {
        pageServer.kill("SIGTERM");
        pageServer = null;
      }
      return true;
    default: throw new Error(`unsupported action: ${request.action}`);
  }
}

process.on("exit", () => {
  if (pageServer) pageServer.kill("SIGTERM");
});

const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let sequence = 0;
for await (const line of input) {
  if (!line.trim()) continue;
  const request = JSON.parse(line);
  const id = request.id ?? sequence++;
  try {
    const value = await handle(request);
    process.stdout.write(`${JSON.stringify({ id, ok: true, value })}\n`);
  } catch (error) {
    process.stdout.write(`${JSON.stringify({ id, ok: false, error: String(error?.message || error) })}\n`);
  }
}
