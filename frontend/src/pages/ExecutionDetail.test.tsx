import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ExecutionDetailPage } from "./ExecutionDetail";

function task(status: string) {
  return {
    id: "t1",
    agent_id: "a1",
    agent_name: "Triage",
    title: "Billing login",
    input: {},
    status,
    result: null,
    error: null,
    attempt: 0,
    max_retries: 2,
    dead_letter: false,
    finished_at: null,
    steps: [],
  };
}

/** Each connection to the event stream sends one status and then closes, like the 120 second limit. */
function mockStreams(statuses: string[]) {
  let connections = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      if (path.endsWith("/events")) {
        const status = statuses[Math.min(connections, statuses.length - 1)];
        connections += 1;
        return new Response(`event: task\ndata: ${JSON.stringify(task(status))}\n\n`);
      }
      if (path.endsWith("/retry")) return new Response(JSON.stringify(task("queued")));
      return new Response(JSON.stringify({ items: [], total: 0, page: 1, page_size: 20 }));
    }),
  );
  return () => connections;
}

function open() {
  render(
    <MemoryRouter initialEntries={["/executions/t1"]}>
      <Routes>
        <Route path="/executions/:taskId" element={<ExecutionDetailPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("execution live updates", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reconnects when the stream closes before the task has finished", async () => {
    const connections = mockStreams(["running", "completed"]);
    open();
    expect(await screen.findByText("completed", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(connections()).toBe(2);
  });

  it("follows the task again after a retry", async () => {
    mockStreams(["failed", "completed"]);
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    expect(await screen.findByText("completed", {}, { timeout: 4000 })).toBeInTheDocument();
  });

  it("does not reconnect once the task has finished", async () => {
    const connections = mockStreams(["completed"]);
    open();
    await screen.findByText("completed");
    await new Promise((resolve) => setTimeout(resolve, 1300));
    expect(connections()).toBe(1);
  });
});
