import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { setTokens } from "./api/client";
import { App } from "./App";
import { AuthProvider } from "./auth/AuthContext";

const user = { id: "u1", email: "ada@example.com", full_name: "Ada", role: "user", is_active: true, is_demo: false, created_at: "" };
const agent = {
  id: "a1",
  owner_id: "u1",
  name: "Support Triage",
  description: "",
  system_prompt: "Triage",
  provider: null,
  model: null,
  tools: ["text_transform"],
  status: "active",
  max_retries: 2,
  timeout_seconds: 60,
  created_at: "",
  updated_at: "",
};

const serverConfig = { demo: false, registration: true, http_tool: true };

function mockApi(isDemo = false, config: Partial<typeof serverConfig> = {}) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      let body: unknown = { items: [], total: 0, page: 1, page_size: 20 };
      if (path.endsWith("/config")) body = { ...serverConfig, ...config };
      if (path.endsWith("/auth/login") || path.endsWith("/auth/demo")) body = { access_token: "a", refresh_token: "r", expires_in: 60, user };
      if (path.endsWith("/auth/me")) body = { ...user, is_demo: isDemo };
      if (path.endsWith("/agents/a1")) body = agent;
      if (path.endsWith("/dashboard")) {
        body = {
          tasks_by_status: {},
          agents_by_status: {},
          recent_activity: [],
          recent_tasks: [],
          system: { api: "ok", database: "ok", redis: "ok", queue_depth: 0, active_workers: 1, llm_provider: "mock" },
        };
      }
      return new Response(JSON.stringify(body));
    }),
  );
}

function open(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <App />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("routing", () => {
  beforeEach(() => mockApi());
  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it("sends signed-out visitors to the login page", async () => {
    open("/agents/a1");
    expect(await screen.findByLabelText("Password")).toBeInTheDocument();
    expect(screen.queryByText("Support Triage")).not.toBeInTheDocument();
  });

  it("opens a detail page directly when a session exists, as after a page refresh", async () => {
    setTokens("a", "r");
    open("/agents/a1");
    expect(await screen.findByRole("heading", { name: "Support Triage" })).toBeInTheDocument();
  });

  it("keeps the session when the API is down on page load, and recovers on retry", async () => {
    setTokens("a", "r");
    const working = fetch;
    const outage = { error: { code: "dependency_unavailable", message: "Redis is unavailable" } };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(outage), { status: 503 })));
    open("/agents/a1");
    expect(await screen.findByText("Redis is unavailable")).toBeInTheDocument();
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();

    vi.stubGlobal("fetch", working);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Support Triage" })).toBeInTheDocument();
  });

  it.each([
    [false, 1],
    [true, 0],
  ])("when is_demo is %s, shows %i account forms and OpenAI choices", async (isDemo, count) => {
    mockApi(isDemo);
    setTokens("a", "r");
    open("/settings");
    expect(await screen.findByRole("heading", { name: "Profile" })).toBeInTheDocument();
    expect(screen.queryAllByRole("button", { name: "Save profile" })).toHaveLength(count);
    expect(screen.queryAllByRole("button", { name: "Change password" })).toHaveLength(count);
    cleanup();
    open("/agents/new");
    expect(await screen.findByLabelText("Provider")).toHaveValue(isDemo ? "mock" : "");
    expect(screen.queryAllByRole("option", { name: "OpenAI-compatible" })).toHaveLength(count);
  });

  it("signs in to the demo with one click and sends no password", async () => {
    mockApi(false, { demo: true });
    open("/login");
    fireEvent.click(await screen.findByRole("button", { name: "Try the demo" }));
    expect(await screen.findByText("ada@example.com")).toBeInTheDocument();
    const call = vi.mocked(fetch).mock.calls.find(([path]) => path === "/api/v1/auth/demo");
    expect(call?.[1]).toMatchObject({ method: "POST" });
    expect(call?.[1]?.body).toBeUndefined();
  });

  it("does not offer the demo when the server has it off", async () => {
    open("/login");
    expect(await screen.findByRole("link", { name: "Create an account" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try the demo" })).not.toBeInTheDocument();
  });

  it("hides sign-up when registration is closed", async () => {
    mockApi(false, { demo: true, registration: false });
    open("/login");
    expect(await screen.findByRole("button", { name: "Try the demo" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Create an account" })).not.toBeInTheDocument();
    cleanup();
    open("/register");
    expect(await screen.findByText("Registration is closed on this server.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Create account" })).not.toBeInTheDocument();
  });

  it.each([
    [true, ["http_request", "branch"]],
    [false, ["branch"]],
  ])("when the HTTP tool is %s, saving an agent that has it sends %j", async (httpTool, saved) => {
    mockApi(false, { http_tool: httpTool });
    const answer = fetch;
    const withHttp = { ...agent, tools: ["http_request", "branch"] };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (path: string) =>
        path.endsWith("/agents/a1") ? new Response(JSON.stringify(withHttp)) : answer(path),
      ),
    );
    setTokens("a", "r");
    open("/agents/a1/edit");
    if (httpTool) expect(await screen.findByRole("checkbox", { name: /HTTP request/ })).toBeChecked();
    else expect(await screen.findByText(/HTTP request is turned off on this server/)).toBeInTheDocument();
    expect(screen.queryAllByRole("checkbox", { name: /HTTP request/ })).toHaveLength(httpTool ? 1 : 0);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("heading", { name: "Support Triage" })).toBeInTheDocument();
    const patch = vi.mocked(fetch).mock.calls.find(([, init]) => init?.method === "PATCH");
    expect(JSON.parse(String(patch?.[1]?.body)).tools).toEqual(saved);
  });

  it("keeps every option when the server's settings cannot be read", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 503 })));
    open("/login");
    expect(await screen.findByRole("link", { name: "Create an account" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try the demo" })).not.toBeInTheDocument();
  });

  it("goes to the dashboard after login", async () => {
    open("/login");
    fireEvent.change(await screen.findByLabelText("Email"), { target: { value: user.email } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "password123" } });
    fireEvent.click(screen.getByRole("button", { name: /sign in|log in/i }));
    expect(await screen.findByText("ada@example.com")).toBeInTheDocument();
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
  });
});
