import { api, getAccessToken, getRefreshToken, setTokens } from "./client";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status });
}

/** Accepts only the "new" access token. Each refresh token works once, like the real API. */
function mockApi() {
  let refreshes = 0;
  const fetchMock = vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path === "/api/v1/auth/refresh") {
      refreshes += 1;
      return refreshes === 1 ? json(200, { access_token: "new", refresh_token: "r2" }) : json(401, {});
    }
    const headers = init.headers as Record<string, string>;
    return headers.Authorization === "Bearer new" ? json(200, { ok: true }) : json(401, {});
  });
  vi.stubGlobal("fetch", fetchMock);
  return () => refreshes;
}

describe("session refresh", () => {
  beforeEach(() => setTokens("expired", "r1"));
  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it("refreshes when the profile request on page load gets a 401", async () => {
    mockApi();
    await expect(api("/api/v1/auth/me")).resolves.toEqual({ ok: true });
  });

  it("uses the refresh token once when several requests fail together", async () => {
    const refreshes = mockApi();
    await Promise.all([api("/api/v1/dashboard"), api("/api/v1/agents"), api("/api/v1/tasks")]);
    expect(refreshes()).toBe(1);
    expect(getAccessToken()).toBe("new");
  });

  it.each([
    [503, "r1"],
    [401, null],
  ])("when the refresh gets a %i, the stored refresh token becomes %s", async (status, expected) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (path: string) => json(path === "/api/v1/auth/refresh" ? status : 401, {})),
    );
    await expect(api("/api/v1/agents")).rejects.toMatchObject({ status });
    expect(getRefreshToken()).toBe(expected);
  });

  it("does not refresh after a wrong password at login", async () => {
    const refreshes = mockApi();
    await expect(api("/api/v1/auth/login", { method: "POST", body: {} })).rejects.toMatchObject({ status: 401 });
    expect(refreshes()).toBe(0);
  });
});
