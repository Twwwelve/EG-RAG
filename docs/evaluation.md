# 离线检索评测与运行指标参考

当前测试中台已改为真实运行质量监控，见 [线上质量监控](online-quality.md)。本文的标注检索评测保留为开发接口，不在中台运行。

中台按运行记录查看检索片段、候选计算和引用核验。

侧栏“测试中台”记录更新后的 Agent 运行。普通问答由模型直接处理，具体器件事实要求通过工具检索并引用。工具选择由模型根据提示完成，仍需要评测其行为。

## 当前检索实现

- Markdown 按标题分段，PDF 按页提取文字，分段后以约 1800 字符的行窗口切片，相邻窗口重叠两行。单行过长时不会硬截断。
- 英文和型号转小写按字母、数字、下划线分词，中文连续文本切成双字词，查询最多取 80 个去重词。
- SQLite FTS5 用 OR 合并查询词，BM25 排序，标题权重 3、正文权重 1，默认返回前 5 个片段。工具允许 1–20 个。
- part 是型号精确词约束。例如 LM358 不匹配 LM358B。read_evidence 可读取证据，read_url 可提取网页或 PDF，并在导入的全文文字中检索。
- 支持多语言向量召回、BM25 与向量的 RRF 融合，以及 BGE 交叉编码器重排序。当前本机默认使用 hybrid；模型也可将中文问题改写为英文技术词，在一轮中多次调用工具。实现、配置与局限见 [检索升级说明](retrieval-upgrade.md)。尚未实现知识图谱检索或经校准的分数阈值。

## 真实运行指标

数据保存于 config.json 所在目录的 runtime/observability.sqlite3，由运行日志回调写入。历史更新前的运行没有补造用量。连接测试不计入 Agent 运行统计。

| 指标 | 定义与范围 |
|---|---|
| 输入、输出、总 Token | 累计每次模型请求 API 返回的 usage，包括一轮中的多次调用和再次发送的历史、工具结果 |
| 推理 Token | completion_tokens_details.reasoning_tokens，是输出子项 |
| 缓存命中 Token | prompt_tokens_details.cached_tokens，兼容 prompt_cache_hit_tokens，是输入子项 |
| Usage 覆盖率 | 返回有效 usage 的模型调用数 / 模型调用总数，缺失数据不当作零用量 |
| 运行成功率 | 已完成运行数 / 已结束运行数，执行中不进入分母 |
| 工具成功率 | 未返回 error 的工具调用数 / 工具调用数 |
| 检索空结果率 | search_knowledge 返回空列表次数 / 该工具调用次数，检索错误单独计入工具失败 |
| 引用 ID 有效率 | 回答中能在本轮证据及来源上下文找到的唯一引用 ID / 唯一引用 ID 总数，仅检查 24 位十六进制引用 |
| P50/P95 延迟 | 每次已结束运行的总耗时，包含 API、检索与本地处理，按最近秩百分位计算 |

没有适用样本时显示 —。Token 缺失、失败调用或重试前没有返回 usage 的请求可能带来未计入的用量，因此这里不能替代账单。推理、缓存子项不能再次加到总 Token。引用 ID 存在也不能证明其支持对应结论。

用量字段依据 [DeepSeek Chat Completions API](https://api-docs.deepseek.com/api/create-chat-completion/) 与 [缓存说明](https://api-docs.deepseek.com/guides/kv_cache/)。

## 标注检索评测

此模块单独评测检索器，不调用对话 API、不产生 LLM Token，也不对生成答案做正确性裁判。向量与重排序使用本地模型推理。先人工核对相关片段，再添加用例。项目提供 22 条中英文开发用例，并非独立审阅的正式基准；标注没有穷尽原厂资料中的等价证据。

```json
[
  {
    "query": "TMP117 去耦电容",
    "part": "TMP117",
    "relevant": [
      {"path": "器件/TMP117.md", "contains": "0.1"}
    ]
  }
]
```

path 使用知识库内精确相对路径，contains 对文字做不区分大小写的包含匹配，可用 heading 进一步限定标题。所有符合标注的片段组成相关片段集合，重叠标注去重。任意标注未匹配当前库时，评测报错，避免漏失标注被默默排除。

Precision@K 为返回的相关片段数 / K，不足 K 个结果的位置按不相关处理。Recall@K 为返回的相关片段数 / 全库标注相关片段数。Hit Rate 是至少命中一条相关片段的用例比例。MRR@K 是首条相关片段排名倒数，未命中为零。nDCG@K 使用二元相关度和 log2(rank+1) 折损，与理想排序比较。报告对各用例取平均，定义参考 [Stanford 信息检索课程](https://cs276.stanford.edu/19handouts/lecture8-evaluation-6per.pdf)。

自定义评测集保存在 runtime/evaluation-cases.json，未自定义时读取 benchmarks/electronics.json。离线评测接口可用同一批问题对比四种策略。结果同时保留完整标注、K、知识库文件哈希摘要、逐条命中与排序；对比结果还记录模型配置与预热耗时。结果在统计数据库中持久化，离线结果在评测数据库中保留；线上中台导出最近运行与选中问答详情。

建议后续人工建立覆盖不同器件、封装、中文问英文手册、跨页参数和无答案问题的用例。当前模块要求至少一个相关片段，不能用它测无答案拒答与路由准确率。Agent 的端到端回答正确率、数值条件核验和引用内容支持度需要另外标注与评审，尚未自动实现。

## 执行链与检查

web/CLI → run_query → LangGraph 准备本轮 → 模型选择回答或工具 → 工具循环 → 检查点与运行日志。运行日志将非敏感用量摘要写入 Monitor，HTTP 接口和 monitor.js 展示统计。离线评测模块独立调用同一 Knowledge.search，保留现有检索与恢复接口。

关键文件为 conversation_graph.py、integrations/llm.py、memory/runs.py、observability.py、evaluation.py 和 web/monitor.js。旧的 retrieve 节点名称保留，以兼容待恢复检查点，其行为已改为准备消息，不再自动搜索全部问题。

回归入口为 `.\.venv\Scripts\python.exe -m unittest discover -s tests` 与 `.\.venv\Scripts\python.exe -m unittest discover -s checks -p '*_flow.py'`。路由、统计和标注公式的专项检查位于 checks/observability_flow.py，使用隔离资料和替代模型。

测试中台自动展示实际运行的异常和用量，无需人工审批。专项题集和对照实验的报告存放在各自批次目录，独立统计。

运行详情的“模型与工具耗时”按生成、工具后续答、结论核验、手册核验和后台复评分列输入、输出及回执覆盖。缺失回执显示未知。后台模型复评沿用 online_review_enabled 开关，开启后告警、核验异常和证据冲突直接进入复评；其余记录按 online_review_sample_rate 稳定抽样，未指定时为 10%。重复片段只在同一次模型请求中用 ID 指回已提供的相同正文。
