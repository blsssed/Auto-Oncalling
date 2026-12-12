import { describe, expect, it } from "vitest";

import { toUserFacingError } from "../src/ui/userFacingError";

describe("user facing error mapping", () => {
  it("maps chat optional-dependency codes to Chinese degrade notices", () => {
    expect(
      toUserFacingError({
        error: {
          code: "CHAT_MCP_TOOLS_UNAVAILABLE",
          category: "business",
          httpStatus: 503,
          message: "MCP 工具源暂时不可用，本次对话未加载 MCP 工具。"
        }
      })
    ).toBe("MCP 工具源暂时不可用，本次对话未加载 MCP 工具。");
    expect(
      toUserFacingError({
        error: {
          code: "CHAT_MEMORY_UNAVAILABLE",
          category: "business",
          httpStatus: 503,
          message: "The system is temporarily unavailable."
        }
      })
    ).toBe("会话记忆暂时不可用，本次回答仅基于当前消息。");
  });

  it("maps session expiry and login rate limiting to Chinese notices", () => {
    expect(
      toUserFacingError({
        error: {
          code: "AUTH_SESSION_EXPIRED",
          category: "auth",
          httpStatus: 401,
          message: "The authentication session has expired."
        }
      })
    ).toBe("登录已过期，请重新登录。");
    expect(
      toUserFacingError({
        error: {
          code: "AUTH_LOGIN_RATE_LIMITED",
          category: "auth",
          httpStatus: 429,
          message: "Too many attempts."
        }
      })
    ).toBe("登录尝试过于频繁，请稍后再试。");
  });

  it("passes through specific transport-level Chinese details for unknown codes", () => {
    expect(
      toUserFacingError({
        error: {
          code: "SYSTEM_UNAVAILABLE",
          category: "system",
          httpStatus: 503,
          message: "无法连接后端服务（http://127.0.0.1:8000）。请确认后端已启动。"
        }
      })
    ).toBe("无法连接后端服务（http://127.0.0.1:8000）。请确认后端已启动。");
  });
});
