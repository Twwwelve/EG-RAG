# 多轮工具轨迹 QLoRA 实验

2026-12-01，本轮按用户授权，沿用 `G:/anaconda3/envs/Deep_Learn/python.exe` 与已下载的 Qwen2.5-1.5B-Instruct。训练和推理均在本机进行，无环境新建、依赖安装或权重下载，不加载项目 DeepSeek 配置，不调用在线模型。实验适配器保存在 `runtime/lora-v2`，尚未接替网页 Agent 的模型服务。

## 数据、划分与可核查范围

[v2 数据目录](../lora-data/v2) 保存自编参数化场景、原厂资料的自编摘要与原文链接。原始资料的权利归原权利人，没有分发完整手册。数据不来自私人会话、用户工程或 API 生成记录。

| 集合 | 条数 | 按需求选器件 | 手册与计算冲突 | 工具能力判断 | 隔离的系列与资料 |
| --- | ---: | ---: | ---: | ---: | --- |
| 训练 | 300 | 100 | 100 | 100 | TLV900x、TI I²C 上拉、TLV703x/704x |
| 开发 | 60 | 20 | 20 | 20 | TPS6216x、ADI RC 滤波、ADS111x |
| 独立评测 | 60 | 20 | 20 | 20 | OPAx197、ADI 带载分压、INA219 |

系列和来源 URL 按组划分，三个集合无交集。旧版 42 条样本保持原样；旧版评测资料可以用于本轮开发集，因此本轮最终集使用三个新来源组。不同集合的计算拓扑分别为 I²C、RC 和带载分压。选型与能力判断仍共享任务结构，420 条是参数化样本，只有九个来源组，不能解释为 420 种独立电路任务，也不证明陌生任务模板的泛化。

本轮是工程工具使用专项，协议对三类题都要求先检索，包含能力不足题的资料回读；没有训练日常聊天的免检索路由，也不衡量最少工具调用次数。接入通用聊天前仍需补充免检索、直接说明执行能力缺口等路由样本，并按实际提供的工具清单验收。

选型题为指定器件系列内的供电范围、通道数或固定输出电压初筛；本轮不覆盖跨品类开放选型或完整 BOM 设计。

所有轨迹使用原生 assistant `tool_calls` 和 tool 消息，包含调用 ID、结构化参数、真实返回值、最终五字段决策。构建器实际执行 `search_knowledge → read_evidence`，计算类继续执行 `review_circuit_claim`；共 1,022 次工具调用。每个集合均有失效证据 ID 的恢复示例、缺少决定性输入、可以查资料但不能生成/实测的对照。返回值按固定字段投影，以减少不用于决策的检索元数据；训练与闭环评测使用相同投影。

`scripts/lora_trajectories.py` 在临时目录索引九份公开摘要，逐条回放并比较返回值；数值标签另用独立算式与实际计算器交叉核对。正式 `Knowledge` 与公共工具分发仍是执行实现。实际知识库、会话、工作区和设计输出不会被加载。

例如 `train-conflict-059`：先检索 I²C 模型、读取证据 ID，再传入 `pullup_ohm=4700`、`bus_pf=100`、`tolerance_pct=5`、`rise_limit_ns=300`、`vpull_v=3.3`、`vol_max_v=0.4`、`iol_ma=3` 调用 `review_circuit_claim`。工具按正公差复算出最坏上升时间 `418.14255 ns`，最终五字段判断为 `reject`。理由是违反该题给定的 300 ns 约束，不能仅套用参考图中的典型阻值。缺少电容上界的对照题则保留工具缺输入错误，最终为 `need_info`，不编数值。

资料定位见 [sources.json](../lora-data/v2/sources.json)。带载分压使用下臂与负载并联的直流模型，并补入生产计算核查工具；它不适用于直接推断 ADC 开关采样动态负载。

## 训练约定

只训练助手的每次工具调用和最后回答，系统、用户与工具证据全部掩码。使用 Qwen 原生工具模板，逐段核对前缀，超出长度预算直接报错。训练最长 2,541 token，开发最长 2,260，上限 3,072，未截断最终答案。

