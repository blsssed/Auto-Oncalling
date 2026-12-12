/**
 * 登录态失效的跨模块通知。
 *
 * 传输层（HTTP/SSE）不直接依赖 Pinia 或 router，只负责发出“需要重新登录”
 * 的信号；应用入口注册监听后统一清理本地状态并跳转登录页。
 */

const listeners = new Set<() => void>();

export function onSessionInvalidated(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function notifySessionInvalidated(): void {
  for (const listener of [...listeners]) {
    listener();
  }
}

export function isSessionExpiredError(error: unknown): boolean {
  if (error === null || typeof error !== "object" || !("error" in error)) {
    return false;
  }
  const detail = (error as { readonly error?: unknown }).error;
  return detail !== null && typeof detail === "object" &&
    "code" in detail && (detail as { readonly code?: unknown }).code === "AUTH_SESSION_EXPIRED";
}
