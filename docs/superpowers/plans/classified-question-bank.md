# 分类题库与双册导入

采用 PRD 第 16 节及已确认的分阶段迁移。单册题解继续调用原切分。双册使用独立的解析与配对策略。公基历史题保留 ID，回填到新集合供显式预览，原默认集合继续服务。

- [x] 双册解析从题册、答案册提取规范题号、章节和来源。对 PDF 文本层与图片坐标可验证的样本做本地处理，歧义记录进入审核。按每题构建题干视图和完整题解视图。
- [x] 分类目录与父题序列化。`exam_category` 使用 `gk`、`xingce`，公基父类 `gk`、子类为空，行测图形推理为 `judgment` / `figure_reasoning`。保留 `options` 旧字段，新增 `option_items`、`stem_image_asset_ids`、`stem_image_urls`、`option_image_refs`。
- [x] `POST /imports/paired` 接收两个 PDF 表单字段 `question_file`、`answer_file`。`GET /categories` 提供分类。分类过滤用于搜索、随机抽题，题目详情返回统一结构。行测使用独立集合，按范围召回并回表复核。
- [x] 更新前端可使用的接口文档。旧公基按新版格式读取，`option_image_refs` 为空。按用户确认，本轮范围为后端、文档及测试。
- [x] 回填公基影子集合与样本验收。记录数量、资源配对、测试结果和回退配置。发布状态不由导入自动升级。
