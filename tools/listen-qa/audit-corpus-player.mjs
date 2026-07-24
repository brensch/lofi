#!/usr/bin/env node

import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const targetUrl = process.argv[2] ?? "http://127.0.0.1:5173/judge";
const outputRoot = process.argv[3] ?? "target/midi-study";
const port = 9334;
const profile = mkdtempSync(path.join(os.tmpdir(), "lofi-corpus-audit-"));
mkdirSync(outputRoot, { recursive: true });
const chrome = spawn("google-chrome", [
  "--headless=new",
  "--no-sandbox",
  "--disable-gpu",
  "--autoplay-policy=no-user-gesture-required",
  `--remote-debugging-port=${port}`,
  `--user-data-dir=${profile}`,
  "about:blank",
], { stdio: "ignore" });

try {
  const page = await waitForPage(port);
  const client = await connect(page.webSocketDebuggerUrl);
  await client.send("Page.enable");
  await client.send("Runtime.enable");
  await client.send("Page.addScriptToEvaluateOnNewDocument", { source: `(${instrumentAudio.toString()})()` });
  await client.send("Emulation.setDeviceMetricsOverride", { deviceScaleFactor: 1, height: 900, mobile: false, width: 1440 });
  await client.send("Page.navigate", { url: targetUrl });
  await waitFor(client, `document.querySelector(".start-candidate")`);
  await screenshot(client, `${outputRoot}/judge-desktop.png`);
  await evaluate(client, `document.querySelector(".start-candidate").click()`);
  await waitFor(client, `document.querySelector(".transport-status")?.innerText.includes("Candidate playing")`);
  const playing = await audit(client);
  await waitFor(client, `document.querySelector(".transport-status")?.innerText.includes("Ready to judge")`, 35_000);
  const complete = await audit(client);
  await client.send("Page.navigate", { url: new URL("/proof", targetUrl).href });
  await waitFor(client, `document.querySelector(".proof-shell")`);
  const afterNavigation = await audit(client);

  await client.send("Emulation.setDeviceMetricsOverride", { deviceScaleFactor: 2.25, height: 804, mobile: true, screenHeight: 804, screenWidth: 426, width: 426 });
  await client.send("Page.navigate", { url: targetUrl });
  await waitFor(client, `document.querySelector(".start-candidate")`);
  await screenshot(client, `${outputRoot}/judge-mobile.png`);
  const mobileOverflowPixels = await evaluate(client, `document.documentElement.scrollWidth - window.innerWidth`);
  const version = await evaluate(client, `document.querySelector(".brand-name small")?.innerText`);
  client.close();

  const passed = playing.contextsCreated === 1
    && playing.sourcesCreated === 1
    && complete.sourcesDisconnected === 1
    && complete.sourcesStopped === 1
    && complete.contextsSuspended === 1
    && afterNavigation.contextsClosed === 1
    && afterNavigation.gainsDisconnected >= 2
    && mobileOverflowPixels <= 0;
  process.stdout.write(`${JSON.stringify({ afterNavigation, complete, mobileOverflowPixels, passed, playing, version }, null, 2)}\n`);
  if (!passed) process.exitCode = 1;
} finally {
  chrome.kill("SIGTERM");
  await new Promise((resolve) => chrome.once("exit", resolve));
  rmSync(profile, { force: true, recursive: true });
}

function instrumentAudio() {
  const key = "lofi-corpus-audit";
  const empty = {
    contextsClosed: 0, contextsCreated: 0, contextsResumed: 0, contextsSuspended: 0,
    gainsDisconnected: 0, sourcesCreated: 0, sourcesDisconnected: 0, sourcesStopped: 0,
  };
  const load = () => JSON.parse(sessionStorage.getItem(key) ?? JSON.stringify(empty));
  const increment = (name) => {
    const state = load();
    state[name] += 1;
    sessionStorage.setItem(key, JSON.stringify(state));
  };
  const NativeContext = window.AudioContext;
  window.AudioContext = class extends NativeContext {
    constructor(...args) { super(...args); increment("contextsCreated"); }
    close() { increment("contextsClosed"); return super.close(); }
    resume() { increment("contextsResumed"); return super.resume(); }
    suspend() { increment("contextsSuspended"); return super.suspend(); }
  };
  const NativeSource = window.AudioBufferSourceNode;
  window.AudioBufferSourceNode = function (...args) {
    const source = new NativeSource(...args);
    increment("sourcesCreated");
    const disconnect = source.disconnect.bind(source);
    const stop = source.stop.bind(source);
    let disconnected = false;
    let stopped = false;
    source.disconnect = (...callArgs) => {
      if (!disconnected) { disconnected = true; increment("sourcesDisconnected"); }
      return disconnect(...callArgs);
    };
    source.stop = (...callArgs) => {
      if (!stopped) { stopped = true; increment("sourcesStopped"); }
      return stop(...callArgs);
    };
    return source;
  };
  window.AudioBufferSourceNode.prototype = NativeSource.prototype;
  const NativeGain = window.GainNode;
  window.GainNode = function (...args) {
    const gain = new NativeGain(...args);
    const disconnect = gain.disconnect.bind(gain);
    let disconnected = false;
    gain.disconnect = (...callArgs) => {
      if (!disconnected) { disconnected = true; increment("gainsDisconnected"); }
      return disconnect(...callArgs);
    };
    return gain;
  };
  window.GainNode.prototype = NativeGain.prototype;
}

async function audit(client) {
  return evaluate(client, `JSON.parse(sessionStorage.getItem("lofi-corpus-audit") ?? "{}")`);
}

async function screenshot(client, filename) {
  const result = await client.send("Page.captureScreenshot", { captureBeyondViewport: true, format: "png", fromSurface: true });
  writeFileSync(filename, Buffer.from(result.data, "base64"));
}

async function waitForPage(debugPort) {
  const endpoint = `http://127.0.0.1:${debugPort}/json/list`;
  for (let attempt = 0; attempt < 100; attempt += 1) {
    try {
      const pages = await (await fetch(endpoint)).json();
      const page = pages.find((item) => item.type === "page");
      if (page) return page;
    } catch {}
    await delay(50);
  }
  throw new Error("Chrome DevTools endpoint did not start");
}

async function connect(url) {
  const socket = new WebSocket(url);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let requestId = 0;
  const pending = new Map();
  socket.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (!message.id || !pending.has(message.id)) return;
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(new Error(message.error.message));
    else resolve(message.result);
  };
  return {
    close: () => socket.close(),
    send: (method, params = {}) => new Promise((resolve, reject) => {
      const id = ++requestId;
      pending.set(id, { reject, resolve });
      socket.send(JSON.stringify({ id, method, params }));
    }),
  };
}

async function evaluate(client, expression) {
  const response = await client.send("Runtime.evaluate", { awaitPromise: true, expression, returnByValue: true });
  if (response.exceptionDetails) throw new Error(response.exceptionDetails.text);
  return response.result.value;
}

async function waitFor(client, expression, timeoutMs = 10_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await evaluate(client, `Boolean(${expression})`)) return;
    await delay(100);
  }
  throw new Error(`timed out waiting for ${expression}`);
}

function delay(milliseconds) { return new Promise((resolve) => setTimeout(resolve, milliseconds)); }
