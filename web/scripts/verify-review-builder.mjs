/** Verify in isolated desktop and mobile Playwright contexts. */
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- Playwright MCP entry function.
async function verifyReviewBuilder(current) {
  const base = "http://127.0.0.1:3001";
  const browser = current.context().browser();
  for (const width of [1440, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 900 } });
    try {
      const page = await context.newPage();
      await page.goto(`${base}/playground`);
      const active = page.getByRole("button", { name: /^Current workflow:/ });
      const save = page.getByRole("button", { name: "Save workflow in this browser" });
      const savedBadge = page.locator("header").getByText("Saved", { exact: true }).filter({ visible: true });
      const expectName = (name) => page.getByRole("button", { name: `Current workflow: ${name}`, exact: true }).waitFor({ timeout: 5000 });
      const rename = async (name) => {
        await active.click();
        await page.getByRole("button", { name: "Rename workflow" }).click();
        const field = page.getByLabel("Rename workflow", { exact: true });
        await field.fill(name);
        await field.press("Enter");
      };

      await rename("Immediate reload");
      await page.reload();
      await expectName("Immediate reload");

      await rename("Before leaving");
      await page.getByRole("link", { name: "Back to site" }).click();
      await page.waitForURL(`${base}/`);
      await page.goto(`${base}/playground`);
      await expectName("Before leaving");

      await active.click();
      await page.getByRole("button", { name: "Create from refund approval template" }).click();
      await rename("Second draft");
      await active.click();
      await page.getByRole("button", { name: "Before leaving", exact: true }).click();
      await page.reload();
      await expectName("Before leaving");
      await active.click();
      await page.getByRole("button", { name: "Second draft", exact: true }).click();
      await expectName("Second draft");

      await rename("Explicit save");
      await save.click();
      await savedBadge.waitFor();
      await page.reload();
      await expectName("Explicit save");
      if (!await page.evaluate(() => JSON.parse(localStorage.getItem("legible.builder.graphs.v2") || "[]")
        .some((workflow) => workflow.name === "Explicit save"))) throw new Error("Explicit Save did not update saved entries");

      await page.evaluate(() => {
        const write = Storage.prototype.setItem;
        Storage.prototype.setItem = function (key, value) {
          if (key === "legible.builder.graphs.v2") throw new DOMException("Fixture blocks saved entries", "QuotaExceededError");
          return write.call(this, key, value);
        };
      });
      await rename("Only the draft survived");
      await save.click();
      await page.getByRole("alert").filter({ hasText: /could not be saved in this browser/ }).waitFor();
      if (await savedBadge.isVisible()) throw new Error("Failed save showed a Saved badge");
      await page.reload();
      await expectName("Only the draft survived");
    } finally {
      await context.close();
    }
  }
  return "Desktop and mobile: immediate reload, Back to site, switching, Save, and failed saved-entry write passed.";
}
