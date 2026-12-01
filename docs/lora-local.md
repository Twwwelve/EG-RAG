# 在本机准备工程决策数据和训练适配器

原始试验之后的诊断与改进提示对照见 [微调优化方案](lora-improvement.md)。

已有环境的第二轮多轮训练与闭环评测入口见 [工具轨迹实验](lora-trajectories.md)。该轮直接复用现有 Conda 和权重；下面的安装、下载命令保留为首轮准备记录，复跑第二轮无需重复执行。

## 首批数据

[训练集](../lora-data/train.jsonl) 有 24 条，[独立评测集](../lora-data/eval.jsonl) 有 18 条。器件选型、手册与计算冲突、工具能力判断每类各有 8 条训练和 6 条评测。所有问题、条件和简答均为这批数据自编。模型输入使用[八份带定位信息的公开来源摘要](../lora-data/sources.json)。原厂手册权利归原权利人；仓库只分发自编文字及原文链接。

| 分组 | 器件系列及手册 | 电路计算资料 |
| --- | --- | --- |
| 训练 | TLV900x、TLV703x/TLV704x（同一手册合并分组） | TI SLVA689A、ADI MT-032 |
| 独立评测 | TPS6216x、ADS111x | TI SLVA477C、ADI 一阶 RC 滤波资料 |

划分单位是器件族和原始文档，同一厂商可以出现在两边。没有物理器件型号的算例按拓扑分组。准备脚本校验系列、来源 URL、题目与 ID 的交集，并导出仅含系统说明与用户输入的盲评集。模型可以看见该题的资料摘要。测量的是有证据时的判断能力。首批采用单轮结构化决策，需要扩充工具调用轨迹才能验证多轮自主执行。

每题有判定动作、候选型号、数值及单位、中文理由。自动评分要求动作和型号准确；数值按指定单位，允许 0.5% 相对误差。缺字段、非法 JSON、虚构数值或错误单位计错，缺预测或重复提交 ID 拒绝计分。理由必须填写，其语义正确性尚未自动计分。13 个有数值标签的样本用独立算式或项目计算函数逐条复核。

## 复现离线基线

