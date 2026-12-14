# 值班台首轮验证

## 浏览器回归
- 比较 `main`（`ff28fa6`）和本 PR 的生产构建。使用同一台 Linux 云端环境和同一无头 Chromium；每次启动新浏览器，禁用缓存并在采样前触发 GC。
- 使用一个合成告警、320 条合成诊断事件、一次报告和结果证据。创建成功后，诊断 SSE 故意停顿两秒。原版停在告警页，新版在流结束前已进入详情。
- 1440 px 与 375 px 检查核心页面、滚动和响应式布局，无横向溢出或页面脚本错误；另以 320、768 px 检查「更多」导航，验证键盘操作、引用定位和历史返回。
- 全部诊断事件仍被保留。调查过程默认折叠，不挂载时间线和证据明细，引用操作会展开并定位。离开工作区时终止本地诊断流，不取消后端任务。

| 同一告警、1440 px | main | 本 PR |
| --- | ---: | ---: |
| 首次进入告警页请求的 JavaScript，压缩前 | 1,020,272 B | 277,040 B |
| 告警页稳定后 JS heap | 4.47 MiB | 3.29 MiB |
| 诊断结束、过程未展开时 JS heap | 9.05 MiB | 4.59 MiB |

这里的 heap 是 CDP 读取的 JavaScript 堆，不是标签页总内存，更不是 Windows、后端或 Docker 内存。打开完整过程仍会渲染历史事件。没有连接真实后端、Docker Desktop、Prometheus 或 CLS，未实测这些进程，未调整它们的配置。Docker 基线可在同一 Windows 工作负载用 `docker stats --no-stream` 单独记录，不能从此表外推。

## 验证命令
- `npm run frontend:typecheck` 通过。
- `npm run frontend:test`：31 个文件，152 项通过。
- `npm run frontend:build` 通过；指标页的延迟加载 chunk 仍超过 500 kB，Vite 有体积提示。
- `npm run docs:build` 通过；已校验 OpenSpec WIKI 的 include 和侧边栏。
- `openspec validate simplify-duty-desk --type change` 通过。
- `openspec validate --all` 已执行；现存 `diagnosis-visualization-polish` 在未修改基线与本 PR 都未通过，本轮不修改该项。

## 截图（合成数据）
- [桌面告警列表](./screenshots/alerts-desktop.jpg)
- [375 px 诊断详情](./screenshots/diagnosis-mobile.jpg)
