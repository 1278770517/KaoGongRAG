# 考公 RAG 智能体交接

当前可以通过本地 Deep Agents CLI 查题、抽题、调用网页搜索，并恢复 PostgreSQL 里的旧对话追问题目解析。真实 OpenSandbox 已参与旧会话复测。下一阶段是把这些能力接到正式会话服务，再逐步实现错题复习和出题流程。产品需求与验收口径见 [PRD](PRD.md)。

## 从哪里接手

| 能力 | 当前入口与状态 |
| --- | --- |
| 对话联调 | [test_deep_agent_smoke.py](../tests/test_deep_agent_smoke.py) 装配行测系统提示词、百炼 `qwen-plus`、题库工具、WebSearch、会话记忆和沙箱中间件。CLI 是目前验证过的入口。 |
| 会话与记忆 | PostgreSQL `rag_agent_smoke` schema。`AsyncPostgresSaver` 保存短期会话，线程键是 `json.dumps([user_id, thread_id])`。`AsyncPostgresStore` 按用户保存学习偏好，CLI 提供 `/remember` 和 `/memory`。 |
| 沙箱 | [sandbox](../rag_service/agent/sandbox/) 实现 `OpenSandboxBackend`、稳定句柄 `SandboxBackendProxy` 和 `SessionSandboxManager`。同一进程按 `(user_id, thread_id)` 创建、切换、回收，切换时旧实例等待在途调用结束再回收。CLI 使用私有部署的 OpenSandbox，退出时回收实例。 |
| 调用前检查 | [middleware.py](../rag_service/agent/middleware.py) 中的 `SandboxHealthMiddleware` 在每轮开始时检查已绑定沙箱。`QuestionContextMiddleware` 在模型调用前精简旧会话中的题库工具结果，保留原 PostgreSQL 检查点。 |
| 查题与抽题 | [questions.py](../rag_service/agent/tools/custom/questions.py) 的 `create_question_tools(repo, providers, settings)` 返回两个 `@tool` 工具。搜索按关键词和分类走现有检索，随机抽题可省略分类。模型收到 `question_id`、`question_text`、`options`、`explanation`，图题字段保留必要的图片链接。 |
| 召回与重排 | [retrieval.py](../rag_service/retrieval.py) 复用 Milvus dense/BM25、PostgreSQL 回表和 RRF 融合。配置 `RERANK_ENABLED` 可启用百炼重排，重排失败时回退到 RRF。分类与权限约定见 [题库检索交接](agent-retrieval-handoff.md)。 |
| 网页搜索 | [websearch.py](../rag_service/agent/tools/mcp/websearch.py) 封装百炼 WebSearch MCP，读取 `DASHSCOPE_API_KEY`，缺省复用 `OCR_API_KEY`。CLI 已注册该工具。 |

题库工具目前在内部使用 `review=True`，适合本地讲题联调。正式接入前需要由服务层控制答案和解析的可见性，并核对 `LOCAL_REVIEW` 与发布状态。审核开关由服务端控制。

## 复测原会话

从项目根目录运行。模型、PostgreSQL、Milvus 和 OpenSandbox 使用项目现有 `.env` 配置。沙箱配置键是 `SANDBOX_API_URL` 和 `SANDBOX_API_KEY`。

```powershell
.venv/Scripts/python.exe -X utf8 tests/test_deep_agent_smoke.py --user me --thread practice-4
```

`me / practice-4` 是原有真实联调会话。该命令会向旧会话追加成功轮次。核对现状时优先只读加载保存的 state，查看历史原问和 `state.next`。需要隔离沙箱变量时可加 `--no-sandbox`。CLI 默认模型超时 90 秒，支持 `--model-timeout`。

- 典型故障是检索后让 Agent 解释刚找到的题，随后出现 `OpenAITimeoutError`。`practice-3` 与 `practice-4` 的旧日志显示请求在等待 HTTP 响应头时触发 `ReadTimeout`。旧题库结果过大是已处理的问题。现有证据无法确认超时由模型上下文长度、账号余额或某个上游组件单独引起。
- `practice-4` 原失败轮曾用真实模型隔离重放，约 47.7 秒返回，未写回原检查点。随后通过上述 CLI 在同一会话继续讲「就我国而言，汉语受到英语等其他外语的影响」，约 34.7 秒收到 HTTP 200，实际回复解释了 C「杞人忧天／筛选」。沙箱健康检查通过，回复已保存，读取时 `state.next == ()`。这验证了该会话的一次续聊。
- 复发时对齐 `call_id`，依次检查沙箱健康、题库工具条数与降级状态、模型请求字节数和工具消息数、HTTP 响应头耗时、最终 token 用量。入口见 [model_diagnostics.py](../rag_service/agent/model_diagnostics.py)。本地文件 `output/logs/agent_model.log` 和 `output/practice-4-transcript.md` 分别保留阶段日志和可读对话，取不到时可从本地日志或 PostgreSQL 重建。

## 后续工作与已讨论方向

1. **正式会话服务。** 按 PRD 第 14 节完成鉴权、对话归属校验、持久线程映射、流式响应与删除回收。服务层按已验证身份和对话 ID 调用沙箱管理器。首版按单进程单 Worker 验收，保留同一对话并发、迟到写入、重启和真实沙箱验证。
2. **沙箱故障与文件恢复。** PostgreSQL 检查点可恢复对话。OpenSandbox 文件随物理实例存在，切换后是新工作区。自动恢复及 `OpenSandbox` 配合 `StoreBackend` 备份关键文件已经讨论，待验证现有能力后再设计，尚未纳入正式 PRD。
3. **Agent 分工。** 讨论方向是主 Agent 识别意图和追问，区分复习错题、复习题库、新题模拟。主 Agent 查题与查错题，支持深入讲解并按需生成 Markdown。出题子 Agent 使用公开网页搜索和出题 skill。用户确认值得收录后，由主 Agent 提交异步入库任务，继续对话。这些属于讨论中的架构，待用户确认后实施。

## 接手注意

交接时 `rag_service/agent/` 和相关测试仍有未跟踪文件，工作区还有后端和前端的在途改动。换机器或切分支前先查看 `git status --short`，确认所需实现已经随交接一起转移。题库工具参数见现有测试，复测旧故障时优先使用原 state 和原问题。交接文档仅记录当前实现和已知验证结果。
