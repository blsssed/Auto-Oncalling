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
  if (detail === null || typeof detail !== "object" || !("code" in detail)) {
    return false;
  }
  // 并发请求可能先撞上吊销、后撞上过期；两者都意味着需要重新登录。
  const code = (detail as { readonly code?: unknown }).code;
  return code === "AUTH_SESSION_EXPIRED" || code === "AUTH_SESSION_REVOKED";
}
