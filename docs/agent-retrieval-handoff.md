# 智能体题库检索交接

## 接入点

建议给智能体提供一个 `search_questions` 工具。智能体和题库服务在同一 Python 进程时，工具直接调用异步函数 `rag_service.retrieval.retrieve`。独立进程可以调用现有 `POST /search`，通过 `GET /categories` 读取分类目录。两种方式使用同一套召回、可见性和分类规则。

`retrieve` 已完成 Milvus dense 与 BM25 并发召回、PostgreSQL 批量回表、父题版本校验和按父题的 RRF 融合。开启 `RERANK_ENABLED` 时可继续使用百炼文本重排。工具层只需处理参数、会话范围与结果呈现。同进程接入时，复用应用 lifespan 中共享的 `repo` 和 `providers`，由应用负责释放连接。

## 工具参数与分类范围

| 参数 | 类型 | 约定 |
|---|---|---|
| `query` | 字符串 | 去除首尾空白后必填，HTTP 接口允许 1–2000 字符。可传问题原文和必要关键词。 |
| `limit` | 整数 | HTTP 接口允许 1–50。面向模型的工具示例默认取 5 条，避免携带过多题面。 |
| `exam_category` | 枚举 | `gk` 公基常识，`xingce` 行测。现有 HTTP 默认范围为公基。 |
| `category_parent_id` | 字符串或空 | 公基使用 `gk`。行测必填，例如 `judgment`。 |
| `category_child_id` | 字符串或空 | 行测可选，例如 `figure_reasoning`。空值覆盖选定父类下的题目。公基使用空值。 |

用户明确指定的范围优先，其次是会话已绑定题目的范围。普通提问可以从分类目录判断，无法可靠确定时请用户选分类。每次查一个父类。空结果或单路失败时应保留该范围，扩大范围需得到用户同意。非法父子组合由 `resolve_scope` 抛出 `ValueError("invalid_category_scope")`，HTTP 路径对应 `422`。

`GET /categories` 是分类 ID 的来源。双册导入现在可以使用目录中的任一有效行测父子组合，导入时所选分类会写入父题和索引分块。工具应沿用用户选择的分类或已绑定题目的分类。子类省略时，查询范围是整个所选父类，包括其子类；选了子类时只查该子类。

| 用户选择 | `exam_category` | `category_parent_id` | `category_child_id` |
|---|---|---|---|
| 判断 / 图形推理 | `xingce` | `judgment` | `figure_reasoning` |
| 言语 / 逻辑填空 | `xingce` | `verbal` | `logical_cloze` |
| 整个言语 | `xingce` | `verbal` | 省略或 `null` |
| 资料 | `xingce` | `data_analysis` | 省略或 `null` |
| 公基常识 | `gk` | `gk` | 省略或 `null` |

`review` 和 `index_preview` 由可信服务端配置，本地联调才需要显式开启。相关开关不进入模型可填写的工具参数。普通调用只返回已索引、已发布的题目，响应包含题面及公开图片。`LOCAL_REVIEW=true` 加 `review=true` 的调试调用可能返回未审核题、答案、解析和解析图地址。当前审核开关按实例生效，独立工具接入时仍需由调用方控制权限。

## 同进程调用示例

可将下面的内部适配函数接到智能体自己的异步工具注册层。`repo`、`providers` 和 `settings` 从应用依赖注入，暴露给模型的参数从 `query` 开始。

```python
import asyncio

from rag_service.categories import resolve_scope
from rag_service.retrieval import retrieve


async def search_questions(
    repo, providers, settings, *, query: str, exam_category: str,
    category_parent_id: str | None = None,
    category_child_id: str | None = None, limit: int = 5,
):
    if not 1 <= len(query) <= 2000 or not query.strip():
        raise ValueError("query must contain 1–2000 characters and cannot be blank")
    if not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")

    scope = resolve_scope(exam_category, category_parent_id, category_child_id)
    timeout = settings.request_timeout
    return await retrieve(
        query.strip(), repo, providers, limit=limit, scope=scope,
        review=False, timeout=timeout,
        deadline=asyncio.get_running_loop().time() + timeout,
        rerank_timeout=settings.rerank_timeout if settings.rerank_enabled else None,
    )
```

独立进程的等价 HTTP 请求如下。开发环境的 API origin 是 `http://127.0.0.1:8000`。

```json
{
  "query": "依次填入画横线部分最恰当的一项",
  "limit": 5,
  "exam_category": "xingce",
  "category_parent_id": "verbal",
  "category_child_id": "logical_cloze"
}
```

## 结果、引用与回退

- `results` 是排好序的父题列表。每条题有 `question_id`，可用 `GET /questions/{question_id}` 获取题目详情。引用时保留 `question_id`、分类和 `source_pages`。题号 `number` 可以展示，定位应使用 `question_id`。RRF `score` 和可选 `rerank_score` 表示排序依据，不能当成答案置信度。
- `scope` 回显显式请求的范围。无显式范围的旧 HTTP 调用沿用公基默认索引，响应可能省略 `scope`。
- `degraded` 可包含 `dense`、`sparse` 或 `rerank`。召回只失败一路时可使用另一路结果。重排失败时按 RRF 排序。两路召回均失败或检索超时对应 HTTP `503`，同进程调用会抛出 `RuntimeError` 或 `TimeoutError`。`results: []` 表示本次未获得符合条件的题，和依赖异常分开处理。
- 图片 URL 相对于后端 API origin。`stem_image_urls` 是题干图，`option_items[].blocks` 包含可独立绑定的选项图，`grouped_option_image_refs[].image_urls` 是题干或选项合成图。读取接口为 `GET /assets/{asset_id}`。需要解释图形时，智能体须按权限将图交给视觉能力处理。当前文本检索只能基于可用文字召回。
- 当前接口提供公开题面检索和本地审核查看。作答后给智能体读取答案与解析，需要另行接入服务端的作答状态授权。普通检索工具保持公开题面模式。

联调时分别验证公基与行测隔离、言语父类与逻辑填空子类的范围、空结果和单路降级。图形推理仍可用于检查图片读取。截图中逻辑填空双册已验证 40 道题、80 个分块，验证使用模拟索引依赖。联调前应确认目标环境已经完成真实导入。未发布样本可由测试调用方在本地审核模式下验证。

如果智能体项目另有语料导入入口，双册申请通过 `POST /imports/paired` 的 multipart 字段 `category_parent_id`、`category_child_id` 传分类。两者同时省略时沿用图形推理的旧默认。后端识别到专项标题与所选分类冲突时返回 `422 category_scope_mismatch`，请调用方重新选择。语料导入契约见 [分类题库和导入方式](classified-question-bank.md)。

实现入口见 [检索服务](../rag_service/retrieval.py)、[分类校验](../rag_service/categories.py) 和 [HTTP 接口契约](frontend-api-contract.md)。可复用的回归用例见 [分类检索测试](../tests/test_classified_retrieval.py) 和 [检索降级测试](../tests/test_service_retrieval.py)。

需要自己接 Milvus、做分块诊断或改排序时，参见 [Milvus 数据库交接](milvus-agent-handoff.md)。
