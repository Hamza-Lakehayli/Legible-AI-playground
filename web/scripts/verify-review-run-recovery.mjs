/** Run in isolated desktop and mobile Playwright contexts. */
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- Playwright MCP entry function.
async function verifyReviewRunRecovery(current) {
  const browser = current.context().browser();
  for (const width of [1440, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 900 } });
    try {
      await verify(await context.newPage());
    } finally {
      await context.close();
    }
  }
  return "Desktop and mobile: token retry, active reload, terminal fallback, dismissal, separate source pointer, and single POST passed.";

  async function verify(page) {
  const baseUrl = "http://127.0.0.1:3001";
  const active = "legible.activeRun";
  const source = "legible.lastWorkflowSourceRun";
  const pending = "legible.pendingRunCreation";
  let tokenRequests = 0;
  let starts = 0;
  let finishSavedRun = false;
  let releaseHealth;
  const healthGate = new Promise((resolve) => { releaseHealth = resolve; });
  await page.route(`${baseUrl}/healthz`, async (route) => {
    await healthGate;
    return route.fulfill({ json: { ok: true } });
  });
  let submitted;
  let holdPost = false;
  let rejectPost = false;
  let releasePost;
  let lookupStatus = 200;
  await page.route(`${baseUrl}/run-requests/*`, (route) => {
    if (lookupStatus !== 200) return route.fulfill({ status: lookupStatus, json: { detail: "fixture unavailable" } });
    if (route.request().method() !== "GET" || !route.request().url().endsWith(`/${submitted?.request_id}`)) {
      throw new Error("Incorrect recovery lookup");
    }
    return route.fulfill({ json: { run_id: "new-run", status: "completed" } });
  });
  await page.route(`${baseUrl}/api/playground/token`, (route) => {
    tokenRequests++;
    return tokenRequests === 1
      ? route.fulfill({ status: 503, json: { error: "Fixture token service unavailable" } })
      : route.fulfill({ json: { token: "fixture", expiresAt: Date.now() / 1000 + 600, runtimeUrl: baseUrl } });
  });
  await page.route(`${baseUrl}/runs`, async (route) => {
    if (route.request().method() !== "POST") throw new Error("Unexpected run creation method");
    starts++;
    submitted = route.request().postDataJSON();
    if (holdPost) await new Promise((resolve) => { releasePost = resolve; });
    if (rejectPost) return route.fulfill({ status: 422, json: { detail: "Fixture rejection" } });
    return route.fulfill({ status: 201, json: { run_id: "new-run" } });
  });
  await page.route(/\/runs\/[^/]+\/events$/, (route) => {
    const id = route.request().url().split("/").at(-2);
    if (id === "inaccessible") return route.fulfill({ status: 404, json: { detail: "run not found" } });
    const terminal = finishSavedRun || id === "new-run";
    const started = `event: run.started\ndata: ${JSON.stringify({
      run_id: id, seq: 1, type: "run.started", payload: {}, ts: 1,
    })}\n\n`;
    return route.fulfill({
      contentType: "text/event-stream",
      body: terminal ? 'event: stream.end\ndata: {"status":"completed"}\n\n' : started,
    });
  });

  const canvas = page.locator('.react-flow__node[data-id="node_agent"]');
  const readyToRun = page.getByRole("button", { name: "Run workflow", exact: true });
  await page.goto(`${baseUrl}/playground`);
  await canvas.waitFor();
  await page.evaluate(([active, source]) => {
    sessionStorage.setItem(active, JSON.stringify({ runId: "saved-run" }));
    sessionStorage.setItem(source, "previous-source");
  }, [active, source]);
  const reconnect = page.waitForResponse(`${baseUrl}/runs/saved-run/events`);
  await page.reload();
  await reconnect;
  if (tokenRequests !== 2 || starts !== 0) throw new Error("Saved run did not retry token retrieval without creating a run");
  finishSavedRun = true;
  await page.reload();
  await readyToRun.waitFor();
  await page.waitForFunction((key) => sessionStorage.getItem(key) === null, active);
  if (starts !== 0) throw new Error("A reload created a run");

  await page.evaluate((key) => sessionStorage.setItem(key, JSON.stringify({ runId: "inaccessible" })), active);
  await page.reload();
  const dismiss = page.getByRole("button", { name: "Dismiss saved run" });
  await dismiss.waitFor();
  await page.getByText(/Could not reopen the saved run: run not found/).waitFor();
  await dismiss.click();
  await page.waitForFunction(([active, source]) => (
    sessionStorage.getItem(active) === null && sessionStorage.getItem(source) === "previous-source"
  ), [active, source]);

  await page.evaluate((key) => sessionStorage.setItem(key, "{broken"), active);
  await page.reload();
  await page.getByText(/An invalid saved run was removed/).waitFor();
  await page.waitForFunction((key) => sessionStorage.getItem(key) === null, active);
  const originalName = await page.getByRole("button", { name: /^Current workflow:/ }).getAttribute("aria-label");
  await page.getByLabel("Run input", { exact: true }).fill("Original request");
  await readyToRun.click();
  await page.getByText("Checking connection…").waitFor();
  if (await page.getByRole("button", { name: "New workflow", exact: true }).isEnabled() ||
      await page.getByRole("button", { name: /^Current workflow:/ }).isEnabled()) {
    throw new Error("Workflow switching was available during creation");
  }
  releaseHealth();
  await page.getByText("Completed", { exact: true }).waitFor();
  if (starts !== 1) throw new Error(`Expected one creation POST; got ${starts}`);
  if (submitted?.input !== "Original request" || `Current workflow: ${submitted.graph.name}` !== originalName ||
      !submitted.graph.nodes.some((node) => node.id === "node_agent")) {
    throw new Error("The submitted workflow or input changed during creation");
  }
  holdPost = true;
  const posted = page.waitForRequest((request) => request.url() === `${baseUrl}/runs`);
  await readyToRun.click();
  await posted;
  await page.waitForFunction((key) => sessionStorage.getItem(key) !== null, pending);
  const lookup = page.waitForResponse(/\/run-requests\//);
  await page.reload();
  await lookup;
  await page.getByText("Completed", { exact: true }).waitFor();
  if (starts !== 2) throw new Error("Reload repeated the creation POST");
  holdPost = false;
  releasePost?.();
  await page.waitForFunction((key) => sessionStorage.getItem(key) === null, pending);

  rejectPost = true;
  await readyToRun.click();
  await page.getByText("Fixture rejection", { exact: true }).waitFor();
  await page.waitForFunction((key) => sessionStorage.getItem(key) === null, pending);
  rejectPost = false;
  await page.evaluate((key) => {
    const setItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (name, value) {
      if (name === key) throw new DOMException("Fixture storage failure", "QuotaExceededError");
      setItem.call(this, name, value);
    };
  }, pending);
  await readyToRun.click();
  await page.getByText(/workflow was not sent/).waitFor();
  if (starts !== 3) throw new Error("Storage failure sent a creation request");

  await page.reload();
  await page.clock.install();
  for (const status of [404, 503]) {
    lookupStatus = status;
    await page.evaluate((key) => sessionStorage.setItem(key, JSON.stringify({
      requestId: crypto.randomUUID(), startedAt: Date.now(),
    })), pending);
    let attempts = 0;
    const retried = page.waitForResponse((response) => /\/run-requests\//.test(response.url()) && ++attempts === 2);
    await page.reload();
    await retried;
    await page.clock.fastForward(31_000);
    await dismiss.click();
    await page.waitForFunction((key) => sessionStorage.getItem(key) === null, pending);
  }
  if (starts !== 3) throw new Error("Unresolved lookups retried POST");
  }
}
