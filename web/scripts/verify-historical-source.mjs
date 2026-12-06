/** Playwright MCP check for data from seed-historical-source.mjs. */
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- Playwright MCP entry function.
async function verifyHistoricalSource(current) {
  const base = "http://127.0.0.1:3001";
  const older = `run_${"1".repeat(32)}`;
  const downgradedRun = `run_${"5".repeat(32)}`;
  const foreignAuthor = `run_${"3".repeat(32)}`;
  const missing = `run_${"4".repeat(32)}`;
  function check(condition, message) { if (!condition) throw new Error(message); }
  for (const width of [1440, 390]) {
    for (const tier of ["paid", "downgraded", "free"]) {
      const context = await current.context().browser().newContext({
        viewport: { width, height: 900 }, reducedMotion: "reduce",
      });
      try {
        await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
        const page = await context.newPage();
        page.setDefaultTimeout(8000);
        await page.goto(`${base}/login`);
        const main = page.getByRole("main");
        await main.getByRole("textbox", { name: "Email", exact: true }).fill(`v1-history-${tier}@example.test`);
        await main.locator('input[name="password"]:visible').fill("Disposable history fixture only 2026");
        await main.getByRole("button", { name: "Log in", exact: true }).click();
        await page.waitForURL(`${base}/dashboard`);
        let reads = 0;
        let mutations = 0;
        page.on("request", (request) => {
          const pathname = new URL(request.url()).pathname;
          if (pathname.startsWith("/api/playground/runs/") && pathname.endsWith("/source")) reads++;
          if (request.method() === "POST" && (pathname === "/runs" || pathname.startsWith("/approvals/"))) mutations++;
        });
        if (tier === "free") {
          const response = await page.request.get(`${base}/api/playground/runs/${older}/source`);
          check(response.status() === 403, "Foreign Free user received source");
          continue;
        }
        const runId = tier === "paid" ? older : downgradedRun;
        const sourceUrl = `${base}/api/playground/runs/${runId}/source`;
        await page.goto(`${base}/dashboard/runs`);
        const row = main.getByRole("row").filter({ hasText: runId });
        await row.getByRole("link", { name: "View recorded Python" }).click();
        await main.getByRole("heading", { name: "Recorded Python" }).waitFor();
        check(reads === 0, "History automatically read source");
        const access = await page.request.get(sourceUrl);
        if (tier === "downgraded") {
          check(access.status() === 403, "Downgraded author must receive 403");
          await page.getByText("free · 10 runs per week", { exact: true }).waitFor();
          const denial = await access.json();
          check(denial.code === "paid_feature_required" && Object.keys(denial).length === 1,
            "Downgraded author received unexpected source response");
          await main.getByRole("button", { name: "Reveal Python" }).click();
          await main.getByRole("link", { name: "View plans" }).waitFor();
          check(await main.locator('pre[aria-label="Generated Python"]').count() === 0, "Downgrade exposed source");
          check(await main.getByRole("button", { name: "Copy Python" }).count() === 0, "Downgrade exposed copy");
          check(reads === 1 && mutations === 0, "Denied reveal must perform one read and no mutations");
          continue;
        }
        check(access.status() === 200, "Paid author must receive 200");
        await page.getByText("pro · 60 runs per day", { exact: true }).waitFor();
        const expected = await access.text();
        check(expected === '# Recorded synthetic workflow 1\nprint("fixture")\n', "Historical source is not the older snapshot");
        await main.getByRole("button", { name: "Reveal Python" }).click();
        const python = main.locator('pre[aria-label="Generated Python"]');
        await python.waitFor();
        check(await python.textContent() === expected, "Displayed Python differs from GET");
        await main.getByRole("button", { name: "Copy Python" }).click();
        await main.getByText("Python copied.", { exact: true }).waitFor();
        check((await page.evaluate(() => navigator.clipboard.readText())).replaceAll("\r\n", "\n") === expected,
          "Copied Python differs from GET");
        check(reads === 2 && mutations === 0, "Reveal/copy must perform two reads and no mutations");
        check((await page.request.get(`${base}/api/playground/runs/${foreignAuthor}/source`)).status() === 404,
          "Workspace peer received author-only bytes");
        await page.goto(`${base}/dashboard/runs/${missing}/source`);
        await main.getByRole("button", { name: "Reveal Python" }).click();
        await main.getByText("This run has no available source snapshot.", { exact: true }).waitFor();
      } finally {
        await context.close();
      }
    }
  }
  return "Historical source history/reveal access checks passed at 1440 and 390 px.";
}
