// Run with Node and Playwright against a disposable DAT. Set DODAT_URL,
// DODAT_DAT_PATH, DODAT_DIAGRAM_ID, DODAT_USERNAME, and DODAT_PASSWORD.
// In Architecture → Schémas, link a diagram containing a wide ZCI zone and
// a separate shape labeled Anchor. Leave room below and to the right of ZCI.
const assert = require("node:assert/strict");
const { join } = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE_PATH || "playwright");

const {
  DODAT_URL, DODAT_DAT_PATH, DODAT_DIAGRAM_ID, DODAT_USERNAME, DODAT_PASSWORD,
  DODAT_SCREENSHOT_DIR, DODAT_SPACE_BLUR, CHROMIUM_EXECUTABLE_PATH,
} = process.env;

async function centerOf(locator) {
  const bounds = await locator.boundingBox();
  assert.ok(bounds, "Expected the shape to be visible");
  return { x: bounds.x + bounds.width / 2, y: bounds.y + bounds.height / 2 };
}

function assertPosition(actual, expected, tolerance, message) {
  assert.ok(
    Math.abs(actual.x - expected.x) <= tolerance &&
    Math.abs(actual.y - expected.y) <= tolerance,
    `${message}: expected (${expected.x}, ${expected.y}), saw (${actual.x}, ${actual.y})`,
  );
}

const relativePosition = (shape, anchor) => ({ x: shape.x - anchor.x, y: shape.y - anchor.y });

async function run() {
  assert.ok(DODAT_URL && DODAT_DAT_PATH && DODAT_DIAGRAM_ID && DODAT_USERNAME && DODAT_PASSWORD,
    "Set the DoDAT URL, DAT path, diagram ID and disposable user credentials");
  const browser = await chromium.launch({ executablePath: CHROMIUM_EXECUTABLE_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1855, height: 934 } });
    page.setDefaultTimeout(20000);
    const capture = async (name) => {
      if (DODAT_SCREENSHOT_DIR) await page.screenshot({ path: join(DODAT_SCREENSHOT_DIR, name) });
    };
    const datUrl = new URL(DODAT_DAT_PATH, DODAT_URL);
    await page.goto(datUrl.href);
    await page.locator('input[name="username"]').fill(DODAT_USERNAME);
    await page.locator('input[name="password"]').fill(DODAT_PASSWORD);
    const login = page.locator("form").filter({ has: page.locator('input[name="password"]') });
    await login.locator('button[type="submit"], input[type="submit"]').first().click();
    await page.waitForURL((url) => url.pathname === datUrl.pathname);
    await page.locator('.dat-section-link[href="?section=architecture"]').click();

    const schemas = page.locator("#sub-section-schemas");
    await schemas.locator(".dat-subsection-edit-btn").click();
    const edit = schemas.locator(".dat-repeater-drawio-button:not(.dat-drawio-import-button)");
    const modal = page.locator("#dat-drawio-modal");
    const frame = modal.frameLocator(".dat-drawio-modal-iframe");
    const canvas = frame.locator(".geDiagramContainer");
    const zone = canvas.getByText("ZCI", { exact: true });
    const anchor = canvas.getByText("Anchor", { exact: true });

    async function openDrawio() {
      await edit.click();
      const drawio = modal.getByRole("button", { name: "Draw.io", exact: true });
      if (await drawio.isVisible() && (await drawio.getAttribute("aria-pressed")) !== "true") {
        await frame.locator("iframe").first().waitFor({ state: "attached" });
        await drawio.click();
      }
      await zone.waitFor();
      await modal.locator(".dat-drawio-modal-loader").waitFor({ state: "hidden" });
      assert.equal(await frame.locator("html").getAttribute("data-studio-locked"), null);
    }

    await openDrawio();
    const before = await centerOf(zone);
    const anchorBefore = await centerOf(anchor);
    await page.mouse.click(before.x, before.y);
    await capture("before.png");
    if (DODAT_SPACE_BLUR === "1") {
      await page.mouse.click(before.x + 185, before.y + 55);
      await page.keyboard.down("Space");
      await modal.locator(".dat-drawio-modal-title").click();
      await page.keyboard.up("Space");
      await page.mouse.click(before.x, before.y);
    }

    // Drag from the zone body like a user. Draw.io may snap to its grid.
    const source = { x: before.x, y: before.y + 60 };
    const delta = { x: 120, y: 80 };
    await page.mouse.move(source.x, source.y);
    await page.mouse.down({ button: "left" });
    await page.mouse.move(source.x + delta.x, source.y + delta.y, { steps: 24 });
    await page.mouse.up({ button: "left" });
    const moved = await centerOf(zone);
    const anchorAfter = await centerOf(anchor);
    assertPosition(relativePosition(moved, before), delta, 6, "ZCI did not follow the drag");
    assertPosition(anchorAfter, anchorBefore, 2, "The canvas panned during the drag");
    await capture("after.png");

    const savePath = `/diagrams/${DODAT_DIAGRAM_ID}/save/`;
    const [saved] = await Promise.all([
      page.waitForResponse((response) =>
        new URL(response.url()).pathname === savePath && response.request().method() === "POST"),
      frame.getByText("Enregistrer", { exact: true }).filter({ visible: true }).first().click(),
    ]);
    assert.ok(saved.ok(), `DoDAT save returned HTTP ${saved.status()}`);
    assert.equal((await saved.json()).ok, true);

    await modal.getByRole("button", { name: "Fermer", exact: true }).click();
    await modal.waitFor({ state: "hidden" });
    await openDrawio();
    assertPosition(
      relativePosition(await centerOf(zone), await centerOf(anchor)),
      relativePosition(moved, anchorAfter),
      2,
      "Reopening the modal did not restore the saved shape position",
    );
    await capture("reopened.png");
    const displacement = relativePosition(moved, before);
    console.log(`ZCI moved by ${displacement.x}px, ${displacement.y}px. Canvas stayed still and saved position reopened.`);
  } finally {
    await browser.close();
  }
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
