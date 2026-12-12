# Design

本变更未单独维护详细设计文档。实现要点：

- `ChatTranscript` 增加可选的 `isSending` 输入，用纯展示状态区分「空会话」「等待首个回答字符」「已有内容」三种情况。
- 空会话展示助手头像与能力说明；发送中且尚无助手草稿时展示三点打字指示。
- 打字指示在 `prefers-reduced-motion: reduce` 下不使用动画，保持静态可读。

详细行为与验证步骤见 `proposal.md` 与 `tasks.md`。
