const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const loader = readFileSync(join(__dirname, "../cintafactory/static/js/drawio_viewer_loader.js"), "utf8");
const diagramId = "11111111-2222-4333-8444-555555555555";

function previewLoader(fetch, schedule = () => {}) {
  const window = {
    setTimeout(callback, delay) {
      schedule(callback, delay);
      if (delay < 8000) {
        queueMicrotask(callback);
      }
    },
    clearTimeout() {},
  };
  runInNewContext(loader, {
    window,
    document: {
      readyState: "loading",
      addEventListener() {},
      getElementById: () => null,
    },
    fetch,
    AbortController,
    TypeError,
  });
  return window.CintaDatViewer.loadDrawioPreview;
}

function previewResponse(path = "/diagrams/preview.png") {
  return Response.json({ diagram: { title: "Schema", image_urls: [path] } });
}

test("retries a transport failure and a temporary server error", async () => {
  let requests = 0;
  const load = previewLoader(async (url, options) => {
    assert.equal(url, `/diagrams/${diagramId}/viewer-context/`);
    assert.equal(options.credentials, "same-origin");
    requests += 1;
    if (requests === 1) {
      throw new TypeError("Failed to fetch");
    }
    return requests === 2 ? new Response(null, { status: 503 }) : previewResponse();
  });

  const preview = await load(diagramId);
  assert.equal(preview.images[0], "/diagrams/preview.png");
  assert.equal(requests, 3);
});

test("shares the active request and recovers after all retries fail", async () => {
  let requests = 0;
  const load = previewLoader(async () => {
    requests += 1;
    if (requests <= 3) {
      throw new TypeError("Failed to fetch");
    }
    return previewResponse(`/diagrams/preview-${requests}.png`);
  });

  const first = load(diagramId);
  assert.equal(load(diagramId), first);
  await assert.rejects(first, /Failed to fetch/);
  assert.equal(requests, 3);
  assert.equal((await load(diagramId)).images[0], "/diagrams/preview-4.png");
  assert.equal((await load(diagramId)).images[0], "/diagrams/preview-5.png");
});

test("times out a stalled request and retries", async () => {
  let requests = 0;
  const load = previewLoader(
    async (url, { signal }) => {
      requests += 1;
      if (requests > 1) {
        return previewResponse();
      }
      return new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason), { once: true });
      });
    },
    (callback, delay) => {
      if (delay === 8000 && requests === 0) {
        queueMicrotask(callback);
      }
    },
  );

  assert.equal((await load(diagramId)).images[0], "/diagrams/preview.png");
  assert.equal(requests, 2);
});

test("reports a permanent HTTP error once, with its request ID", async () => {
  let requests = 0;
  const load = previewLoader(async () => {
    requests += 1;
    return new Response(null, { status: 403, headers: { "X-Request-ID": "test-request" } });
  });

  await assert.rejects(load(diagramId), /HTTP 403 .*test-request/);
  assert.equal(requests, 1);
});

test("binds the thumbnail toggle once and keeps it off after a quick toggle", async () => {
  const changeHandlers = [];
  runInNewContext(`${loader}\n${loader}`, {
    window: {},
    document: {
      readyState: "loading",
      addEventListener(event, handler) {
        if (event === "change") {
          changeHandlers.push(handler);
        }
      },
      getElementById: (id) => id === "dat-drawio-preview-style" ? {} : null,
    },
  });
  assert.equal(changeHandlers.length, 1);

  const target = { dataset: {}, querySelectorAll: () => [] };
  const section = {
    dataset: {},
    classList: { contains: (name) => name === "dat-sub-section" },
    querySelector: () => target,
  };
  const toggle = { dataset: {}, closest: () => section, setAttribute() {} };
  const event = { target: { closest: () => toggle } };
  toggle.checked = true;
  changeHandlers[0](event);
  toggle.checked = false;
  changeHandlers[0](event);
  await Promise.resolve();

  assert.equal(toggle.checked, false);
  assert.equal(target.dataset.drawioPreviewVisible, "0");
});
