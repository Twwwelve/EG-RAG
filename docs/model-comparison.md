# DeepSeek API 与本地 Qwen＋LoRA 对照

入口为`scripts/compare_agent_models.py`；复用V4隔离知识库、ToolSession、生产计算核查工具和确定性评分。本地推理沿用`scripts/train_lora_trajectories.py evaluate`。不切换网页聊天模型，不重新训练，不写用户vault。API测试需要本轮明确授权，默认不会因启动网页自动运行。

## 固定条件

- 同一V4评测120题，每类40题：条件选型、冲突计算、工具能力。该集已用于LoRA开发后的评测，本轮属于回归对照，不能称为新独立留出集。
- 同一SYSTEM、工具JSON schema、隔离资料、搜索/读取/核查实现；每题独立会话，最多6轮、每轮4次工具调用。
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

API已完成题按ID恢复；中断中的请求可能已计费但未保存，恢复不能保证账单去重。本地沿用原评测器，只写partial快照，不自动恢复未完成推理。协议或冻结数据改变则拒绝合并。

发布时检查两侧120个题号相同、本地协议与适配器路径匹配，重新从原始预测评分；结果写入同一`runtime/observability.sqlite3`的evaluations，以model_comparison范围与线上run_reviews分开。中台“模型对照”展示最新结果；更新前已启动的服务器需正常重启才能加载新增接口。其余在线监控继续原有职责，评测不会调用在线LLM裁判或写入线上通过率。

公开汇总为`benchmarks/model-comparison-v4.json`。原始预测、日志和权重仅保存在runtime，不提交。本轮结果完成后补充于下方。
