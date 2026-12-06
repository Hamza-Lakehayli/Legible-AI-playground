/** Run through Playwright against local Next production mode and a loopback fixture provider. */
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- Playwright MCP entry function.
async function verifyProductionJourney(current) {
  const base = "http://127.0.0.1:3001";
  const browser = current.context().browser();

  function check(condition, message) {
    if (!condition) throw new Error(message);
  }

  for (const width of [1440, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: "reduce" });
    try {
      await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
      await verify(await context.newPage(), width);
    } finally {
      await context.close();
    }
  }
  return "1440px and 390px: public pages, returning signup, pending approval, result/usage/evaluation, and exact read-only Code/clipboard passed.";

  async function verify(page, width) {
    page.setDefaultTimeout(12000);
    const issues = [];
    let starts = 0;
    let decisions = 0;
    page.on("pageerror", (error) => issues.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error" && !/the server responded with a status of (401|404)/i.test(message.text())) {
        issues.push(message.text());
      }
    });
    page.on("response", (response) => {
      if (response.status() >= 500) issues.push(`HTTP ${response.status()} at ${new URL(response.url()).pathname}`);
    });
    page.on("request", (request) => {
      const { pathname } = new URL(request.url());
      if (request.method() === "POST" && pathname === "/runs") starts++;
      if (request.method() === "POST" && pathname.startsWith("/approvals/")) decisions++;
    });

    const main = page.getByRole("main");
    async function screen(title) {
      await main.getByRole("heading", { level: 1, name: title }).waitFor();
      check(await main.getByRole("heading", { level: 1 }).count() === 1, `${title}: expected one accessible H1`);
      check(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1),
        `${title} overflows the ${width}px viewport`);
    }

    async function go(path, heading) {
      await page.goto(`${base}${path}`);
      await screen(heading);
    }

    await go("/", "Build AI agents visually. Stay in control.");
    if (width === 390) {
      await page.keyboard.press("Tab");
      check(await page.getByRole("link", { name: "Skip to content" }).evaluate((link) => link === document.activeElement),
        "Skip link is not the first keyboard stop");
      const menu = page.getByRole("button", { name: "Open menu" });
      await menu.press("Enter");
      await page.getByRole("dialog").waitFor();
      await page.keyboard.press("Escape");
      await page.getByRole("dialog").waitFor({ state: "hidden" });
      check(await menu.evaluate((button) => button === document.activeElement), "Closing mobile navigation lost focus");
      await menu.press("Enter");
      await page.getByRole("dialog").locator("a[href='/#product']").click();
    } else {
      await page.getByRole("navigation", { name: "Main", exact: true }).getByRole("link", { name: "Product", exact: true }).click();
    }
    await main.getByRole("link", { name: "Explore examples" }).click();
    await screen("Start with a governed refund.");
    await main.getByRole("link", { name: /Governed agents/ }).click();
    await screen("Risky actions wait for a human.");
    check(await main.getByRole("link", { name: "Open refund workflow" }).getAttribute("href") === "/playground",
      "Refund CTA has an unexpected destination");

    for (const slug of ["agents", "mcp-servers", "multi-agent-systems", "skills", "automations"]) {
      const response = await page.goto(`${base}/offerings/${slug}`);
      check(response?.ok(), `Example ${slug} failed`);
      await main.getByText("Illustrated pattern · not a separate runnable workflow", { exact: true }).waitFor();
      check(await main.getByRole("link", { name: "Explore the refund example" }).getAttribute("href") === "/playground",
        `${slug} did not link to the actual runnable example`);
    }
    await go("/offerings/consulting", "Audit, architecture, or a build sprint.");
    await main.getByRole("heading", { name: "Not accepting bookings" }).waitFor();
    check(await main.locator('a[href="/pricing"]').count() === 0, "Consulting leads back to pricing");
    check(await main.getByText("Two weeks · findings report + prioritized risks").evaluate((detail) => detail.scrollWidth <= detail.clientWidth),
      "Consulting deliverable is clipped");
    await page.goto(`${base}/offerings/this-example-does-not-exist`);
    await page.getByRole("heading", { name: /404|not found/i }).first().waitFor();
    await go("/about", "Understand what your agents do.");
    await go("/pricing", "Build and run workflows for free.");
    await main.getByRole("link", { name: "Create a free account" }).waitFor();
    check(!/upgrade to pro|run history|priority queue|polar/i.test(await main.innerText()), "Pricing promises unreleased benefits");
    await page.goto(`${base}/dashboard/runs`);
    await page.waitForURL(`${base}/login`);
    await screen("Log in");

    await go("/playground", "Workflow Playground");
    const run = page.getByRole("button", { name: "Run workflow", exact: true });
    const input = page.getByRole("textbox", { name: "Run input" });
    // Edit the graph draft (run input itself is deliberately not persisted).
    const agent = page.locator('.react-flow__node[data-id="node_agent"]');
    await agent.click({ position: { x: 40, y: 25 } });
    const label = page.getByRole("textbox", { name: "Label", exact: true });
    await label.fill("Refund fixture review");
    await page.getByRole("button", { name: "Close details" }).click();
    await agent.getByText("Refund fixture review", { exact: true }).waitFor();
    await run.click();
    await page.getByRole("link", { name: "Sign in to run your workflow" }).click();
    await page.waitForURL(`${base}/login?intent=playground`);
    await main.getByRole("link", { name: "Create one" }).click();
    await page.waitForURL(`${base}/register?intent=playground`);
    await screen("Create your workspace");
    const email = `release-${width}-${Date.now()}@example.test`;
    const password = "Disposable browser fixture only 2026";
    await main.getByRole("textbox", { name: "Email", exact: true }).fill(email);
    await main.locator('input[name="password"]:visible').fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await page.waitForURL(`${base}/playground`);
    await agent.getByText("Refund fixture review", { exact: true }).waitFor();
    check(starts === 0, "Signup admitted a run");

    await go("/dashboard/runs", "Runs");
    await main.getByText("No runs recorded", { exact: true }).waitFor();
    await go("/dashboard/billing", "Billing");
    await main.getByText("Paid plans are not available yet.", { exact: true }).waitFor();
    check((await main.innerText()).includes("15"), "Billing does not show the Free allowance");
    await go("/pricing", "Build and run workflows for free.");
    await main.getByRole("link", { name: "Open Playground", exact: true }).click();
    await screen("Workflow Playground");
    await agent.getByText("Refund fixture review", { exact: true }).waitFor();
    await input.fill("Review the refund for seeded order 4821.");
    await run.click();
    const approve = page.getByRole("button", { name: "Approve as proposed", exact: true });
    await approve.waitFor();

    await go("/dashboard", "Overview");
    check(!/Nothing waiting on you|priority queue|Polar/i.test(await main.innerText()), "Overview has an unsupported state");
    await go("/dashboard/approvals", "Approvals");
    check(!/No pending approvals/.test(await main.innerText()), "Approvals page claims no approvals while awaiting review");
    await main.getByRole("link", { name: "Open Playground" }).click();
    await approve.click();
    const deck = page.getByRole("region", { name: "Run deck" });
    await deck.getByRole("tab", { name: "Output" }).click();
    await deck.getByRole("tabpanel", { name: "Output" }).getByText("Fixture refund reviewed.", { exact: true }).waitFor();
    await deck.getByRole("tab", { name: "Usage" }).click();
    await deck.getByText("Output tokens", { exact: true }).waitFor();
    await deck.getByRole("tab", { name: "Evaluation" }).click();
    await deck.getByText("Refund demo checks · expected branch: yes", { exact: true }).waitFor();

    const code = page.getByRole("tab", { name: "Code", exact: true });
    const generated = page.locator('pre[aria-label="Generated Python"]');
    await code.click();
    await generated.waitFor();
    const expected = await generated.textContent();
    check(expected?.includes("execute_workflow"), "Recorded Python missing");
    await page.reload();
    const reloadedSource = page.waitForResponse((response) =>
      response.request().method() === "GET" && /^\/runs\/[^/]+\/source$/.test(new URL(response.url()).pathname));
    if (!(await generated.isVisible())) await code.click();
    const response = await reloadedSource;
    check(response.ok() && await response.text() === expected, "Restored source differs from the original run");
    await page.evaluate((source) => {
      const write = navigator.clipboard.writeText.bind(navigator.clipboard);
      navigator.clipboard.writeText = (value) => {
        if (value !== source) throw new Error("Copy did not pass exact source to the clipboard");
        return write(value);
      };
    }, expected);
    await page.getByRole("button", { name: "Copy Python" }).click();
    await page.getByText("Python copied.", { exact: true }).waitFor();
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    check(copied === expected || copied.replaceAll("\r\n", "\n") === expected,
      "Clipboard content differed beyond native line endings");
    check(starts === 1 && decisions === 1, "The journey repeated a run or approval");

    await go("/dashboard/runs", "Runs");
    const table = main.getByRole("region", { name: "Latest runs table" });
    await table.getByRole("cell", { name: "completed" }).waitFor();
    await table.getByRole("columnheader", { name: "Tokens" }).waitFor();
    await page.getByRole("button", { name: "Sign out", exact: true }).click();
    await page.waitForURL(`${base}/`);
    await go("/login", "Log in");
    await main.getByRole("textbox", { name: "Email", exact: true }).fill(email);
    await main.locator('input[name="password"]:visible').fill(password);
    await main.getByRole("button", { name: "Log in", exact: true }).click();
    await page.waitForURL(`${base}/dashboard`);
    check(issues.length === 0, issues.join("\n"));
  }
}
