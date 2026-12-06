/** Run against the isolated serve_provider_fixture.py runtime only. */
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- Playwright MCP entry function.
async function verifyBYOK(current) {
  const base = "http://127.0.0.1:3001";
  for (const width of [1440, 390]) {
    const provider = width === 1440 ? "openai" : "openrouter";
    const name = provider === "openai" ? "OpenAI" : "OpenRouter";
    const context = await current.context().browser().newContext({
      viewport: { width, height: 900 }, reducedMotion: "reduce",
    });
    try {
      const page = await context.newPage();
      page.setDefaultTimeout(10000);
      await page.goto(`${base}/register`);
      const main = page.getByRole("main");
      await main.getByRole("textbox", { name: "Email", exact: true }).fill(`byok-${width}-${Date.now()}@example.test`);
      await main.locator('input[name="password"]:visible').fill("Disposable BYOK fixture only");
      await main.getByRole("button", { name: "Create account" }).click();
      await page.waitForURL(`${base}/dashboard`);
      await page.goto(`${base}/dashboard/providers`);
      const field = main.getByLabel(`${name} API key`, { exact: true });
      await field.fill("synthetic-connection-fixture");
      await main.getByRole("article").filter({ has: page.getByRole("heading", { name: new RegExp(`^${name}( gateway)?$`) }) })
        .getByRole("checkbox").check();
      await main.getByRole("button", { name: `Connect ${name}` }).click();
      await main.getByText("Saved, untested", { exact: true }).waitFor();
      if (await field.inputValue()) throw new Error("Key stayed in the form");
      await main.getByRole("button", { name: `Test ${name}` }).click();
      await main.getByRole("status").filter({ hasText: /^Verified$/ }).waitFor();

      await page.goto(`${base}/playground`);
      await page.getByText(/Model and funding ·/).click();
      await page.getByRole("combobox", { name: /^Run with/ }).selectOption("byok");
      await page.getByRole("combobox", { name: /^Workflow model/ }).selectOption(`${provider}:fixture-${provider}`);
      await page.getByRole("checkbox", { name: new RegExp(`Use my ${name} account`) }).check();
      const snapshot = await (await page.request.get(`${base}/api/playground/allowances`)).json();
      await page.getByRole("button", { name: "Run workflow", exact: true }).click();
      await page.getByRole("button", { name: "Approve as proposed" }).click();
      await page.getByRole("tab", { name: "Output", exact: true }).click();
      await page.getByRole("tabpanel", { name: "Output" }).getByText("Fixture refund reviewed.", { exact: true }).waitFor();
      await page.getByText(new RegExp(`Funding: Your provider account · Served by ${provider}`)).waitFor();
      const after = await (await page.request.get(`${base}/api/playground/allowances`)).json();
      if (after.byok.remaining !== snapshot.byok.remaining - 1 ||
          after.hosted_free.remaining !== snapshot.hosted_free.remaining) {
        throw new Error("The run changed the wrong allowance");
      }
      await page.goto(`${base}/dashboard/providers`);
      await main.getByRole("button", { name: `Disconnect ${name}` }).click();
      await main.getByRole("status").filter({ hasText: "Disconnected. Revoke the key at your provider if needed." }).waitFor();
    } finally {
      await context.close();
    }
  }
  return "OpenAI (1440 px) and OpenRouter (390 px): BYOK connect, test, select, approve, quota separation and disconnect passed.";
}