在项目根目录的 PowerShell 中执行。这三条命令使用现有 Python，无需 GPU 或模型。

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/lora_data.py prepare
.\.venv\Scripts\python.exe -X utf8 scripts/lora_data.py baseline
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s checks -p lora_data_flow.py -v
```

规则基线对用户问题做 BM25 检索，复用最相似训练题的答案，再对照留出标签计分。另用项目的真实 SQLite 检索在全部八份摘要上测来源召回。两条基线都只用问题做查询，冻结结果含逐题判定、召回排名和三个输入文件的 SHA-256。[机器可读结果](../lora-data/baseline.json)

| 独立评测指标 | 实测结果 |
| --- | ---: |
| 来源首条命中 / 前三命中 | 15/18、18/18 |
| 判定动作正确 | 9/18 |
| 所有结构化字段正确 | 4/18 |
| 选型 / 冲突 / 工具能力分项全对 | 1/6、0/6、3/6 |
| 数值和单位正确 | 0/6 |

这次观察能说明复用相似答案容易带入旧型号或旧数值。三类各 6 道评测题，每道题影响分项约 17 个百分点。后续挑超参数时，从扩充后的训练资料按族再留开发集，冻结这 18 题用于比较。

## 本机资源和试训规模

检查时 Windows 识别到 RTX 4060 Laptop GPU（8188 MiB，空闲 7435 MiB），系统可见内存 13.7 GiB、可用约 1.9 GiB。G 盘可用约 43.8 GiB，C 盘约 13.8 GiB。当前已复用 Deep_Learn Conda 中的 PyTorch 2.5.1+cu121，并补齐微调依赖。基于这些读数，建议先试 1.5B 中文指令模型的 4 位 QLoRA，开始前关闭占用内存的应用，把环境、下载缓存和权重放在 G 盘。显存峰值与吞吐量需用一个实际优化步测得。

下列命令已在现有 Conda 环境完成底座评测、单步检查、完整试训及复测。模型固定为 Qwen2.5-1.5B-Instruct，快照约 3.1 GB。评测与训练使用相同快照、NF4 和聊天模板。[模型快照](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct/tree/989aa7980e4cf806f80c7fef2b1adb7bc71aa306) · [PEFT 量化训练](https://huggingface.co/docs/peft/developer_guides/quantization)

### 1. 使用现有 Conda 环境和权重

```powershell
$py = 'G:\anaconda3\envs\Deep_Learn\python.exe'
$env:HF_HOME = Join-Path $PWD 'runtime\hf-cache'
& $py -m pip install --no-cache-dir transformers==4.55.4 peft==0.17.1 bitsandbytes==0.48.2 accelerate==1.10.1 huggingface_hub==0.34.4
& $py -c "import torch; print(torch.cuda.is_available(), torch.version.cuda)"
& $py -c "from huggingface_hub import snapshot_download; snapshot_download('Qwen/Qwen2.5-1.5B-Instruct', revision='989aa7980e4cf806f80c7fef2b1adb7bc71aa306', local_dir='runtime/qwen15b', token=False)"
```

现有 Deep_Learn 的 PyTorch 2.5.1+cu121 已确认 CUDA 返回 True。安装训练库会将 huggingface_hub 调整为 0.34.4，匹配 Transformers 4.55.4 的依赖范围。[PyTorch CUDA 安装包](https://pytorch.org/get-started/previous-versions/) · [bitsandbytes 平台支持](https://huggingface.co/docs/bitsandbytes/v0.48.2/en/installation)

### 2. 先测底座

```powershell
& $py -X utf8 scripts/lora_local.py evaluate --model runtime/qwen15b --out runtime/lora-data/base.jsonl
& $py -X utf8 scripts/lora_data.py score --predictions runtime/lora-data/base.jsonl
```

评测器逐题生成并保留原始文本。使用贪心解码，最多生成 160 token；判分器在预测结束后单独加载答案。

### 3. 测一个优化步，再训练并复测

```powershell
& $py -X utf8 scripts/lora_local.py train --model runtime/qwen15b --max-steps 1 --out runtime/lora-smoke
& $py -X utf8 scripts/lora_local.py train --model runtime/qwen15b --out runtime/lora-pilot
& $py -X utf8 scripts/lora_local.py evaluate --model runtime/qwen15b --adapter runtime/lora-pilot --out runtime/lora-data/adapter.jsonl
& $py -X utf8 scripts/lora_data.py score --predictions runtime/lora-data/adapter.jsonl
```

默认序列上限 512，单卡 batch 1、累积 4 次，rank 8、alpha 16，目标层为 Q 和 V 投影，学习率 1e-4，固定种子 42。完整试训用 24 条样本跑一个 epoch，共 6 个优化步。损失只覆盖助手回答；超长样本会标出长度。比较同一题底座和适配器的判定、型号、数值和单位，并回读理由是否与原文相符。首批结果适合检验工程流程，正式评估还应加入更多独立器件族和真实工具轨迹。


## 2026-11-30 本机实际运行结果

用户授权实测后，使用现有 Deep_Learn Conda。安装的新增依赖为 Transformers 4.55.4、PEFT 0.17.1、bitsandbytes 0.48.2、Accelerate 1.10.1；huggingface_hub 从 1.17.0 调整为 0.34.4。Qwen 主权重通过备用公开地址下载，并与指定 Hugging Face 快照元数据给出的 SHA-256 一致。[资源、评分和文件哈希记录](../lora-data/local-run.json)

实际评测命令在上述 evaluate 后额外指定 `--max-length 768 --new-tokens 256`，底座和适配器一致。训练仍使用 512 token 上限，最长训练样本为 311 token。

| 实测阶段 | 含模型加载的总耗时 | 峰值 allocated / reserved 显存 |
| --- | ---: | ---: |
| 底座 18 题 | 120.02 s | 1.438 / 1.488 GiB |
| 单优化步检查 | 19.23 s | 2.550 / 2.869 GiB |
| 24 条样本，1 epoch、6 步 | 26.97 s | 2.550 / 2.873 GiB |
| 适配器 18 题 | 138.20 s | 1.438 / 1.490 GiB |

完整训练的优化计算约 11.64 s，平均训练损失 1.485。适配器权重约 4.37 MB，保存在 `runtime/lora-pilot/adapter_model.safetensors`。原始预测、评分和测量文件位于 `runtime/lora-data/`。在本次短上下文和模型规模下，8 GiB 显卡能完成训练。

底座和适配器的严格结构化通过数均为 0/18。输出普遍带 JSON 代码围栏，数值字段还出现嵌套对象或不符合空值要求。回读也可见实质选型错误，例如将可调的 TPS62160 判成固定输出版本。本次单 epoch 试训未测到合约符合度提升，原有留出集与判分要求保持冻结。后续扩充训练中的完整 JSON 示例、缺证判断和可回放工具轨迹，并从新增训练族中留开发集用于调参，再比较模型表现。
