import { expect, test, type Page } from "@playwright/test";

// One shared browser page across the serial smoke flow; the backend keeps run
// history in SQLite between tests, so the Inspect step can rely on the run
// saved during the Workbench test.
test.describe.configure({ mode: "serial" });

let page: Page;
const pageErrors: string[] = [];
const consoleErrors: string[] = [];

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  page.on("pageerror", (err) => pageErrors.push(String(err)));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
});

test.afterEach(async () => {
  expect(pageErrors, "no uncaught page errors").toEqual([]);
  expect(consoleErrors, "no console errors").toEqual([]);
  pageErrors.length = 0;
  consoleErrors.length = 0;
});

test.afterAll(async () => {
  await page?.close();
});

test("workbench run renders KPIs, monthly heatmap and chart data table", async () => {
  await page.goto("/");

  for (const tab of ["Workbench", "Compare", "Stress Test", "Library & Data"]) {
    await expect(page.getByRole("button", { name: tab, exact: true })).toBeVisible();
  }

  // Regression guard: the Import JSON button must not overflow past the
  // sidebar's right edge at the 1280px default viewport.
  const aside = page.locator("aside").first();
  const asideBox = await aside.boundingBox();
  const btnBox = await page.getByRole("button", { name: "Import JSON" }).boundingBox();
  expect(asideBox).not.toBeNull();
  expect(btnBox).not.toBeNull();
  expect(btnBox!.x + btnBox!.width).toBeLessThanOrEqual(asideBox!.x + asideBox!.width + 1);

  // Wait for preset hydration so the run uses the seeded cached symbols.
  await expect(page.getByRole("combobox", { name: "Strategy Preset" })).toHaveValue(
    "classic-60-40",
  );

  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(page.locator(".kpi-cell").first()).toBeVisible({ timeout: 45_000 });
  await expect(page.getByText("Monthly Returns Heatmap")).toBeVisible();

  // Regression guard: a 100x formatting bug would push monthly percentage
  // cells into the hundreds; sane values stay well below 500.
  const pctCells = await page.evaluate(() => {
    const out: number[] = [];
    for (const table of Array.from(document.querySelectorAll("table"))) {
      const cap = table.querySelector("caption");
      if (!cap || !cap.textContent?.includes("Monthly Returns")) continue;
      for (const td of Array.from(table.querySelectorAll("tbody td"))) {
        const m = /^([+-]?\d+(?:\.\d+)?)%$/.exec((td.textContent ?? "").trim());
        if (m) out.push(parseFloat(m[1]));
      }
    }
    return out;
  });
  expect(pctCells.length).toBeGreaterThan(0);
  for (const v of pctCells) {
    expect(Math.abs(v), `monthly pct cell ${v}% must be < 500`).toBeLessThan(500);
  }

  await page.getByRole("button", { name: "Data Table" }).click();
  await expect(page.getByText("Chart data")).toBeVisible();
  await expect(page.locator("table").filter({ hasText: "Chart data" }).first()).toBeVisible();
});

test("parameter sweep 3D surface renders cleanly", async () => {
  await page.getByRole("button", { name: "Stress Test", exact: true }).click();
  await page.getByRole("button", { name: "Parameter Sensitivity (2D / 3D)" }).click();
  await page.getByRole("button", { name: "Run Sensitivity Sweep" }).click();

  await expect(page.getByRole("button", { name: "2D Heatmap" })).toBeVisible({
    timeout: 50_000,
  });
  await page.getByRole("button", { name: "3D Surface" }).click();

  // GL recovery banner text must never surface on a healthy render.
  await expect(page.getByText("VIEW RENDER ERROR RECOVERED")).toHaveCount(0);
  // echarts-gl is lazy-loaded; give the canvas time to initialize.
  await expect(page.locator("canvas").first()).toBeVisible({ timeout: 30_000 });
});

test("run history inspect reloads non-empty workbench results", async () => {
  await page.getByRole("button", { name: "Library & Data" }).click();
  await expect(page.getByText(/Run History Snapshots \([1-9]/)).toBeVisible({
    timeout: 15_000,
  });

  await page.getByRole("button", { name: "Inspect" }).first().click();

  // onLoadRun switches back to the Workbench with the restored snapshot.
  await expect(page.locator(".kpi-cell").first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Monthly Returns Heatmap")).toBeVisible();
});
