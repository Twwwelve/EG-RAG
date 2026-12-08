# EG Agent 的运行闭环与异常改进

本次从测试中台的原始记录定位问题，而不是把所有告警都视为检索错误。修改前 20 次运行有 34 条告警：7 条评审异常、3 条引用异常、3 条延迟告警、9 条 Token 告警、12 条质量告警。执行成功率为 100%，说明“请求完成”与“回答正确”是不同指标。历史分数保留；没有通过修改阈值或删除记录提高分数。

## 借鉴依据

- [DeepSeek Harness Architecture](https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/master/docs/architecture.md)：模型、工具和会话记录职责独立，通过请求前、工具前后和结束事件接入行为。
- [System Prompt Assembly](https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/master/docs/subsystems/system-prompt.md)：运行信息与静态规则分别组装。EG Agent 每轮传入实际配置模型名称，不让助手猜测身份；通用功能介绍只做简短概括。
- [Compaction](https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/master/docs/subsystems/compaction.md)：整理历史工具结果时保留调用与结果的配对关系。EG Agent 保留 SQLite 原始会话，仅为模型请求生成历史摘录，保留最近的设计参数，去除重复证据正文；超过单片段长度会明确标注截断。
- [DeepSeek JSON Output](https://api-docs.deepseek.com/guides/json_mode/)：规划、验收和后台评审使用 JSON 输出模式；格式异常保留诊断和输出片段，缺失用量不伪造。

这次是在现有 Python / LangGraph 上实现相应的运行控制，没有安装或迁移到 DeepSeek Harness / Cordis。

## 已接入的控制

1. **意图与身份**：当前模型名称从配置和同名环境变量读取，环境变量覆盖配置；不向模型提供 API Key。普通介绍不展开 TMP117 参数、封装和工程限制。
2. **上下文投影**：`harness.request_context` 在请求前去重证据、整理长历史，并记录版本、字符数及请求投影哈希。旧历史摘录不是完整语义摘要，早期细节仍可能需要补充或重新读取；当前轮的工具配对和协议字段保留。
3. **引用核验**：结束前对答复引用的历史 ID 重新读取当前证据；已失效的引用最多触发一轮自动修正，不把无效引用静默删掉来保留无依据结论。
4. **工具防空转**：同一轮内相同工具、相同参数连续失败两次后，后续相同调用返回调整建议，不重复执行操作。失败设计也计入工具失败，不能因为没有抛异常而视为成功。
5. **评审证据**：后台评审同时获得引用原文、来源元数据和实际 CAD 工具结果快照。普通问题不要求器件证据；工具核验不能被误当成必须来自手册的事实。评审不合规摘录标为不确定并触发告警，不能算通过。
6. **目标闭环**：`agent/task_agent.py` 负责目标、规划、执行、验收、反馈与下一轮；`memory/tasks.py` 保存任务状态，实际对话仍使用 LangGraph 检查点。任务支持暂停、继续、反馈、取消和软限额。没有进展或重复失败会等待处理，不宣称完成。

目标模式、右侧生成文件预览的操作见 [任务模式](task-mode.md)。模型评审是估计值；ERC/DRC 只覆盖已启用规则，不能证明实物功能、测温精度或制造可行性。

## 验证

`checks/harness_flow.py` 覆盖历史摘录不改原始状态、当前工具配对、旧引用恢复、未知引用修正、真实配置身份、工具证据评审、JSON 输出和重复失败保护。`checks/task_mode_flow.py` 覆盖多轮反馈、限额继续、暂停、取消竞争、服务恢复与拒绝纯文字冒充 CAD 完成。

异常基线和本地回放结果分别保存在 `runtime/harness-baseline.json`、`runtime/harness-context-replay.json`。字符减少仅表示模型输入精简，不能等同于 Token、延迟或准确率的固定提升。原始运行与旧评审尝试未删除；用户明确授权重评的那条记录展示新版评审，旧尝试仍保存在 `review_attempts`，其他记录不批量改分。

本次对“你是什么模型，介绍一下功能”的新会话实测为143字、1886 Tokens，原异常样本为3269 Tokens；这是单次样本，不是统一性能保证。授权的历史 CAD 样本重评完成，并仍保留缺乏来源和不合规摘录的告警。第一次新版重评暴露了输出上限被推理占满的问题；现已记录 finish_reason、给结构化请求保留10000 Tokens总预算并限制最终字段长度，推理仍开启。验收详情见 `runtime/harness-live-validation.json`。
