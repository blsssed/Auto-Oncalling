import type { SseEvent } from "@agent-py/api-contracts";

import { notifySessionInvalidated } from "../authSession";
import {
  ApiClientError,
  buildTransportHeaders,
  networkUnavailableError,
  readApiError,
  type ApiClientOptions
} from "./apiClient";

export interface SseStreamOptions {
  /**
   * 仅对可安全重放的流开启。聊天 POST 流会重跑 Agent，必须保持关闭；
   * 告警快照流与诊断回放流可以按 Last-Event-ID 续传。
   */
  readonly retry?: boolean;
  /**
   * 服务端正常关闭连接后是否也重连。仅用于长期订阅的告警流；
   * 诊断流在终态正常关闭，必须保持 false。
   */
  readonly retryOnEnd?: boolean;
}

export interface SseClientOptions extends ApiClientOptions {
  /** 测试注入点：默认按指数退避等待。 */
  readonly sleep?: (milliseconds: number) => Promise<void>;
  readonly retryDelayMs?: number;
  readonly maxRetryAttempts?: number;
}

export interface SseClient {
  stream(path: string, init?: RequestInit, options?: SseStreamOptions): AsyncIterable<SseEvent>;
}

const DEFAULT_RETRY_DELAY_MS = 1000;
const MAX_RETRY_DELAY_MS = 30000;
const DEFAULT_MAX_RETRY_ATTEMPTS = 5;

export function createSseClient(options: SseClientOptions): SseClient {
  const fetchImpl = options.fetchImpl ?? fetch;
  const baseUrl = options.baseUrl.replace(/\/+$/, "");
  const sleep =
    options.sleep ??
    ((milliseconds: number) =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, milliseconds);
      }));
  const initialRetryDelayMs = options.retryDelayMs ?? DEFAULT_RETRY_DELAY_MS;
  const maxRetryAttempts = options.maxRetryAttempts ?? DEFAULT_MAX_RETRY_ATTEMPTS;

  async function connect(
    path: string,
    init: RequestInit,
    lastEventId: string | null
  ): Promise<ReadableStream<Uint8Array>> {
    const headers = new Headers(init.headers);
    if (lastEventId !== null) {
      headers.set("Last-Event-ID", lastEventId);
    }
    let response: Response;
    try {
      response = await fetchImpl(`${baseUrl}${path}`, {
        ...init,
        headers: buildTransportHeaders({
          accept: "text/event-stream",
          body: init.body,
          headers,
          token: options.getAccessToken()
        })
      });
    } catch (error) {
      // AbortSignal 不是网络故障：原样抛出，让重试循环立即退出。
      if (isAbortError(error, init.signal)) {
        throw error;
      }
      // 与 HTTP client 一致：连接层失败给出可行动提示，而非通用兜底。
      throw new ApiClientError(networkUnavailableError(options.baseUrl), 0);
    }
    if (!response.ok) {
      throw new ApiClientError(await readApiError(response), response.status);
    }
    if (response.body === null) {
      throw new ApiClientError({
        code: "SYSTEM_UNAVAILABLE",
        category: "system",
        httpStatus: 503,
        message: "服务暂时不可用，请稍后重试。"
      });
    }
    return response.body;
  }

  return {
    async *stream(path: string, init: RequestInit = {}, streamOptions: SseStreamOptions = {}): AsyncIterable<SseEvent> {
      const retry = streamOptions.retry === true;
      const retryOnEnd = streamOptions.retryOnEnd === true;
      let lastEventId: string | null = null;
      let retries = 0;
      for (;;) {
        if (isAborted(init.signal)) {
          throw _abortError();
        }
        let receivedEvent = false;
        try {
          const body = await connect(path, init, lastEventId);
          for await (const event of readEvents(body, (id) => {
            lastEventId = id;
          })) {
            receivedEvent = true;
            yield event;
          }
          // 有事件成功送达说明连接曾正常工作，重试计数清零；
          // 只有「连上但一个事件都没有」才继续累积，避免正常重连耗尽额度。
          if (receivedEvent) {
            retries = 0;
          }
          // 诊断流在终态正常关闭，不应重连并重复回放；告警流可重新订阅。
          if (!retry || !retryOnEnd) {
            return;
          }
        } catch (error) {
          if (receivedEvent) {
            retries = 0;
          }
          if (isAbortError(error, init.signal)) {
            throw error;
          }
          if (!retry || isAuthRejection(error)) {
            if (isAuthRejection(error)) {
              notifySessionInvalidated();
            }
            throw error;
          }
          if (!isRetryable(error) || retries >= maxRetryAttempts) {
            throw error;
          }
          retries += 1;
          await sleep(_retryDelay(initialRetryDelayMs, retries));
          if (isAborted(init.signal)) {
            throw _abortError();
          }
          continue;
        }
        if (retries >= maxRetryAttempts) {
          return;
        }
        retries += 1;
        await sleep(_retryDelay(initialRetryDelayMs, retries));
        if (isAborted(init.signal)) {
          throw _abortError();
        }
      }
    }
  };
}