NF4 双重量化、BF16、all-linear rank 8 / alpha 16、dropout 0.05、学习率 1e-4、batch 1、累积 4、两轮、种子 42，共 150 个优化步，9,232,384 个可训练参数。开发集每轮计算损失，保存最低开发损失的检查点。这个选点指标是 teacher-forced 损失代理，闭环动作准确率另报；当前没有进行多超参数或多种子搜索。

实际训练用时 2,296.69 s（含准备和保存；Trainer 计算阶段 2,261.94 s），峰值 allocated 3.371 GiB / reserved 4.609 GiB。第 75 步开发损失 0.214621，第 150 步为 0.228182，因此最终回载第 75 步；根目录与该检查点的适配器 SHA-256 已核对相同。第二轮训练损失继续降低，但开发损失更高，未据训练损失选择最终权重。保存的适配器约 37 MB。

内存优化仅在有监督的助手位置计算词表投影和交叉熵，仍使用完整上下文反向传播。启动时在 CPU 小张量上检查该实现与全序列掩码因果损失的数值和梯度等价性；实测损失差为 0、梯度最大绝对差约 7.45e-9。单步试验使用最长四条轨迹，峰值 allocated 3.303 GiB / reserved 4.820 GiB；传统全位置实现曾达到 allocated 6.754 GiB / reserved 12.957 GiB，保留量超过物理显存，可能产生共享内存或分页开销。这两个单步的样本选择不同，耗时不作为严格速度对照。

## 闭环对比与评分

底座与最终选定适配器采用同一系统说明、三个工具定义和九份来源摘要。模型起始只看用户问题，自主决定搜索、回读、计算与结束。没有把该题来源、工具轨迹或标准答案预先放进消息。资料库可含最终集来源，是有资料可检索的跨来源决策评测，答案仅用于运行结束后的评分。

贪心解码，每次最多 512 新 token，最多六次生成、每次最多四个工具调用，上下文 3,072。原生训练调用最长约 289 token，生成预算据此预留，避免把完整参数截断。批大小四，用于并行独立案例。无效调用得到实际工具错误；解析失败、超长与循环预算耗尽保留失败记录，不清洗围栏或纠正字段后补分。

工具调用允许同时包含助手解释文字，与原生模板一致；这些文字随工具调用进入下一轮，不提前当作最终答案。缺失闭合标记、字符串形式的参数或超过调用数限制仍判为无效。

分别报告 JSON 字段合规、动作、型号、数值/单位、严格全对、正确来源回读、计算方法及输入正确，以及端到端验证成功（严格全对且正确来源回读；有数值标签时还须执行正确计算）。数值容差为 0.5%，单位必须一致。中文 reason 必须非空，理由语义尚未自动评分；不能把这个结构化分数当作全文事实准确率。

聚合器另复用首轮 `lora_diagnose.py`，对每题最后一次原始输出做去围栏后的字段诊断，帮助定位格式与动作错误；它不回写预测、不改变严格分数，也不把这些字段计数称为语义准确率。本轮底座是无示例的原生工具协议基线，没有对比 few-shot 提示或约束解码，不能据此声称微调优于所有提示方案。

耗时含加载的总墙钟时间与生成阶段的并发批延迟分开保存；批延迟计入每个并发案例，不代表单请求独占 GPU 延迟。检索与索引使用本地摘要，不能据此推出真实大型知识库的响应时间。

运行期间本机仍有网页服务和离线回归工作，性能数字是本次运行记录，未作为隔离环境中的速度优劣基准。

实测汇总在运行完成后写入 [experiment.json](../lora-data/v2/experiment.json)。原始模型预测、工具返回、训练状态及权重均留在 `runtime`，不上传 GitHub。适配器哈希、数据哈希与聚合指标可公开用于复核。

## 2026-12-01 冻结评测结果

| 独立集指标 | 底座 | 选定适配器 |
| --- | ---: | ---: |
| 字段协议合规 | 0/60 | 59/60 |
| 动作正确（要求协议合规） | 0/60 | 42/60 |
| 严格全对 | 0/60 | 26/60（43.3%） |
| 正确来源回读 | 0/60 | 55/60 |
| 数值及单位正确 | 0/16 | 1/16 |
| 正确计算方法及参数实际执行 | 0/16 | 1/16 |
| 带工具证据全对 | 0/60 | 26/60 |
| 系列内选型 / 计算冲突 / 能力判断全对 | 0/20、0/20、0/20 | 6/20、1/20、19/20 |
| 含加载的评测总用时 | 244.27 s | 783.42 s |
| 并发批生成延迟均值（见上文口径） | 14.42 s | 42.00 s |
| 峰值 allocated 显存 | 1.486 GiB | 2.252 GiB |

