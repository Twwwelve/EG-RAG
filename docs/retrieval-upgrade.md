# 向量、混合召回与重排序

当前默认已升级为 adaptive，实际实现与验证见 [工程检索](engineering-retrieval.md)。下文四种策略作为离线参考保留。

安装 `requirements/retrieval.txt` 后，Knowledge.search 支持 bm25、vector、hybrid 和 hybrid_rerank。config.json 的 retrieval_strategy 选择 Agent 使用的策略，缺省仍为 bm25。embedding_model、reranker_model 和 retrieval_candidates 分别选择模型与候选数量，缺省候选数 20。

在项目目录执行 `.\.venv\Scripts\python.exe -m pip install -r requirements/retrieval.txt` 安装依赖，再执行 `.\.venv\Scripts\python.exe scripts/prepare_retrieval_models.py` 准备默认模型。下载可续传，并校验完整模型 SHA-256。本机已完成下载，权重位于 runtime/models。API 设置面板只负责对话模型的三个配置项，检索配置保存在 config.json。

vector 使用多语言 MiniLM 的 384 维向量和精确余弦相似度。向量按模型名与内容关联证据 ID 存入 runtime/vectors.sqlite3，文档变化只计算新增片段，查询只从当前知识索引选择证据，旧向量不会出现在结果中。模型常驻进程缓存，避免每次重复加载。

hybrid 将 BM25 与向量排名以 RRF 合并，常数为 60，不直接相加两种不可比的分数。hybrid_rerank 对融合后的前 20 个候选使用 BGE reranker v2 m3 INT8 交叉编码器重新评分。型号 part、路径和页码约束在召回阶段生效。DeepSeek 的对话 API 与检索模型相互独立。

在 Windows 的 Anaconda 环境中，先读 PDF 可能使 PyMuPDF 提前加载旧版 MSVCP140.dll，随后导入 ONNX 会遇到 `onnxruntime_pybind11_state` 初始化失败。现在本地 PDF、在线手册和表格解析共用 `integrations/onnx_runtime.py` 的加载入口，在首次导入 PyMuPDF 或 FastEmbed 前优先载入 System32 的 C++ 库。多线程初始化共用一把锁。保留原有依赖版本，不替换系统或 Conda 文件。

向量编码器的原生依赖不可用时，自适应检索保留器件与工况过滤、限定文件和页序，使用工程全文索引排序。其他向量策略使用 BM25。只有重排序器不可用时保留混合排名。命中的片段记录 `retrieval.requested_strategy`、`strategy` 和 `fallback`。离线评测检测到降级命中时停止计分。权限错误、数据异常或型号证据不足仍由原流程报告。

如果旧进程已经报过上述 DLL 错误，先等其他任务结束，停止原服务，再从项目目录运行 `.\.venv\Scripts\python.exe -m eg_rag web`。刷新网页，打开原会话点击“恢复执行”。仅刷新浏览器不会清除已载入的 DLL。检查点仍沿用原会话的参数，无需清空对话、重建索引或删除向量缓存。

可用 `.\.venv\Scripts\python.exe -B -X utf8 -m unittest checks.pdf_retrieval_flow` 复核。测试使用临时库、合成 PDF 与模拟聊天，分别在新进程验证两种 PDF 导入顺序，并在有本机 EDA 工具链时复现 1 kHz 改为 500 Hz 后出图中断、恢复及网表和 PCB 验证。

离线评测接口（/api/evaluation/run，compare=true）使用相同的用例、K 和知识库快照，对比四种方法。初次建向量和加载模型放在 warmup_seconds，表格延迟为预热后逐用例平均耗时，包含查询编码与重排序。结果保存全部标注、模型配置和语料哈希。

benchmarks/electronics.json 包含 22 条中英文问题，覆盖型号参数、同系列区别、接口外围、电源与布局。这是根据现有笔记整理的开发评测集，相关章节标注尚未覆盖所有原厂资料中的等价证据，因此 Precision 尤其受标注完整性影响。不能把这组分数当作独立测试集表现或工程正确率。

## 进一步策略选择

- 当前约两千片段，精确向量扫描开销很小，优先改善模型和候选质量。语料显著增大后再引入 HNSW，避免现在增加索引维护成本。
- 型号、封装、版本属于硬约束，应在召回阶段过滤。纯向量相似度可能混淆相邻型号，保留 BM25 通道。
- 高成本重排序只应用于小候选集。可对比候选 10/20/40、按型号缩小范围，以及只对复杂问题重排序。
- MiniLM 是轻量起点，默认模型有短输入截断，长手册片段后半段可能丢失语义。后续可评估更细分块或长上下文 BGE-M3，并独立测内存和延迟。
- 中文问英文手册可增加有型号约束的双语查询改写，但应把改写模型的 token、延迟及额外错误计入端到端评测。
- 图谱和多跳检索适合跨器件关系问题，应在实体、版本和参数结构化之后评估。

依据：[Sentence Transformers 检索与重排序](https://www.sbert.net/examples/sentence_transformer/applications/retrieve_rerank/README.html)、[MiniLM 模型卡](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2)、[BGE-M3](https://huggingface.co/BAAI/bge-m3)、[BGE 重排序模型](https://huggingface.co/BAAI/bge-reranker-v2-m3)。这些文档给出方法和模型能力，具体收益以本地对比为准。
