import { afterEach, expect, test, vi } from "vitest";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.resetModules();
});

test("the legacy browser client does not send a configured write key", async () => {
  vi.stubEnv("NEXT_PUBLIC_API_URL", "");
  vi.stubEnv("NEXT_PUBLIC_API_KEY", "synthetic-example");
  vi.resetModules();

  const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
    Response.json({ status: "ok", write_key_required: true }),
  );
  vi.stubGlobal("fetch", fetchMock);

  const { api } = await import("./api");
  await expect(api.health()).resolves.toMatchObject({ origin: "live" });

  expect(fetchMock).toHaveBeenCalledOnce();
  const [url, options] = fetchMock.mock.calls[0];
  expect(url).toBe("/api/health");
  expect(new Headers(options?.headers).has("X-AeroNexus-Key")).toBe(false);
});
