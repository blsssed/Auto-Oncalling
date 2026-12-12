# 配置与运维

应用只读取本地 `config/project.json` 和可选的 `config/user.project.json`，不读取本机环境变量。两个文件都被 Git 忽略；仓库只保留不含真实凭据的模板。不要为本项目创建 `.env` 文件，也不要提交本地配置。

首次使用时，在仓库根目录执行：

```bash
cp config/project.template.json config/project.json
cp config/user.project.template.json config/user.project.json
```

## 项目交付后的个人配置

在本地 `config/user.project.json` 中填写使用者自己的模型密钥、CLS 凭据和 CLS 日志目标。其他运行参数可在本地 `config/project.json` 中调整：

| 配置字段 | 替换为 |
| --- | --- |
| `llm.apiKey` | 使用者自己的模型服务密钥 |
| `clsMcpServer.secretId` | 使用者自己的 CLS 凭据 ID |
| `clsMcpServer.secretKey` | 使用者自己的 CLS 凭据密钥 |
| `clsLogUpload.region` | 使用者自己的 CLS 地域 |
| `clsLogUpload.logsetId` | 使用者自己的 CLS 日志集 ID |
| `clsLogUpload.topicId` | 使用者自己的 CLS 主题 ID |
| `langfuse.publicKey` / `langfuse.secretKey` | 使用者自己的 Langfuse 云项目密钥（可选） |

模板中的凭据字段必须保持为空。即使仓库是私有仓库，也不要提交真实密钥；已暴露的密钥应在对应云平台立即轮换。

## 个人中心自助模型配置

除手改本地 JSON 配置外，使用者还可以在前端「个人中心 → 模型配置」（左下角头像进入）自助修改 LLM 配置：`apiKey`、`baseUrl`、`chatModel` 与上下文窗口、`embeddingModel` 与维度、`rerankModel`/`rerankUrl`、温度、超时和重试次数；以及可选的 Langfuse 追踪段：`enabled` 开关、`host`、`publicKey` 与 `secretKey`。该页面调用 `GET / PUT /config/llm`，写入本地 `config/user.project.json` 并**立即热生效，无需重启后端**（下一个请求即用新配置重建 LLM/Embedding/Rerank provider、检索缓存与 Langfuse tracing provider）。

安全与语义约定：

- `GET /config/llm` 永不回传密钥本体：LLM `apiKey` 与 Langfuse `publicKey`/`secretKey` 都只返回 `*Configured` 与 `*Last4`；`/config/check` 同样不序列化任何密钥。
- 保存时 `apiKey` 与 Langfuse 密钥留空表示保持现有值；当前未配置任何密钥时留空会返回 `VALIDATION_MISSING_FIELD`。启用 Langfuse 追踪时必须提供（或已配置）`publicKey` 与 `secretKey`；关闭追踪只改 `enabled`，已保存的密钥保留以便随时重新启用。
- 保存成功后 `modelCapabilities` 中的上下文窗口会随对话模型自动同步；写入采用原子替换，写后校验（LLM 配置 + Langfuse 配置）失败会自动回滚为原配置并返回 `MODEL_CONFIGURATION_INVALID`。
- 修改中的表单未保存时，「测试连接」不会执行；保存后它复用 `GET /config/check` 展示配置校验与 LLM 依赖探测结果。

「个人中心 → 个人信息」支持修改昵称（`PUT /auth/profile`）与修改密码（`PUT /auth/password`）。修改密码需验证当前密码，成功后**该用户全部登录会话被吊销**，需要用新密码重新登录。

## 认证会话、登录限流与密码策略

`config/project.json` 的 `auth` 段控制会话生命周期与登录防护：

| 配置字段 | 默认值 | 说明 |
| --- | --- | --- |
| `auth.session.absoluteDays` | `30` | 会话绝对有效期（天），从创建时算起 |
| `auth.session.idleDays` | `7` | 会话空闲有效期（天），从最后一次认证算起 |
| `auth.loginRateLimit.maxFailures` | `5` | 滑动窗口内允许的失败次数 |
| `auth.loginRateLimit.windowSeconds` | `900` | 滑动窗口长度（秒） |

