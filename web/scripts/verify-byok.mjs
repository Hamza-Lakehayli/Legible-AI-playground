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
      const picker = page.locator("details").filter({ has: page.getByText(/Model and funding ·/) });
      const run = page.getByRole("button", { name: "Run workflow", exact: true });
      const consent = page.getByRole("checkbox", { name: new RegExp(`Use my ${name} account`) });
      const starts = [];
      page.on("request", (request) => {
        if (request.method() === "POST" && request.url() === "http://127.0.0.1:8019/runs") {
          starts.push(request.postDataJSON());
        }
      });
      async function openPicker() {
        if (await picker.getAttribute("open") === null) await picker.locator("summary").click();
      }
      async function verifyNeedsConsent() {
        await openPicker();
        await consent.waitFor();
        if (await consent.isChecked() || await run.isEnabled() || starts.length) {
          throw new Error("This workflow inherited authorization from a different workflow or key");
        }
      }
      async function exportGraph(id) {
        const downloaded = page.waitForEvent("download");
        await page.getByRole("button", { name: "Export a JSON bundle" }).click();
        const stream = await (await downloaded).createReadStream();
        let json = "";
        for await (const chunk of stream) json += chunk.toString();
        return JSON.parse(json).graphs.find((graph) => id ? graph.id === id : graph.inferencePreference?.funding_mode === "byok");
      }
      async function importGraph(graph) {
        const chooser = page.waitForEvent("filechooser");
        await page.getByRole("button", { name: "Import a JSON bundle" }).click();
        await (await chooser).setFiles({
          name: "synthetic-workflow.json", mimeType: "application/json",
          buffer: Buffer.from(JSON.stringify({ version: 1, graphs: [graph] })),
        });
        await page.getByRole("button", { name: `Current workflow: ${graph.name}` }).waitFor();
      }
      await openPicker();
      const funding = page.getByRole("combobox", { name: /^Run with/ });
      if (await funding.inputValue() !== "hosted_free") throw new Error("Legacy draft did not start in hosted mode");
      await funding.selectOption("byok");
      await page.getByRole("combobox", { name: /^Workflow model/ }).selectOption(`${provider}:fixture-${provider}`);
      await consent.check();
      const catalogue = "**/api/providers/catalog";
      const newDisclosure = "New synthetic recipient disclosure.";
      const changeRecipient = async (route) => {
        const response = await route.fetch();
        const json = await response.json();
        const selected = json.routes.find((entry) => entry.provider_id === provider && entry.funding_mode === "byok");
        Object.assign(selected, { disclosure: newDisclosure, upstream: "Alternate synthetic upstream",
          consent_revision: `v1:${"b".repeat(64)}` });
        await route.fulfill({ response, json });
      };
      async function refreshCatalogue() {
        const fetched = page.waitForResponse(catalogue);
        await picker.locator("summary").click();
        await openPicker();
        await fetched;
      }
      await page.route(catalogue, changeRecipient);
      await refreshCatalogue();
      await picker.getByText(new RegExp(newDisclosure.replace(".", "\\."))).first().waitFor();
      await verifyNeedsConsent();
      await page.unroute(catalogue, changeRecipient);
      await refreshCatalogue();
      await picker.getByText(new RegExp(newDisclosure.replace(".", "\\."))).first().waitFor({ state: "hidden" });
      await consent.check();
      const a = await exportGraph();
      if (!a || Object.keys(a.inferencePreference).sort().join(",") !== "funding_mode,model_id,provider_id") {
        throw new Error("Workflow export did not contain only portable funding intent");
      }
      await page.getByRole("button", { name: "Save workflow in this browser" }).click();
      const legacy = { ...a, id: `legacy-model-${width}`, name: "Legacy model",
        nodes: a.nodes.map((node) => node.type === "agent"
          ? { ...node, config: { ...node.config, agent: { ...node.config.agent, model: "legacy-unmapped-fixture" } } }
          : node),
      };
      await importGraph(legacy);
      const agent = page.locator(".react-flow__node").filter({ hasText: a.nodes.find((node) => node.type === "agent").label });
      await agent.click();
      await page.getByRole("option", { name: "Unresolved: legacy-unmapped-fixture", exact: true })
        .waitFor({ state: "attached" });
      await verifyNeedsConsent();
      await importGraph({ ...a, id: `synthetic-import-${width}`, name: "Imported refund" });
      await verifyNeedsConsent();
      await consent.check();
      await page.getByRole("button", { name: "Current workflow: Imported refund" }).click();
      await page.getByRole("button", { name: a.name, exact: true }).click();
      await page.getByRole("button", { name: `Current workflow: ${a.name}` }).waitFor();
      await verifyNeedsConsent();
      await consent.check();
      await page.reload();
      await verifyNeedsConsent();
      await consent.check();

      const draft = { ...a, id: `unfinished-tool-${width}`, name: "Unfinished tool draft",
        nodes: [...a.nodes, { id: "disconnected-tool", label: "Draft tool", type: "tool",
          config: { tool: "orders.lookup" }, position: { x: 390, y: 180 } }] };
      await importGraph(draft);
      const openDraftTool = async () => {
        if (await picker.getAttribute("open") !== null) await picker.locator("summary").click();
        const toggle = page.getByRole("button", { name: "Outline", exact: true });
        await toggle.press("Enter");
        await page.getByRole("complementary", { name: "Workflow outline" })
          .getByRole("button", { name: /Draft tool/ }).press("Enter");
        await toggle.press("Enter");
      };
      const toolSelect = page.getByRole("combobox", { name: /^Tool/ });
      await openDraftTool();
      await toolSelect.selectOption("");
      await page.getByRole("button", { name: "Save workflow in this browser" }).click();
      await page.reload();
      await page.getByRole("button", { name: "Current workflow: Unfinished tool draft" }).waitFor();
      await openDraftTool();
      if (await toolSelect.inputValue() !== "" || await run.isEnabled()) {
        throw new Error("Cleared tool did not persist, or the unfinished workflow became runnable");
      }
      // Fail only the download anchor and verify the user can recover.
      await page.evaluate(() => {
        const original = HTMLAnchorElement.prototype.click;
        HTMLAnchorElement.prototype.click = function () {
          if (this.download === "legible-builders.json") {
            HTMLAnchorElement.prototype.click = original;
            throw new Error("fixture download failure");
          }
          return original.call(this);
        };
      });
      await page.getByRole("button", { name: "Export a JSON bundle" }).click();
      const failedExport = page.getByRole("alert").filter({ hasText: "Could not export the bundle" });
      await failedExport.waitFor();
      const exportedDraft = await exportGraph(draft.id);
      await failedExport.waitFor({ state: "hidden" });
      if (Object.hasOwn(exportedDraft.nodes.find((node) => node.id === "disconnected-tool").config, "tool")) {
        throw new Error("The exported draft retained a cleared tool");
      }
      await importGraph({ ...exportedDraft, id: `round-trip-${width}`, name: "Round-trip tool draft" });
      await openDraftTool();
      if (await toolSelect.inputValue() !== "") throw new Error("The imported draft did not retain its cleared tool");
      await page.getByRole("button", { name: "Current workflow: Round-trip tool draft" }).click();
      await page.getByRole("button", { name: a.name, exact: true }).click();
      await verifyNeedsConsent();
      await consent.check();

      const settingsPage = await context.newPage();
      try {
        await settingsPage.goto(`${base}/dashboard/providers`);
        await settingsPage.getByLabel(`${name} API key`, { exact: true }).fill("synthetic-connection-fixture");
        await settingsPage.getByRole("article").filter({
          has: settingsPage.getByRole("heading", { name: new RegExp(`^${name}( gateway)?$`) }),
        }).getByRole("checkbox").check();
        await settingsPage.getByRole("button", { name: `Replace ${name} key` }).click();
        await settingsPage.getByRole("status").filter({ hasText: "Connection saved." }).waitFor();
      } finally {
        await settingsPage.close();
      }
      const refreshed = page.waitForResponse(`${base}/api/providers/connections`);
      await picker.locator("summary").click();
      await openPicker();
      await refreshed;
      await picker.locator("input[type=checkbox]:not(:checked)").waitFor();
      await verifyNeedsConsent();
      await consent.check();
      const snapshot = await (await page.request.get(`${base}/api/playground/allowances`)).json();
      await run.click();
      await page.getByRole("button", { name: "Approve as proposed" }).click();
      await page.getByRole("tab", { name: "Output", exact: true }).click();
      await page.getByRole("tabpanel", { name: "Output" }).getByText("Fixture refund reviewed.", { exact: true }).waitFor();
      await page.getByText(new RegExp(`Funding: Your provider account · Served by ${provider}`)).waitFor();
      await page.getByRole("tab", { name: "Usage", exact: true }).click();
      const usageLabel = provider === "openai" ? /^Partially reported: \d+ known$/ : "Unknown";
      await page.getByRole("tabpanel", { name: "Usage" }).getByText(usageLabel, { exact: true }).waitFor();
      const after = await (await page.request.get(`${base}/api/playground/allowances`)).json();
      if (after.byok.remaining !== snapshot.byok.remaining - 1 ||
          after.hosted_free.remaining !== snapshot.hosted_free.remaining) {
        throw new Error("The run changed the wrong allowance");
      }
      if (starts.length !== 1 || starts[0].funding_mode !== "byok" ||
          starts[0].model_selection?.provider_id !== provider || starts[0].model_selection?.connection_generation !== 2) {
        throw new Error("The confirmed workflow did not send exactly one current-generation BYOK request");
      }
      const expectedKey = `${provider}:fixture-${provider}`;
      const { routes } = await (await page.request.get(`${base}/api/providers/catalog`)).json();
      const confirmedRoute = routes.find((entry) => entry.funding_mode === "byok"
        && `${entry.provider_id}:${entry.model_id}` === expectedKey);
      const receipts = starts[0].model_selection.consent_revisions;
      if (Object.keys(receipts ?? {}).length !== 1 || receipts[expectedKey] !== confirmedRoute?.consent_revision) {
        throw new Error("The outbound BYOK start did not carry the confirmed catalogue revision");
      }
      await page.goto(`${base}/dashboard/runs`);
      await page.getByRole("row").filter({ hasText: "completed" }).first()
        .getByText(provider === "openai" ? /Input: Partially reported: \d+ known/ : "Output: Unknown").waitFor();
      await page.goto(`${base}/dashboard/providers`);
      await main.getByRole("button", { name: `Disconnect ${name}` }).click();
      await main.getByRole("status").filter({ hasText: "Disconnected. Revoke the key at your provider if needed." }).waitFor();
    } finally {
      await context.close();
    }
  }
  return "OpenAI (1440 px) and OpenRouter (390 px): consent refresh, switch, import, reload, replacement, draft export/recovery, approval, quota and disconnect passed.";
}
