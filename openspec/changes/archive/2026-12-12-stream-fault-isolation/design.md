# Design

本变更未单独维护详细设计文档。实现要点：

- 聊天流把 MCP 工具发现、标题生成、用量刷新、助手消息落库和工具审计分别包在独立 `try` 中，非核心依赖失败时写入脱敏日志并继续主流程。
- MCP 与记忆降级通过共享 `notice` SSE 事件告知前端，不把整条流打成 `error`；真正的 LLM/主流程失败仍返回 `error`。
- SQLite 连接初始化统一启用 WAL、`busy_timeout` 与 `synchronous=NORMAL`，降低并发写入的 `database is locked` 风险。

详细行为与验证步骤见 `proposal.md` 与 `tasks.md`。
