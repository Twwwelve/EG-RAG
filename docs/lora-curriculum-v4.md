# V4：冻结底座、扩充覆盖与确定性核查

沿用现有Deep_Learn Conda、Qwen2.5-1.5B-Instruct和NF4 QLoRA，不创建环境、不下载权重、不读取DeepSeek私有配置，不替换网页模型。整套实验完成才生成 `lora-data/v4/experiment.json`，没有该文件就表示尚未完成。

## 依据与执行链

- [PEFT QLoRA](https://huggingface.co/docs/peft/developer_guides/lora)：冻结原始权重，在attention和MLP线性层添加LoRA。入口断言所有可训练参数都属于LoRA，记录实际参数量和占比。
- [APIGen](https://arxiv.org/abs/2406.18518)和[ToolACE](https://arxiv.org/abs/2409.00920)：借鉴格式、执行和语义分层核验。这里使用自编规则与解析式，没有调用在线教师、复现其多Agent生成系统或导入其测试答案。
- [LoRA Without Regret](https://thinkingmachines.ai/blog/lora/)：分开比较rank与数据规模，用开发集选择配置，不把文献的最佳参数直接套用到本模型。

`scripts/lora_curriculum.py`负责数据、隔离索引、回放和指标；`scripts/train_lora_trajectories.py`保留V2/V3并增加V4、rank、分层子集参数；`scripts/run_lora_curriculum.py`串行调度本机GPU实验与聚合。适配器、原始预测、日志和检查点留在runtime。

生产链仍为聊天入口 → LangGraph → tools → circuit_review.review_claim。新生产契约ENGINEERING_REVIEW_TOOL增加两个可选参数，原REVIEW_TOOL保留给冻结V2/V3：

- requirements：模型仅传需求，限值从已引用原文的唯一一行 `候选JSON：[...]` 读取。逐项检查闭区间，未知填null。已知条件排除全部候选则reject，否则缺条件/多个候选则need_info，唯一候选才candidate。必须提供表内所有字段，不能另传自己改写的限值。普通PDF需先核验、整理为结构化笔记，不能直接假定有候选JSON。
- numeric_claim：提供结果字段、换算后的参考值、匹配单位和容差，确定性返回comparison.action。相对容差以实际计算值绝对值为基准。数值正确不代表被核查说法成立。

工具保证比较算法，不自动保证自然语言需求提取、证据整理或公式适用条件正确；不改写模型最终答复来提高分数。

## 数据

训练1080条，三类各360；开发与最终各120条，三类各40。能力训练180可读/180缺执行器，两个评测集均20/20。错误证据读取仅作恢复上下文，loss_weight=0；成功调用和最终答案参与监督。

| 集合 | 选型资料组 |
| --- | --- |
| 训练 | TLV900x、OPAx197、OPAx333、TLV906x、OPAx991、TLV755P、TPS7A20、ADS1115 |
| 开发 | OPAx192、TPS7A21、ADS1015 |
| 最终 | OPAx196、TPS7A02、ADS1119 |

新器件参数以2026-12-02查询的TI官方产品页为依据，来源保存在sources.json；摘要和候选表是项目整理，不是手册逐字引用。运放仅筛电源/精确通道数；ADC仅筛共用供电、四路单端输入和标称位数；LDO仅作系列级输入/电流筛选，不是具体输出订货号，不保证压差、热耗散和稳定性。

五种计算为I²C上拉、RC低通、带载分压、同相增益、理想CCM Buck。补充不同表达、kΩ/μF换算、边界和越界、缺条件与越界并存、参考值容差判断，以及资料读取/真实执行的对照。数值标签来自独立表达式，再与真实生产计算函数比对。

当前三集合按系列和URL隔离，最终来源不复用V2/V3 URL。已经检查过的V3最终原理材料转作开发用途，新最终原理背景为TI SLVA704A、TPS54331手册和MIT 6.071J课程；公式笔记明确是项目自编推导，不声称背景页面逐字包含公式。数据只进入临时隔离索引，不写用户vault。

1080条仍来自有限场景模板和参数变体，不是1080个独立知识点。各集合语言模板分开，但共享任务结构、工具和五类公式；部分运放/LDO架构相关。来源隔离不等于新物理规律、全新工具或开放设计泛化。

## 实验协议

1. 冻结文件哈希、逐条工具回放，检查错误动作掩码和V2/V3兼容。
2. 同一分层256条、1 epoch、lr=1e-4、alpha=2r，对比rank8/16/32；每次从原始底座加载。
3. 用同一60条开发子集闭环推理，按严格核验正确数、结构化正确数、开发损失选择rank。每次内部按开发损失选检查点。
4. 所选rank从原始底座重新训练完整1080条、1 epoch。数据规模比较同轮数，非同token数或同算力；不能将收益完全归因于独立样本数量。
5. 旧V3、所选256条适配器、1080条适配器，在同一新120题、V4提示/资料/工具、greedy、6144上下文、768单次生成、6轮、batch4下比较。最终集不选rank、不重写样本。

rank仅在小子集选择，不保证扩充后的最优rank；仅seed42，不宣称统计显著性。旧V3不熟悉新工具时也如实显示，组合收益不能全归于微调数据。

报告包括结构化全对、数值单位、来源、正确公式与输入、确定性裁决调用、严格全链路正确、类别、失败调用、耗时和显存。数值正确但action错误仍失败；需求提取与题设不一致也失败。理由自然语言语义不自动评分，批生成时延不是单用户延迟。

## 运行

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/lora_curriculum.py verify
.\.venv\Scripts\python.exe -X utf8 -m unittest checks.lora_curriculum_flow checks.lora_engineering_flow checks.lora_trajectory_flow
.\scripts\run_local_lora.ps1 -Arguments 'scripts/train_lora_trajectories.py inspect --dataset-version v4 --model runtime/qwen15b --max-length 6144'
.\scripts\run_local_lora.ps1 -Arguments 'scripts/run_lora_curriculum.py'
```

首次用build构建，已有冻结文件时不允许覆盖。运行器跳过已完成且数据哈希匹配的阶段；不完整输出会报错，须检查日志后选择新的运行目录。旧产物、用户资料和工程保留。

正式运行使用runtime/lora-v4-offline。一次未完成的沙箱预跑存于runtime/lora-v4-suite，未纳入指标。正式训练每个优化步骤释放空闲CUDA缓存，降低8GB显存的缓存压力；底座和监督方法不变。数值容差边界仅吸收浮点舍入级误差，不放宽器件硬限值。

rank8完成后发现峰值reserved仍高，后续V4训练在导入torch前设置进程级garbage_collection_threshold:0.75，主动回收空闲缓存，并记录allocator和inactive split峰值。依据为[PyTorch 2.5.1内存管理说明](https://github.com/pytorch/pytorch/blob/v2.5.1/docs/source/notes/cuda.rst)。未设置文档建议仅作为OOM最后手段的max_split_size_mb。该调整不改变监督与冻结方式，但不同阶段的运行耗时和缓存峰值不作为纯rank性能对照；推理评测协议保持一致。

rank16结束后继续核对[2.5.1 native allocator源码](https://github.com/pytorch/pytorch/blob/v2.5.1/c10/cuda/CUDACachingAllocator.cpp)，发现GC分支要求set_fraction标志，仅设置环境参数尚不足。后续训练显式set_per_process_memory_fraction(0.9)，同时限制缓存总量并激活GC；实际参数记录在run.json。rank8/16较早的运行不回写为已启用该限制，也不据此宣称内存策略的因果速度收益。

评测元数据中的dataset_train_partition_rows仅表示评测所用V4数据包的训练分区大小，不是被评估适配器的训练样本数。旧开发日志曾使用含糊的train_rows字段，公开汇总会规范化该名称；真实训练规模来自各training/run.json。此修正不改变任何预测、分数、数据或权重。

实验实际结果和验证记录待完成后补充。
