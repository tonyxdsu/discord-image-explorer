// A minimal Chrome DevTools Protocol client on Node's built-in WebSocket and fetch.
import { writeFileSync } from "node:fs";

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function targets(port) {
  return (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
}

export async function waitForBrowser(port, tries = 100) {
  for (let i = 0; i < tries; i++) {
    try { return await (await fetch(`http://127.0.0.1:${port}/json/version`)).json(); } catch { await sleep(100); }
  }
  throw new Error(`no browser on port ${port}`);
}

export async function attach(wsUrl) {
  const ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = () => reject(new Error("websocket failed")); });
  let next = 1;
  const pending = new Map();
  const listeners = [];
  ws.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) {
      const { resolve, reject } = pending.get(message.id);
      pending.delete(message.id);
      message.error ? reject(new Error(`${message.error.message}`)) : resolve(message.result);
    } else if (message.method) {
      for (const listener of listeners) listener(message);
    }
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = next++;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
  const page = {
    send,
    on: (listener) => listeners.push(listener),
    close: () => ws.close(),
    // Evaluate an expression in the page and return its value.
    async eval(expression) {
      const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (r.exceptionDetails) throw new Error(`page threw: ${r.exceptionDetails.exception?.description || r.exceptionDetails.text}`);
      return r.result.value;
    },
    async waitFor(expression, timeout = 15000, label = expression) {
      const start = Date.now();
      for (;;) {
        if (await page.eval(expression)) return Date.now() - start;
        if (Date.now() - start > timeout) throw new Error(`timed out waiting for: ${label}`);
        await sleep(25);
      }
    },
    async screenshot(file) {
      const r = await send("Page.captureScreenshot", { format: "png" });
      writeFileSync(file, Buffer.from(r.data, "base64"));
      return file;
    },
    async key(key, code = key, keyCode = 0) {
      await send("Input.dispatchKeyEvent", { type: "keyDown", key, code, windowsVirtualKeyCode: keyCode });
      await send("Input.dispatchKeyEvent", { type: "keyUp", key, code, windowsVirtualKeyCode: keyCode });
    },
    // Type text one character at a time, like a person, `gap` ms apart.
    async type(text, gap = 70) {
      for (const ch of text) {
        await send("Input.dispatchKeyEvent", { type: "char", text: ch });
        await sleep(gap);
      }
    },
    async click(x, y) {
      await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
      await send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
      await send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
    },
    async clickSelector(selector) {
      const box = await page.eval(`(() => { const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`);
      await page.click(box[0], box[1]);
    },
  };
  await send("Page.enable");
  await send("Runtime.enable");
  return page;
}

// Open a new tab in the browser on `port` and attach to it.
export async function newPage(port, url = "about:blank") {
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, { method: "PUT" })).json();
  return attach(target.webSocketDebuggerUrl);
}
