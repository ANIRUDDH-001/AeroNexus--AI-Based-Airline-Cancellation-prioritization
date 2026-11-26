import { expect, test } from "@playwright/test";

test("historical OCC works with real data and respects the local boundary", async ({ page }, testInfo) => {
  const outbound: string[] = [];
  const pageErrors: string[] = [];
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") {
      outbound.push(url.hostname);
      return route.abort();
    }
    return route.continue();
  });
  page.on("pageerror", (error) => pageErrors.push(error.name));
  const started = performance.now();
  const devtools = await page.context().newCDPSession(page);
  await devtools.send("Performance.enable");
  const shell = await page.goto("/");
  const policy = shell?.headers()["content-security-policy"] ?? "";
  expect(policy).toContain("connect-src 'self'");
  expect(policy).toContain("frame-ancestors 'none'");
  expect(shell?.headers()["referrer-policy"]).toBe("no-referrer");
  const denied = await page.request.get("/api/v1/health", { headers: { Origin: "http://127.0.0.1:49151" } });
  expect(denied.status()).toBe(403);
  expect(denied.headers()["cache-control"]).toBe("no-store");
  await expect(page.getByRole("heading", { name: "Disruption control" })).toBeVisible();
  await expect(page.getByText("Canonical data ready")).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to workspace" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  const event = page.getByLabel("Historical disruption");
  await expect.poll(() => event.locator("option").count()).toBeGreaterThan(1);
  await event.selectOption({ index: 1 });
  await expect(page.getByRole("heading", { name: "Operational state" })).toBeVisible();
  await expect(page.getByText("Historical cancellations enter this view at scheduled departure.")).toBeVisible();
  console.log(`${testInfo.project.name} workbench ready in ${Math.round(performance.now() - started)} ms`);
  const methods = (await (await page.request.get("/api/v1/health")).json()).data.methods;
  if (process.env.AERONEXUS_FULL_ACCEPTANCE === "1") {
    expect(Object.keys(methods).sort()).toEqual(["allocate_cuts", "forecast", "recommend_recovery", "reconstruct", "simulate"]);
    expect(Object.entries(methods).filter(([, connected]) => !connected).map(([method]) => method)).toEqual([]);
  }
  if (methods.allocate_cuts) {
    await page.getByRole("button", { name: "Load eligible candidates" }).click();
    await page.getByText("Eligibility, restrictions and cost settings").click();
    await expect(page.getByRole("region", { name: "Candidate recovery actions" })).toBeVisible();
    await expect(page.getByLabel("Rank alternatives by")).toHaveValue("plans");
    await page.getByLabel("Cut target").fill("2");
    await page.getByRole("button", { name: "Optimize cut allocation" }).click();
    await expect(page.getByText("Objective recomputation passed")).toBeVisible();
    await expect(page.getByRole("heading", { name: "Cost breakdown" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Independent verification" })).toBeVisible();
    await page.getByRole("button", { name: /Alternative 1.*Equal cost/ }).click();
    await expect(page.getByText("Equally good under the configured costs")).toBeVisible();
    for (const mode of ["values", "allocations", "plans"]) {
      await page.getByLabel("Rank alternatives by").selectOption(mode);
      await page.getByRole("button", { name: "Optimize cut allocation" }).click();
      await expect(page.getByText("Objective recomputation passed")).toBeVisible();
    }
    if (methods.simulate) {
      await page.getByRole("button", { name: "Compare with no intervention" }).click();
      await expect(page.getByRole("columnheader", { name: "With plan" })).toBeVisible();
      await expect(page.getByRole("columnheader", { name: "Change", exact: true })).toBeVisible();
      await page.getByText("Affected flights", { exact: false }).click();
      await expect(page.getByRole("region", { name: "Simulated flight changes" })).toBeVisible();
    }
    await page.getByRole("button", { name: "Experimental network recovery" }).click();
    if (methods.recommend_recovery) {
      const recovery = page.waitForResponse((response) => response.url().endsWith("/api/v1/recovery") && response.request().method() === "POST");
      await page.getByRole("button", { name: "Evaluate recovery options" }).click();
      const recovered = await recovery;
      expect(recovered.ok()).toBeTruthy();
      const { data } = await recovered.json();
      expect(["OK", "ABSTAIN"]).toContain(data.status);
      if (data.status === "OK") {
        await expect(page.getByText("Verified within supported constraints").first()).toBeVisible();
      } else {
        await expect(page.getByText(data.abstention.reason_code, { exact: false })).toBeVisible();
      }
    } else {
      await expect(page.getByRole("button", { name: "Evaluate recovery options" })).toBeDisabled();
    }
  } else {
    await expect(page.getByRole("button", { name: "Optimize cut allocation" })).toBeDisabled();
    await expect(page.getByText("Allocation service unavailable", { exact: true })).toBeVisible();
  }
  await page.getByRole("button", { name: "Operations overview", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Observed operating day" })).toBeVisible();
  await page.getByRole("button", { name: "Network and movements", exact: true }).click();
  await expect(page.getByText("Final recorded outcomes", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Forecast cutoff (IST)")).toBeVisible();
  await expect(page.getByRole("region", { name: "Flight records" })).toBeVisible();
  await page.keyboard.press("Tab");
  const movementTable = page.getByRole("region", { name: "Flight records" });
  const initialFlight = await movementTable.locator("tbody tr").first().innerText();
  const pageFlipAt = performance.now();
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(movementTable.locator("tbody tr").first()).not.toHaveText(initialFlight);
  console.log(`${testInfo.project.name} flight page transition ${Math.round(performance.now() - pageFlipAt)} ms`);
  await movementTable.getByRole("button", { name: /Inspect flight/ }).first().click();
  await expect(page.getByRole("heading", { name: /Delay forecast/ })).toBeVisible();
  if (methods.forecast) {
    const served = page.waitForResponse((response) => response.url().endsWith("/api/v1/forecast") && response.request().method() === "POST");
    await page.getByRole("button", { name: "Request day-open forecast" }).click();
    const forecastReply = await served;
    expect(forecastReply.ok()).toBeTruthy();
    const { data } = await forecastReply.json();
    expect(data.forecasts.length).toBeGreaterThan(0);
    await expect(page.getByText("Model and fingerprint")).toBeVisible();
    if (data.forecasts[0].p_gt60_valid === false) {
      expect(data.forecasts[0].p_dep_delay_gt60).toBeNull();
      await expect(page.getByText("Unvalidated for this calibration cell")).toBeVisible();
    }
  } else {
    await expect(page.getByRole("button", { name: "Request day-open forecast" })).toBeDisabled();
  }
  await page.getByRole("button", { name: "Aircraft", exact: true }).click();
  const aircraft = page.getByRole("region", { name: "Registration, Type, Route span, Legs" });
  await expect(aircraft).toBeVisible();
  const rotationAt = performance.now();
  await aircraft.getByRole("button").first().click();
  await expect(page.getByRole("heading", { name: /Rotation ·/ })).toBeVisible();
  console.log(`${testInfo.project.name} rotation drill-down ${Math.round(performance.now() - rotationAt)} ms`);
  await page.getByRole("button", { name: "Historical replay", exact: true }).click();
  await expect(page.getByRole("button", { name: "Decision-time state" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("region", { name: "Flight records" })).toBeVisible();
  if (methods.reconstruct) {
    const response = page.waitForResponse((result) => result.url().endsWith("/api/v1/reconstruct") && result.request().method() === "POST");
    await page.getByRole("button", { name: "Evaluate missing assignments" }).click();
    const reconstructed = await response;
    expect(reconstructed.ok()).toBeTruthy();
    const { data } = await reconstructed.json();
    expect(data.audit).toBeTruthy();
    await expect(page.getByRole("heading", { name: "Tail reconstruction" })).toBeVisible();
  }
  await page.getByRole("button", { name: "+1 hour" }).click();
  await expect(page.getByRole("region", { name: "Flight records" })).toBeVisible();
  await page.getByRole("button", { name: "Observed cancellations" }).click();
  await expect(page.getByRole("button", { name: "Observed cancellations" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Research and validation", exact: true }).click();
  await expect(page.getByRole("article", { name: "Phase II report" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Severe-delay and recovery reliability" })).toBeVisible();
  await expect(page.getByText("Fresh-data validation required", { exact: true })).toBeVisible();
  await expect(page.getByText("crew legality", { exact: true })).toBeVisible();
  for (const view of ["Disruption control", "Operations overview", "Network and movements", "Historical replay", "Research and validation"]) {
    await page.getByRole("button", { name: view, exact: true }).click();
    await expect(page.getByRole("heading", { name: view, exact: true }).first()).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  }
  expect(outbound).toEqual([]);
  expect(pageErrors).toEqual([]);
  await page.getByRole("link", { name: "Skip to workspace" }).focus();
  await expect(page.getByRole("link", { name: "Skip to workspace" })).toBeFocused();
  const metrics = await devtools.send("Performance.getMetrics");
  const usedHeap = metrics.metrics.find((item) => item.name === "JSHeapUsedSize")?.value;
  console.log(`${testInfo.project.name} used browser JS heap ${Math.round((usedHeap ?? 0) / 1024 ** 2)} MiB`);
});
