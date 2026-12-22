# 分类题库和导入方式

## 导入

题目、答案和解析在同一本 PDF 时，选择「单册题解」，使用 `/imports/pdf` 解析后调用 `/imports/markdown` 入库。单册沿用原有切分策略。

题目和答案解析各有一本 PDF 时，选择「双册配对」。`POST /imports/paired` 的 multipart 表单包含 `question_file`、`answer_file`、`category_parent_id`、可选的 `category_child_id` 与 `retry_failed`。从 `GET /categories` 的 `xingce` 目录读取选项。选择一个父类后展示它的子类，允许只选父类。逻辑填空传 `category_parent_id=verbal`、`category_child_id=logical_cloze`，资料分析传 `category_parent_id=data_analysis` 并省略子类。

旧客户端同时省略两个分类字段时仍按「判断 / 图形推理」处理。非法父子组合返回 `422 invalid_category_scope`。若识别到专项标题与所选分类冲突，会返回 `422`，`detail` 以 `category_scope_mismatch` 开头。前端可提示重新选择。题目与索引分块使用同一分类，响应中的 `status`、`parents`、`chunks`、`assets` 和 `issues` 可用于展示导入结果。导入保留原有审核流程。

双册解析依赖可提取的文本层与可识别的题号、选项和解析版式。图形推理与逻辑填空已有样本验证。其他版式的配对歧义通过 `issues` 返回。

## 分类和图片

`GET /categories` 返回前端可选的考试域和父子分类。行测检索需传 `exam_category=xingce` 及 `category_parent_id`，可加 `category_child_id`。例如调用 `/search` 时提交 JSON：

```json
{"query":"对称图形","exam_category":"xingce","category_parent_id":"judgment","category_child_id":"figure_reasoning","review":true}
```

公基常识使用 `exam_category=gk` 和 `category_parent_id=gk`，子类为空。默认搜索仍使用现有公基索引。`/questions/random` 也支持分类。审核样本仍需后端启用 `LOCAL_REVIEW=true`，请求中传 `review=true`。

前端优先展示 `stem_image_urls` 和 `option_items[].blocks`。`option_image_refs` 保存能够确认到选项的图片关联。公基常识旧数据的该字段为 `[]`。合成图采用 `grouped_option_image_refs` 并保留整张图。位置不明确时，题目进入审核。历史响应的 `options` 和 `image_urls` 仍供已有调用方读取。

## 公基影子回填

本机 Milvus 使用 `http://127.0.0.1:19532`。服务从 `MILVUS_URI` 读取覆盖值。原公基集合 `kaogong_service_v1` 继续承担默认查询，公基预览集合默认为 `kaogong_gk_shadow_v1`，行测集合默认为 `kaogong_xingce_v1`。

从项目根目录运行 `.venv/Scripts/python.exe -m rag_service.backfill_gk`。脚本读取 PostgreSQL 当前父题和当前版本的任务分块，写入 `MILVUS_GK_SHADOW_COLLECTION`。运行后对照父题数、分块数以及相同查询在预览和旧索引中的表现。预览通过审核模式下的 `index_preview: true` 请求公基搜索。默认请求仍读 `MILVUS_COLLECTION`，因此可继续用旧数据联调。

如果预览集合未完成回填，可修复后重跑。脚本按同一 chunk ID 写入，核对默认切换前还需要处理回填期间的增量以及已变更的父题版本。

本地验收已回填 116 道公基父题的 288 个当前版本分块。图形推理样本配对 30 道题，写入 60 个分块和 36 条图片关联。25 道题的合成图保留为整图并待审核。已验证旧公基查询、公基预览、行测分类查询、随机抽题、审核详情及 PNG 读取。
