# DeepSeek API 与本地 Qwen＋LoRA 对照

最新六题结果见[公式工具修订后的 DeepSeek 与无适配器底座对照](formula-protocol-evaluation.md)，原六题运行见[逐轮实测与错因](circuit-trace-evaluation.md)。下文为历史 V4 回归实验。

入口为`scripts/compare_agent_models.py`；复用V4隔离知识库、ToolSession、生产计算核查工具和确定性评分。本地推理沿用`scripts/train_lora_trajectories.py evaluate`。不切换网页聊天模型，不重新训练，不写用户vault。API测试需要本轮明确授权，默认不会因启动网页自动运行。

## 固定条件

- 同一V4评测120题，每类40题：条件选型、冲突计算、工具能力。该集已用于LoRA开发后的评测，本轮属于回归对照，不能称为新独立留出集。
- 同一SYSTEM、工具JSON schema、隔离资料、搜索/读取/核查实现；每题独立会话，最多6轮、每轮4次工具调用。
- 资料源、分块和检索器一致；模型自主选择查询，实际命中片段可以不同，该差异计入全链路成绩。本轮不是预先强制填入相同证据的单轮问答。
- 可见上下文统一按Qwen tokenizer检查，输入加2048预留不得超过8192；两边每轮输出上限2048。DeepSeek使用原生工具协议，本地使用Qwen原生聊天模板。
- DeepSeek保持thinking enabled、High，温度0；Qwen greedy。Qwen没有对应推理强度开关。DeepSeek原生tokenization和保留的推理上下文与Qwen不同，不能声称内部计算预算完全相同。
- API并发4，本地GPU batch4；不会为答错或预算不足的题单独放宽条件，也不自动修复答案。
- 本地LoRA专门训练过该工具契约和同类模板，DeepSeek未针对本项目训练。这个对照衡量限定工程流程适配程度，不是两个模型的通用能力排名。

## 指标

答案正确检查action、型号、数值和单位。严格全链路分数进一步检查目标来源回读、计算方法与完整输入、适用时的确定性选型/参考值裁决调用。理由的自然语言语义不评分。每项显示分子和分母，计算输入正确率仅以35道数值题为分母。

工具成功率为未返回error的执行数/执行数；这不代表参数语义正确或电路设计通过。API原生调用格式/预算失败另列，不混入已执行工具计数。执行错误恢复后的正确答案仍保留失败调用记录。

DeepSeek用API响应usage累计输入、输出、总量和可用的reasoning_tokens。本地用attention mask统计实际输入、生成序列到首个EOS（包含EOS）统计输出，排除批次padding。缺少API用量显示null，不补造零；不同tokenizer的token不等价，也不直接折算费用。API内部重试且未返回usage的请求用量可能不全，实际账单为准。

本地整批wall_seconds包含模型加载、索引和调度；API整批wall包含隔离索引、请求与调度，不含配置/tokenizer加载，分两次12+108题运行时累计两次wall。API单题seconds含模型和工具，本地seconds是所参与GPU批次生成延迟累计，未含加载和工具；中台明确标记本地批处理范围。P50/P95按最近秩法统计，仅作各自运行描述，不当作相同服务条件下的单用户速度排名。

## 运行与查看

仅在已获真实API测试授权时执行第二条命令，配置经现有Configuration加载器读取；不输出配置、请求头或密钥。

```powershell
.\scripts\run_local_lora.ps1 -Arguments 'scripts/train_lora_trajectories.py evaluate --dataset-version v4 --model runtime/qwen15b --adapter runtime/lora-v4-offline/expanded --out runtime/model-comparison-v1/qwen.jsonl --max-length 8192 --new-tokens 2048 --turns 6 --batch-size 4 --collect-usage'
.\scripts\run_local_lora.ps1 -Arguments 'scripts/compare_agent_models.py api --allow-api --limit 12'
.\scripts\run_local_lora.ps1 -Arguments 'scripts/compare_agent_models.py api --allow-api'
.\scripts\run_local_lora.ps1 -Arguments 'scripts/compare_agent_models.py publish'
```

API已完成题按ID恢复；中断中的请求可能已计费但未保存，恢复不能保证账单去重。本地评测每批原子写入partial快照；需恢复时增加`--resume-evaluation`，只接受与预存协议一致的完整顺序批次，拒绝缺token记录或改变协议。协议或冻结数据改变则拒绝合并。

本轮执行主机连接中断，旧进程在64题后退出。64题快照已另存`qwen.disconnected-64.jsonl`，核对冻结资料与模型/适配器SHA256后按原命令参数建立恢复清单，再继续56题。原评测器当时尚未预写本地协议，清单明确标记为中断后接纳旧快照，并非声称事前已有该清单。本轮不补造完整墙钟耗时，wall_seconds为null；改报各完成GPU批次生成时间之和（同批各题共享时间取最大值再求和），完整120题token按实际计数累加。elapsed_s仅表示恢复段进程耗时。