function _retryDelay(initialDelayMs: number, retryNumber: number): number {
  return Math.min(initialDelayMs * 2 ** (retryNumber - 1), MAX_RETRY_DELAY_MS);
}

function isAborted(signal: AbortSignal | null | undefined): boolean {
  return signal?.aborted === true;
}

function _abortError(): Error {
  const error = new Error("The SSE request was aborted.");
  error.name = "AbortError";
  return error;
}

function isAbortError(error: unknown, signal: AbortSignal | null | undefined): boolean {
  if (
    error !== null &&
    typeof error === "object" &&
    "name" in error &&
    (error as { readonly name?: unknown }).name === "AbortError"
  ) {
    return true;
  }
  // 有些 fetch 实现 abort 后抛出普通 TypeError；只要不是后端 API 错误，
  // signal 已中止就按 abort 处理，避免误重试。
  return !(error instanceof ApiClientError) && signal?.aborted === true;
}

function isAuthRejection(error: unknown): boolean {
  // 只有 401（未认证 / 会话过期或吊销）才清理登录态；
  // 403 是无权访问已登录资源，不应把用户踢下线。
  return error instanceof ApiClientError && error.status === 401;
}

function isRetryable(error: unknown): boolean {
  if (!(error instanceof ApiClientError)) {
    return true;
  }
  return error.status === 0 || error.status >= 500;
}

async function* readEvents(
  body: ReadableStream<Uint8Array>,
  onEventId: (id: string) => void
): AsyncGenerator<SseEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      const parsed = parseSseFrames(buffer);
      buffer = parsed.remainder;
      for (const event of parsed.events) {
        onEventId(event.id);
        yield event;
      }
    }
    buffer += decoder.decode();
    const parsed = parseSseFrames(buffer);
    for (const event of parsed.events) {
      onEventId(event.id);
      yield event;
    }
  } finally {
    // 消费方提前退出（如离开页面停止订阅）时必须取消底层流，
    // 否则连接保持打开，耗尽浏览器对同一主机的并发连接配额。
    void reader.cancel().catch(() => undefined);
  }
}

function parseSseFrames(buffer: string): {
  readonly events: readonly SseEvent[];
  readonly remainder: string;
} {
  const frames = buffer.split(/\r?\n\r?\n/);
  const remainder = frames.pop() ?? "";
  const events: SseEvent[] = [];
  for (const frame of frames) {
    const data = frame
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice("data:".length).trimStart())
      .join("\n");
    if (data.length === 0) {
      continue;
    }
    try {
      const event: unknown = JSON.parse(data);
      if (!isSseEvent(event)) {
        throw new Error("Invalid shared SSE event.");
      }
      events.push(event);
    } catch {
      throw new ApiClientError({
        code: "SYSTEM_INTERNAL_ERROR",
        category: "system",
        httpStatus: 500,
        message: "系统暂时无法完成该请求，请稍后重试。"
      });
    }
  }
  return { events, remainder };
}

function isSseEvent(value: unknown): value is SseEvent {
  return (
    value !== null &&
    typeof value === "object" &&
    "id" in value &&
    "type" in value &&
    "channel" in value &&
    "timestamp" in value &&
    typeof value.id === "string" &&
    typeof value.type === "string" &&
    typeof value.channel === "string" &&
    typeof value.timestamp === "string"
  );
}
