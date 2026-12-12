import { describe, expect, it, vi } from "vitest";

import { createApiClient } from "../src/api/apiClient";
import { createSseClient } from "../src/api/sseClient";
import { onSessionInvalidated } from "../src/authSession";

describe("application transport", () => {
  it("attaches the bearer token and unwraps the shared success envelope", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          ok: true,
          data: { id: "kb_user_1" },
          meta: { requestId: "req_1" }
        }),
        { headers: { "Content-Type": "application/json" }, status: 200 }
      )
    );
    const client = createApiClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1"
    });

    await expect(client.request<{ id: string }>("/knowledge-bases")).resolves.toEqual({
      id: "kb_user_1"
    });
    const request = fetchImpl.mock.calls[0];
    expect(request?.[0]).toBe("http://api.test/knowledge-bases");
    expect(new Headers(request?.[1]?.headers).get("Authorization")).toBe("Bearer token_1");
  });

  it("normalizes a malformed backend error body into a safe frontend error", async () => {
    const client = createApiClient({
      baseUrl: "http://api.test",
      fetchImpl: vi.fn<typeof fetch>().mockResolvedValue(
        new Response("upstream exploded", { status: 502 })
      ),
      getAccessToken: () => null
    });

    await expect(client.request("/health")).rejects.toMatchObject({
      message: "后端服务暂时不可用（HTTP 502），请查看 apps/backend/var/backend-local.log 后重试。",
      status: 502
    });
  });

  it("explains the backend address when fetch fails at the connection layer", async () => {
    const client = createApiClient({
      baseUrl: "http://api.test",
      fetchImpl: vi.fn<typeof fetch>().mockRejectedValue(new TypeError("Failed to fetch")),
      getAccessToken: () => null
    });

    await expect(client.request("/auth/login", { method: "POST" })).rejects.toMatchObject({
      message: "无法连接后端服务（http://api.test）。请确认后端已启动；本机日志见 apps/backend/var/backend-local.log。",
      status: 0
    });
  });

  it("notifies session invalidation for expired and revoked sessions", async () => {
    const invalidated = vi.fn();
    const unsubscribe = onSessionInvalidated(invalidated);
    const codes = ["AUTH_SESSION_EXPIRED", "AUTH_SESSION_REVOKED"] as const;
    for (const code of codes) {
      const client = createApiClient({
        baseUrl: "http://api.test",
        fetchImpl: vi.fn<typeof fetch>().mockResolvedValue(
          new Response(
            JSON.stringify({
              ok: false,
              error: {
                code,
                category: "auth",
                httpStatus: 401,
                message: "The authentication session is no longer valid."
              },
              meta: { requestId: "req_session" }
            }),
            { status: 401, headers: { "Content-Type": "application/json" } }
          )
        ),
        getAccessToken: () => "token_1"
      });

      await expect(client.request("/auth/me")).rejects.toMatchObject({ status: 401 });
    }
    unsubscribe();

    expect(invalidated).toHaveBeenCalledTimes(2);
  });

  it("explains the backend address when an SSE stream cannot connect", async () => {
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl: vi.fn<typeof fetch>().mockRejectedValue(new TypeError("Failed to fetch")),
      getAccessToken: () => null
    });

    await expect(async () => {
      for await (const _event of sse.stream("/aiops/alerts/stream", { method: "GET" })) {
        // 不应到达：连接层直接失败。
      }
    }).rejects.toMatchObject({
      message: "无法连接后端服务（http://api.test）。请确认后端已启动；本机日志见 apps/backend/var/backend-local.log。"
    });
  });

  it("parses chunked SSE frames as the shared event union", async () => {
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(
          encoder.encode(
            'data: {"id":"evt_1","type":"content.delta","channel":"chat",'
          )
        );
        controller.enqueue(encoder.encode('"timestamp":"2026-07-10T00:00:00Z","delta":"Hi","sequence":1}\n\n'));
        controller.close();
      }
    });
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl: vi.fn<typeof fetch>().mockResolvedValue(
        new Response(body, { headers: { "Content-Type": "text/event-stream" }, status: 200 })
      ),
      getAccessToken: () => "token_1"
    });
    const events = [];

    for await (const event of sse.stream("/chat/sessions/session_1/messages:stream", {
      body: JSON.stringify({ content: "Hello" }),
      method: "POST"
    })) {
      events.push(event);
    }

    expect(events).toEqual([
      expect.objectContaining({ delta: "Hi", type: "content.delta" })
    ]);
  });

  it("reconnects retryable GET streams and resumes with Last-Event-ID", async () => {
    const encoder = new TextEncoder();
    const receivedLastEventIds: Array<string | null> = [];
    let calls = 0;
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
      calls += 1;
      receivedLastEventIds.push(new Headers(init?.headers).get("Last-Event-ID"));
      if (calls === 1) {
        let pulls = 0;
        const body = new ReadableStream<Uint8Array>({
          pull(controller) {
            pulls += 1;
            if (pulls === 1) {
              controller.enqueue(
                encoder.encode(
                  'data: {"id":"evt_1","type":"alerts.snapshot","channel":"aiops","timestamp":"2026-07-10T00:00:00Z","items":[]}\n\n'
                )
              );
              return;
            }
            controller.error(new Error("connection lost"));
          }
        });
        return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
      }
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(
            encoder.encode(
              'data: {"id":"evt_2","type":"alerts.snapshot","channel":"aiops","timestamp":"2026-07-10T00:00:00Z","items":[]}\n\n'
            )
          );
          controller.close();
        }
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    });
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1",
      sleep: async () => undefined
    });
    const ids: string[] = [];

    for await (const event of sse.stream("/aiops/alerts/stream", { method: "GET" }, { retry: true })) {
      ids.push(event.id);
      if (ids.length === 2) {
        break;
      }
    }

    expect(ids).toEqual(["evt_1", "evt_2"]);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(receivedLastEventIds).toEqual([null, "evt_1"]);
  });

  it("resubscribes long-lived alert streams after a clean server close", async () => {
    const encoder = new TextEncoder();
    const receivedLastEventIds: Array<string | null> = [];
    let calls = 0;
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
      calls += 1;
      receivedLastEventIds.push(new Headers(init?.headers).get("Last-Event-ID"));
      const id = calls === 1 ? "evt_1" : "evt_2";
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(
            encoder.encode(
              `data: {"id":"${id}","type":"alerts.snapshot","channel":"aiops","timestamp":"2026-07-10T00:00:00Z","items":[]}\n\n`
            )
          );
          controller.close();
        }
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    });
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1",
      sleep: async () => undefined
    });
    const ids: string[] = [];

    for await (const event of sse.stream(
      "/aiops/alerts/stream",
      { method: "GET" },
      { retry: true, retryOnEnd: true }
    )) {
      ids.push(event.id);
      if (ids.length === 2) {
        break;
      }
    }

    expect(ids).toEqual(["evt_1", "evt_2"]);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(receivedLastEventIds).toEqual([null, "evt_1"]);
  });

  it("stops reconnecting after the retry limit", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("Failed to fetch"));
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1",
      sleep: async () => undefined
    });

    await expect(async () => {
      for await (const _event of sse.stream("/aiops/alerts/stream", { method: "GET" }, { retry: true })) {
        // 不应收到任何事件。
      }
    }).rejects.toMatchObject({ status: 0 });

    // 首次请求 + 最多 5 次重试。
    expect(fetchImpl).toHaveBeenCalledTimes(6);
  });

  it("does not retry 401 responses and clears the local session", async () => {
    const invalidated = vi.fn();
    const unsubscribe = onSessionInvalidated(invalidated);
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          ok: false,
          error: {
            code: "AUTH_UNAUTHENTICATED",
            category: "auth",
            httpStatus: 401,
            message: "Authentication is required."
          },
          meta: { requestId: "req_401" }
        }),
        { status: 401, headers: { "Content-Type": "application/json" } }
      )
    );
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1",
      sleep: async () => undefined
    });

    try {
      await expect(async () => {
        for await (const _event of sse.stream("/aiops/alerts/stream", { method: "GET" }, { retry: true })) {
          // 不应收到任何事件。
        }
      }).rejects.toMatchObject({ status: 401 });
    } finally {
      unsubscribe();
    }

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(invalidated).toHaveBeenCalledTimes(1);
  });

  it("does not retry or notify logout after an AbortError", async () => {
    const abortError = Object.assign(new Error("Aborted"), { name: "AbortError" });
    const invalidated = vi.fn();
    const unsubscribe = onSessionInvalidated(invalidated);
    const fetchImpl = vi.fn<typeof fetch>().mockRejectedValue(abortError);
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1",
      sleep: async () => undefined
    });

    try {
      await expect(async () => {
        for await (const _event of sse.stream(
          "/aiops/alerts/stream",
          { method: "GET" },
          { retry: true }
        )) {
          // 不应收到任何事件。
        }
      }).rejects.toMatchObject({ name: "AbortError" });
    } finally {
      unsubscribe();
    }

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(invalidated).not.toHaveBeenCalled();
  });

  it("does not retry 403 responses or clear the local session", async () => {
    const invalidated = vi.fn();
    const unsubscribe = onSessionInvalidated(invalidated);
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          ok: false,
          error: {
            code: "AUTH_FORBIDDEN",
            category: "auth",
            httpStatus: 403,
            message: "You do not have permission to access this resource."
          },
          meta: { requestId: "req_403" }
        }),
        { status: 403, headers: { "Content-Type": "application/json" } }
      )
    );
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1",
      sleep: async () => undefined
    });

    try {
      await expect(async () => {
        for await (const _event of sse.stream(
          "/aiops/alerts/stream",
          { method: "GET" },
          { retry: true }
        )) {
          // 不应收到任何事件。
        }
      }).rejects.toMatchObject({ status: 403 });
    } finally {
      unsubscribe();
    }

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(invalidated).not.toHaveBeenCalled();
  });

  it("resets the retry budget after each successful reconnect with events", async () => {
    const encoder = new TextEncoder();
    let calls = 0;
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async () => {
      calls += 1;
      const id = `evt_${calls}`;
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(
            encoder.encode(
              `data: {"id":"${id}","type":"alerts.snapshot","channel":"aiops","timestamp":"2026-07-10T00:00:00Z","items":[]}\n\n`
            )
          );
          controller.close();
        }
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    });
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1",
      sleep: async () => undefined
    });
    const ids: string[] = [];

    for await (const event of sse.stream(
      "/aiops/alerts/stream",
      { method: "GET" },
      { retry: true, retryOnEnd: true }
    )) {
      ids.push(event.id);
      if (ids.length === 7) {
        break;
      }
    }

    // 旧实现累计 5 次重连后会永久停止；成功送达事件后应重置计数。
    expect(ids).toHaveLength(7);
    expect(fetchImpl).toHaveBeenCalledTimes(7);
  });

  it("does not retry chat POST streams when the consumer opted out", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("Failed to fetch"));
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl,
      getAccessToken: () => "token_1",
      sleep: async () => undefined
    });

    await expect(async () => {
      for await (const _event of sse.stream("/chat/sessions/session_1/messages:stream", {
        body: JSON.stringify({ content: "Hello" }),
        method: "POST"
      })) {
        // 不应收到任何事件。
      }
    }).rejects.toMatchObject({ status: 0 });

    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("cancels the underlying stream when the consumer stops early", async () => {
    const encoder = new TextEncoder();
    let cancelled = false;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        // 先推一条完整事件，然后保持打开：模拟长期 SSE 连接。
        controller.enqueue(
          encoder.encode(
            'data: {"id":"evt_1","type":"alerts.snapshot","channel":"aiops","timestamp":"2026-07-10T00:00:00Z","items":[]}\n\n'
          )
        );
      },
      cancel() {
        cancelled = true;
      }
    });
    const sse = createSseClient({
      baseUrl: "http://api.test",
      fetchImpl: vi.fn<typeof fetch>().mockResolvedValue(
        new Response(body, { headers: { "Content-Type": "text/event-stream" }, status: 200 })
      ),
      getAccessToken: () => "token_1"
    });

    for await (const event of sse.stream("/aiops/alerts/stream", { method: "GET" })) {
      expect(event.type).toBe("alerts.snapshot");
      break;
    }
    // reader.cancel() 是异步收尾：给微任务一个执行机会。
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(cancelled).toBe(true);
  });
});