当前结果说明接口遵循和工具使用已有改善，工程计算与具体型号选择仍不可靠。这一版保留为本地实验适配器，不接替在线 DeepSeek，也没有将结果解释为通用电路能力。

底座的 49 题原始输出发生解析/调用格式失败，另 11 题字段不合规；移除围栏后，49 题能解析为对象、11 题字段合规、14 题动作字段匹配。这些事后诊断不补计严格分数。适配器有 1 题耗尽迭代预算，另 33 题虽格式合规仍有字段判断错误；格式通过不能替代事实与计算检查。

从实际错误可确定下一轮需要改变数据内容与监督目标，而非只增加 epoch：

1. **计算方法过拟合。** 独立集为带载分压，适配器 19 次核查尝试中有 18 次选择 `i2c_pullup`，仅 1 次选择 `voltage_divider`。训练计算只覆盖 I²C；下轮训练应混合多个公式、条件和反例，按新的器件/来源组留出开发及最终集，避免一个类别只对应一种公式。
2. **模仿了故意失败的动作。** 训练中为展示恢复而插入的 `expired-evidence` 也参与助手损失；最终集出现 10 次同名字面量读取，另有一次读取虚构 ID。下轮把错误调用作为负例或掩码，只监督合法调用和失败后的修正，不再将故意错误动作当作正向模仿目标。
3. **来源读到仍会选错型号。** 例如要求双通道的 `eval-selection-009`，模型回读资料后仍选单通道 OPA197。训练需要增加结构化候选表、逐条件筛选、多个器件族和对称反例，减少只复用通用理由的标签。
4. **调用失败后的解释仍可能编造。** 分压缺负载的 `eval-conflict-005` 被错误解释为高压/设备限制。下轮需要工具错误归因与“缺条件”的对照，理由中的条件和证据另做确定性检查。当前 reason 语义不在自动总分内。

这四点来自冻结集的事后诊断。本轮没有据此继续改权重或改提示再回刷该最终集；后续调优必须重新准备未见过的最终组。

## 在已有环境复现

在项目根目录执行。PowerShell 启动器只给子进程保留基础系统环境、离线 HF 选项和字符编码，不继承 API 凭据变量。已有输出不能被覆盖，重跑时修改输出目录名。

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/lora_trajectories.py verify
.\.venv\Scripts\python.exe -X utf8 -m unittest checks.lora_trajectory_flow checks.lora_data_flow
.\scripts\run_local_lora.ps1 -Arguments 'scripts/train_lora_trajectories.py inspect --model runtime/qwen15b'
.\scripts\run_local_lora.ps1 -Arguments 'scripts/train_lora_trajectories.py train --model runtime/qwen15b --out runtime/lora-v2-reproduction --epochs 2'
.\scripts\run_local_lora.ps1 -Arguments 'scripts/train_lora_trajectories.py evaluate --model runtime/qwen15b --out runtime/lora-data/v2-base-reproduction.jsonl'
.\scripts\run_local_lora.ps1 -Arguments 'scripts/train_lora_trajectories.py evaluate --model runtime/qwen15b --adapter runtime/lora-v2-reproduction --out runtime/lora-data/v2-adapter-reproduction.jsonl'
.\.venv\Scripts\python.exe -X utf8 scripts/lora_trajectory_report.py --baseline runtime/lora-data/v2-base-reproduction.jsonl --adapted runtime/lora-data/v2-adapter-reproduction.jsonl --training runtime/lora-v2-reproduction --out runtime/lora-data/v2-reproduction-report.json
```

输入数据冻结后才启动正式训练；选点不使用最终评测。完整原生工具对话格式与 all-linear 配置分别依据 [Transformers 4.55.4 工具模板说明](https://huggingface.co/docs/transformers/v4.55.4/chat_templating_writing) 和 [PEFT 0.17 量化训练文档](https://huggingface.co/docs/peft/v0.17.0/developer_guides/quantization)。