- 会话超过绝对有效期或空闲有效期时，认证请求返回 `AUTH_SESSION_EXPIRED`（HTTP 401），服务端同时吊销该会话；再次使用同一 token 会得到 `AUTH_SESSION_REVOKED`。每次成功认证都会刷新空闲计时。
- 登录失败按「邮箱 + 客户端 IP」计数。窗口内失败达到上限后，即使密码正确也返回 HTTP 429 `AUTH_LOGIN_RATE_LIMITED`；成功登录清零该计数。限流日志只记录邮箱哈希与 IP，不写明文邮箱。
- **已知限制**：限流状态保存在当前进程内，重启后清零；多进程部署时每个进程独立计数。本地优先的单进程部署可以接受，若未来改为多实例部署需要迁移到共享存储。
- 密码长度至少 12 个字符，并拒绝内置常见弱口令表；注册与修改密码使用同一策略。已注册用户不受影响，直到其主动修改密码。

## 出站地址安全校验（SSRF）

Prometheus 数据源与 MCP 连接共用 `security.outboundPolicy` 校验：

| 配置值 | 行为 |
| --- | --- |
| `allow-private`（默认） | 允许回环与私网地址，便于本机 Prometheus / CLS MCP；仍拒绝云元数据、链路本地、未指定、多播与保留地址 |
| `public-only` | 在上一行基础上额外拒绝回环与私网地址 |

- 始终拒绝：非 `http`/`https`、URL 带 userinfo、`169.254.169.254`、`fd00:ec2::254`、`metadata.google.internal` 等元数据目标、`fe80::/10` 与 `169.254.0.0/16` 链路本地地址、`0.0.0.0`、多播和保留地址。
- 保存数据源/连接、执行 `:check` 以及真正发起请求前都会校验；每次校验重新解析 DNS，并对**所有**解析结果检查，防止 DNS 变更绕过创建时的检查。
- Prometheus、告警源与 rerank 的 HTTP 客户端显式关闭自动重定向；Streamable HTTP MCP 客户端也关闭重定向。MCP SSE 传输由官方 SDK 管理，无法完全关闭重定向；这是残余风险。需要严格隔离时请设置 `public-only`，并在网络层限制 MCP Server 的出站访问。
- `security.outboundPolicy` 在应用启动时读取；修改后需要重启后端才会生效。损坏的配置文件会回退到更严格的 `public-only`，而不是 `allow-private`。

## 配置文件权限

`config/project.json` 与 `config/user.project.json` 含模型密钥、CLS 凭据等敏感信息，建议设置为仅当前用户可读写：

```bash
chmod 600 config/project.json config/user.project.json
```

启动时与 `GET /config/check` 都会检查这两个文件是否被 group/world 可读；问题只告警、不阻断启动，并通过 `permissionWarnings` 返回。日志只包含文件名与权限位，不读取或输出文件内容。

## Langfuse 追踪（可选）

Langfuse 追踪默认关闭。启用方式：在本地 `config/project.json`（或 `user.project.json`）中将 `langfuse.enabled` 设为 `true`，并填入 [app.langfuse.com](https://app.langfuse.com) 项目的 `publicKey` / `secretKey`；`host` 默认 `https://cloud.langfuse.com`，一般无需修改。

启用后，聊天链、AIOps 诊断链和聊天记忆压缩的 LLM 调用会上报到 Langfuse 控制台，trace 名称分别为 `chat-agent`、`aiops-diagnosis`、`chat-memory-compaction`；每个 trace 的 metadata 带 `requestId`，可与本地 JSON 日志互查。配置缺失、`enabled=false` 或 Langfuse SDK/网络故障时自动静默降级，不影响聊天与诊断的正常运行。`GET /api/config/check` 会报告 `langfuse` 段的有效性（不序列化密钥）。

## 真实日志与本地告警样例

真实 CLS 日志上传和本地 active-alert 演示属于显式运维流程，不是常规应用启动的一部分。请遵循[真实 CLS 日志与告警教程](tutorials/real-log-and-alert.md)，分别执行其中的日志上传脚本和本地告警命令。