发布时检查两侧120个题号相同、本地协议与适配器路径匹配，重新从原始预测评分；结果写入同一`runtime/observability.sqlite3`的evaluations，以model_comparison范围与线上run_reviews分开。中台“模型对照”展示最新结果；更新前已启动的服务器需正常重启才能加载新增接口。其余在线监控继续原有职责，评测不会调用在线LLM裁判或写入线上通过率。

公开汇总为[`lora-data/v4/model-comparison.json`](../lora-data/v4/model-comparison.json)。本机benchmarks目录按既有约定保持私有，不强制纳入Git。原始预测、日志和权重仅保存在runtime，不提交。

验证：38项隔离Python回归通过，覆盖兼容传输、原生推理字段保留、未知用量、百分位、精确token、恢复协议/题号/计数与HTTP中台读回。DOM异步与对照渲染检查通过（含未知墙钟显示）；隔离Edge桌面、平板、手机流程通过。Windows上Edge退出后仍可能锁住临时profile，检查器核验临时目录边界后保留被锁目录，不让清理错误遮盖布局断言。另有执行主机连接中断，已在上述恢复记录中明确。

## 实际结果

2026-12-03（北京时间）完成。API实际返回模型名为`deepseek-flash`，本地为现有Qwen2.5-1.5B-Instruct NF4底座＋V4 rank16 LoRA；两边各120题，无模型裁判参与评分。

| 指标 | DeepSeek API（High） | Qwen＋LoRA |
| --- | ---: | ---: |
| 答案字段正确 | 112/120（93.33%） | 118/120（98.33%） |
| 严格全链路正确 | 72/120（60%） | 118/120（98.33%） |
| 数值及单位正确 | 33/35 | 33/35 |
| 正确计算输入 | 34/35 | 33/35 |
| 工具成功 | 358/375（95.47%） | 315/315（100%） |
| 正确目标来源回读 | 76/120 | 120/120 |
| 选型 / 冲突 / 能力，各40题 | 39 / 36 / 37 | 40 / 38 / 40 |
| 上下文预算未完成 | 5 | 0 |
| 输入token | 1,286,127 | 822,770 |
| 输出token | 133,599 | 39,197 |
| 总token | 1,419,726 | 861,967 |
| 输出内推理token | 65,071 | 未单独定义 |
| P50 / P95，秒 | 6.343 / 11.781，单题端到端 | 61.407 / 162.734，参与批次生成累计 |
| 可核实耗时 | 整批墙钟213.781秒 | GPU批生成合计2098.331秒，完整墙钟未知 |

DeepSeek共399次成功返回的模型请求，全部提供输入、输出、总量和推理用量字段，未观察到API重试。GPU生成合计取每个4题批次的最大累计生成时间求和，避免把共享批次时间重复相加；约34分58秒，不能当成完整本地墙钟，也不与API整批墙钟求精确速度倍率。恢复段含加载与索引的进程耗时为534.94秒，仅是后56题所在进程。

本地更稳定地遵循训练过的回读与工具契约，但计算输入分数没有超过DeepSeek。token来自不同tokenizer，DeepSeek额外输出推理文本，两者数目不等价，不据此直接比较金额或通用效率。该对照不能证明本地模型全面优于DeepSeek，也尚未覆盖完整网页Agent全部工具、长期记忆、开放电路设计或实物验证。

## 失分解释与评分局限

DeepSeek的17次工具错误中，候选JSON摘录不完整、摘录不匹配、需求字段缺失各4次，其余为缺计算输入或无效灌电流。严格分数要求目标来源回读，检索已含证据但未执行指定回读也会失分，因此72/120不是其通用知识准确率。

DeepSeek答案字段8题失分包含：5题触发共同上下文限额；1题正确reject但额外填写本应为null的value/unit；1题把只读资料核查理解成需要补充设计条件；另1题为评分口径差异：`v4-eval-conflict-0035`缺iol_ma，但已知上升沿约304.2 ns超过300 ns，模型据此reject有工程依据，冻结标签却按完整计算器输入契约要求need_info。保留原始分数，不在看到结果后改标签；后续新基准应区分“已知约束足以否定”和“所有约束都可签核”。不能把这8题都称为明确的物理错误。

本地两题为真实输入错误，保持与上一轮相同：`conflict-0020`将1.8 kΩ抄成18044.8 Ω；`conflict-0021`将0.161822 μF转成16.1822 nF（应161.822）。计算器按错误输入正确运算，工具执行成功率100%仍不能保证工程结论正确。

所有公开分数均从两份完整原始预测重算；两边120个唯一题号一致，冻结资料与工具协议哈希一致，保留的前64题未更改。本机中台evaluations已写入这份对照，线上run质量统计未混入这些样本。正常重启旧版Agent服务后，打开测试中台的“模型对照”查看与导出。
