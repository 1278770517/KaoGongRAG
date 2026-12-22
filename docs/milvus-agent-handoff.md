# Milvus 数据库交接

智能体查整题时可以复用 `retrieve()` 或 `POST /search`。如果要实现分块诊断、召回对比或定制排序，可以在 `Providers` 层接入 Milvus，再沿用现有的分类、父题版本和可见性校验。[智能体题库检索交接](agent-retrieval-handoff.md)

## 连接与集合

后端通过 `MILVUS_URI` 接收连接地址，本机默认 `http://127.0.0.1:19532`。智能体运行在独立主机、容器或沙箱时，`127.0.0.1` 指向它自己的环境。这样的部署可调用可达的后端 API，也可由运行环境配置可达的 Milvus 地址。

| 默认集合 | 配置键 | 用途 |
|---|---|---|
| `kaogong_service_v1` | `MILVUS_COLLECTION` | 旧公基正式读取路径，使用旧 schema。 |
| `kaogong_xingce_v1` | `MILVUS_XINGCE_COLLECTION` | 行测共用集合，按双册导入时选择的父类、子类保存与过滤。 |
| `kaogong_gk_shadow_v1` | `MILVUS_GK_SHADOW_COLLECTION` | 旧公基的新版预览。HTTP 通过本地审核模式加 `index_preview: true` 访问。 |

`kaogong_pilot_5pages_v1` 是历史试点集合。上层工具以服务配置选择业务集合。公基预览已回填，普通查询仍读原公基集合。[服务配置](../rag_service/config.py)

## 字段与索引

三个业务集合的共用字段如下。记录粒度是一个检索分块，同一个 `question_id` 可以对应题干和题解等多个分块。

| 字段 | 类型 | 用途 |
|---|---|---|
| `chunk_id` | `VARCHAR(256)` | 分块主键，由导入策略生成。 |
| `question_id` | `VARCHAR(256)` | 对应 PostgreSQL 父题。 |
| `question_version` | `INT64` | 候选必须与数据库当前父题版本一致。 |
| `status` | `VARCHAR(64)` | Milvus 中的可见性过滤字段，普通查询筛选 `published`。 |
| `retrieval_text` | `VARCHAR(16000)` | 分块文本，启用中文 analyzer，也是 BM25 Function 的输入。 |
| `image_asset_ids` | `JSON` | 图片引用。题目和图片的权威关联由 PostgreSQL 保存。 |
| `dense_vector` | `FLOAT_VECTOR`，默认维度 1024 | 当前默认向量模型为 `text-embedding-v4`，索引为 `AUTOINDEX`，度量为 `COSINE`。 |
| `sparse_vector` | `SPARSE_FLOAT_VECTOR` | Milvus 从 `retrieval_text` 生成。索引为 `SPARSE_INVERTED_INDEX`，度量为 `BM25`。 |

新版集合各有 8 个额外字段。`exam_category`、`category_parent_id`、`category_child_id`、`view_type`、`material_id` 为 `VARCHAR(64)`。`stem_image_asset_ids`、`option_image_refs`、`explanation_image_asset_ids` 为 `JSON`。图形推理分类值为 `xingce / judgment / figure_reasoning`。无子类在 Milvus 中存空字符串，上层分类契约用 `null`。`view_type` 使用 `question` 与 `evidence`。`material_id` 目前可为空字符串。合成图归属和双册来源字段通过父题回查获取。[集合定义](../rag_service/providers.py)

## 自己实现召回时的约定

1. **先确定范围。** 从分类目录或 `resolve_scope()` 获取有效分类。行测选一个父类，可选一个子类。图形推理普通查询的两路过滤都使用以下表达式。选整个「判断」父类时省略子类条件。旧公基集合使用 `status == "published"`，其 schema 中没有分类和 `view_type` 字段。

   ```text
   status == "published" and exam_category == "xingce" and category_parent_id == "judgment" and category_child_id == "figure_reasoning" and view_type == "question"
   ```

   要查逻辑填空，把父类改成 `verbal`，子类改成 `logical_cloze`。只查整个言语父类时省略子类条件，Milvus 会召回该父类下有子类及无子类的记录。仅筛选直接挂在父类上的记录时，才使用 Milvus 的 `category_child_id == ""`。当前 `/search` 中省略子类表示整个父类。

2. **按字段调用。** Dense 使用与入库相同模型和维度生成查询向量，调用 `search(data=[vector], anns_field="dense_vector")`。BM25 把查询原文传给 `search(data=[query], anns_field="sparse_vector")`。两路都携带同一范围和可见性过滤，返回 `question_id` 和 `question_version`。查看单块时可显式请求 `retrieval_text` 供受信的服务端诊断，旧公基分块可能包含题解内容。
3. **批量回表。** `Repository.hydrate()` 按父题 ID 读取数据库，再核验父题分类、索引状态和 Milvus 命中的 `question_version`。图片和题面按 API 的返回白名单输出，解析与解析图按服务端授权读取。索引可能保留旧版本分块，回表校验会过滤这些候选。
4. **按目标排序。** 现有 `retrieve()` 按父题做 RRF，同一道题如果在两路命中不同分块仍能合并排名贡献。需要对片段本身排序时可以评估 PyMilvus 的 `RRFRanker`，它以分块主键融合。改用 Milvus 原生融合时，整题结果仍需折叠到父题，并自行处理查询向量获取失败后的 BM25 回退。现有重排和降级行为见 [检索服务运行说明](retrieval-service.md)。

## 复用边界与同事需要补的部分

| 要实现的能力 | 可复用的后端 | 智能体侧工作 |
|---|---|---|
| 整题工具调用 | `retrieve()` 或 `/search` | 工具 schema、会话范围、结果条数、引用格式、空结果和降级提示。 |
| 单路检索或召回诊断 | `Providers.dense()`、`Providers.sparse()` | 决定何时使用单路。需要逐 chunk 来源或原始分数时在受信后端实现诊断适配，现有方法主要返回父题标识和版本。 |
| 按已知题目作答或讲解 | PostgreSQL 父题及图片访问逻辑 | 作答状态、会话归属与证据授权。Milvus 得分仅用于选候选，答案以当前父题记录为准。 |
| 图形理解或图搜图 | 原图资产与图形分类字段 | 在授权后读取图片并交给视觉模型。当前 dense 和 BM25 适用于文本，图像向量需要独立的模型、字段和检索方案。 |
| 新语料入库或替换 embedding 模型 | 现有导入、索引任务和影子回填流程 | 双册提交时使用 `/categories` 中的父子 ID。题目与分块分类保持一致，后端路由到共用行测集合。模型变更用新的集合代次重新索引，核验后再切换。 |

自定义工具的最小验收包括公基与行测互相隔离、父类与子类过滤、旧版本候选被过滤、Dense 失败时 BM25 保持原范围，以及普通响应不泄露题解。覆盖规则见 [分类检索测试](../tests/test_classified_retrieval.py) 和 [检索测试](../tests/test_service_retrieval.py)。
