<div align="center">

# EG-RAG

**面向电子电路的本地 Agent，支持器件选型、设计复算和 KiCad 工程交付**

Obsidian 知识库 · 手册核验 · 多轮对话与任务 · KiCad · ngspice

[快速部署](#快速部署) · [使用方法](#使用方法) · [文档导航](#文档导航) · [项目维护](docs/maintenance.md)

</div>

---

## 可以做什么

从功能开始提问，例如“测直流负载电流如何选分流电阻和监测芯片？”或“慢边沿输入怎样用施密特触发器整形？”。公共笔记覆盖电源、放大、比较、采样、定时、数字整形和接口。可按型号查询 ADS1115、INA219、NE555、TL431 等器件，也可按需读取原厂手册与参考电路。[云端资料入口](docs/cloud-sources.md)

| 能力 | 说明 |
| --- | --- |
| 器件资料检索 | Markdown / PDF 索引，中文关键词检索，按型号过滤并定位原文 |
| 需求选型与复算 | 按功能检索电源、模拟前端、滤波和接口资料，核对原文、假设及计算结果 |
| 多轮问答 | LangGraph + SQLite 检查点，支持历史、恢复和证据引用 |
| 本地网页界面 | 会话、项目文件夹、引用预览、任务模式及质量监控 |
| 云端资料 | 读取公开网页与文字 PDF，提取正文并缓存 |
| 组合电路设计 | 按信号顺序组合分压、一阶 RC 低通和同相放大或跟随，考虑级间负载，自动选取标准阻容值 |
| 电路设计与出图 | 同相放大器、固定输出 LDO、I²C 温度外设和可配置温度采集板。生成 KiCad 原理图、双层 PCB，核对网表、ERC 和 DRC |
| [板外接口核验](docs/electrical-interfaces.md) | 对支持的拓扑核对多负载标称供电、电流预算、ADC 输入范围与 I²C 电平和时序。超限或必要条件不明时暂缓交付 |
| [多器件同板规划](docs/multi-device.md) | 组合稳压、放大、采样和测温，生成一份共板网表和双层 PCB。发现地址冲突或总线上拉不合适时，重新接线、选值、布线和核验 |
| [候选选型和嘉立创出图](docs/catalog-and-lceda.md) | 专业版在规划前查询嘉立创器件库、立创商城和原厂手册，核对 KiCad 符号及封装后按请求扩展器件。当前动态接入覆盖部分 TI 五脚单运放和固定输出 LDO。模型通过 Circuit IR 分配器件、引脚和电源域，按原理图与 PCB 实际网表核验。保留标准版原理图 JSON 及原有多候选比较。 |
| 已有工程编辑 | 导入层级原理图和 PCB，跨会话修改器件值、移动封装、修改指定网络或用过孔跨层重新布线，比较前后网表 |
| 简化电路仿真 | 按需用 ngspice 核对信号链总增益与截止频率、输出电容短时压降或 I²C 上升时间 |
| 目标任务 | 规划、执行、核验和修正，检查实际交付文件和工程版本，缺少必要条件时等待补充 |

### 哪些电路可以直接生成

| 电路 | 已接入的器件 | 可以指定的主要条件 |
| --- | --- | --- |
| [多器件采集板](docs/multi-device.md) | 自动发现兼容的固定稳压器和 ADC，已有运放和温度传感器 | 明确同板功能、输入供电、模拟范围、增益、I²C 速率与总电容。可加最低 ADC 位数和选型优先级 |
| [模拟信号链](docs/signal-chain.md) | MCP6001R 和 0603 阻容 | 给出单电源、输入和输出电压范围、可选的一阶低通截止频率，自动选级序和阻容。也可按指定顺序组合 2–3 段 |
| 低频同相放大器 | MCP6001R | 供电、输入上下限、增益 2 / 3 / 11 倍 |
| 固定输出线性稳压器 | TLV75533PDBVR | 输入 3.6–5.5 V，输出固定 3.3 V，负载与功耗须满足模板约束 |
| I²C 温度外设 | TMP102AIDRLR | 供电、速率、总线电容，地址固定 0x48 |
| 可配置温度采集板 | TMP117AIDRVR | 供电、速率、地址、ALERT、阈值及板框，可单独生成原理图 |

新建工程支持表中列出的组合与专用模板。[已有工程编辑](docs/kicad-project-editing.md)可处理其他器件，受位号、页结构和布线规则限制。器件问答和选型覆盖面更广。ERC / DRC 检查工程规则，简化仿真只验证指定的等效电路，实物性能仍需单独验证。

知识包安装、器件手册来源和本机检索结果见 [电路知识与核查](docs/circuit-knowledge.md)。

在聊天或任务中试试“生成一块 PCB，供电 5 V，把 0.4～2.4 V 的信号映射到 0.6～3.6 V，一阶低通截止频率 1 kHz，同时仿真”。只看计算时把“生成一块 PCB”改为“只给方案”，去掉“同时仿真”。

[器件库与拓扑规划进度](docs/topology-planning.md)包含首版约束和验证方法。单路 ADC 已接入同板规划，多运放、多个独立稳压输出仍在规划中。查看磁盘占用和新验证工程的保留方式，见[存储维护](docs/maintenance.md)。

## 快速部署

### 1. 安装基础环境

推荐 Python 3.12；最低 Python 3.11，SQLite 需支持 FTS5。以下命令在项目根目录的 PowerShell 中执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
# 仅首次部署复制；已有 config.json 时保留原文件
Copy-Item config.example.json config.json
New-Item -ItemType Directory -Force vault | Out-Null
```

已有环境可直接使用 `.venv`，无需重新创建。Linux / macOS 可使用 `python3 -m venv .venv`，并将下文解释器路径换成 `.venv/bin/python`；EDA 工具链仍需单独适配。

### 2. 配置知识库与模型

`config.example.json` 是无密钥模板，`config.json` 是本机私有配置。相对路径以配置文件所在目录为基准。

| 配置 | 用途 |
| --- | --- |
| `vault` | Obsidian 知识库目录，默认 `vault` |
| `database` | 本地检索索引，默认 `runtime/knowledge.sqlite3` |
| `conversation_database` | 会话与检查点，默认 `runtime/conversations.sqlite3` |
| `model` | 填写服务商账户实际可用的模型名称 |
| `api_key_env` | 从哪个环境变量读取密钥，模板指定 `DEEPSEEK_API_KEY` |

本地索引和检索无需模型密钥。需要对话时，由你在本机设置模板指定的环境变量，或在网页设置中填写密钥。环境变量优先于配置文件；本项目不会自动加载 `.env`。不要把真实密钥放入文档、提交或截图。

### 3. 建立索引并启动

```powershell
.\.venv\Scripts\python.exe -m eg_rag install-circuit-notes
.\.venv\Scripts\python.exe -m eg_rag web
```

打开 **http://127.0.0.1:8765**。默认只监听本机；这是本地部署入口，未提供公网鉴权部署方案。端口冲突时使用 `web --port 8766`，停止服务按 `Ctrl+C`。

### 可选能力

| 需求 | 安装 / 准备 |
| --- | --- |
| 本地 PDF 提取 | `python -m pip install -r requirements/pdf.txt`（使用项目虚拟环境） |
| 向量、混合检索与重排序 | [检索升级](docs/retrieval-upgrade.md)；依赖 `requirements/retrieval.txt` |
| 原理图生成 | 独立 `.venv-eda`、`requirements/eda.txt` 与 KiCad，见 [M0 部署](docs/m0-tmp117.md) |
| 简化电路仿真 | Windows x64，使用项目内 KiCad 的 `tools/kicad/10.0/bin/ngspice.dll`，见 [模型与限制](docs/topology-designs.md#简化电路仿真) |
| PCB 布线 | KiCad 10.0.8、Freerouting 2.6.0，见 [PCB 工具链](docs/tmp117-pcb.md) |

EDA 工具二进制不随源码同步。新电脑需按专项文档准备 `tools/kicad/10.0` 和 `tools/freerouting/2.6.0`；普通知识问答无需安装它们。

## 使用方法

### 网页对话

1. 打开左下角设置，配置 API 基础地址、账户可用模型和密钥。
2. 新建会话，输入如“12 V 输入、3.3 V 输出、0.5 A 负载，该选哪种降压方案？”。
3. 生成工程后，在右侧预览原理图、PCB 和关键文件。要修改已有工程，先为项目绑定文件夹。
4. 长任务可使用“任务模式”填写目标和验收条件，并查看生成文件及核验报告。

可直接发送以下请求。

- “生成一块 PCB，供电 5 V，输入 0.4 到 2.4 V，先分压到一半，再 RC 低通，截止频率 1 kHz，最后同相放大 3 倍，同时仿真。”
- “生成 5 V 转 3.3 V 的 LDO 电路板，负载 50 mA，同时仿真输出电容短时压降。”
- “只仿真同相放大器，供电 5 V，输入 0.2 V 到 1 V，增益 3 倍。”
- “导入 boards/power.kicad_sch 为 KiCad 工程稳压板，运行 ERC 和 DRC。”在同项目的新会话可以继续说“续做 KiCad 工程稳压板，把 C2 改成 4.7 uF，再检查前后网表、ERC 和 DRC。”

会话历史、模型上下文及工具结果可能发送给所配置的模型服务。密钥设置仅由使用者在本机操作。

### 命令行

```powershell
.\.venv\Scripts\python.exe -m eg_rag --help
.\.venv\Scripts\python.exe -m eg_rag search "INA219 分流电阻" --part INA219
.\.venv\Scripts\python.exe -m eg_rag search "慢边沿 施密特触发器"
.\.venv\Scripts\python.exe -m eg_rag chat --session my-board
.\.venv\Scripts\python.exe -m eg_rag history --session my-board
.\.venv\Scripts\python.exe -m eg_rag resume --session my-board
```

`chat` 中用 `/history` 查看历史，`/resume` 恢复，`/exit` 退出。再次使用同一会话 ID 可接续对话。指定其他配置时，把 `--config 路径` 放在子命令之前。

### 添加资料

知识库资料不随源码上传。在 Obsidian 中打开或创建 `vault/`，将自己的器件笔记保存到 `器件/`，文字 PDF 放入 `资料/`。运行 `index` 更新索引，搜索也会增量同步。扫描版 PDF 需先 OCR 或人工整理；引脚与关键参数仍需核对原厂资料。

## 项目结构

```text
EG-RAG/
├── eg_rag/
│   ├── api/         # 命令行、HTTP、后台作业与结果返回
│   ├── agent/       # 对话、LangGraph 路由、长任务和验收
│   ├── tools/       # 工具注册、知识检索、电路核验和工程文件操作
│   ├── memory/      # 会话检查点、设计条件、任务与工作区状态
│   ├── integrations/ # LLM、原厂资料、Obsidian、ONNX、KiCad 适配
│   ├── config/      # 默认配置路径、配置加载和模型配置校验
│   ├── design/      # KiCad 工程生成、编辑和交付
│   ├── monitoring/  # 运行指标、质量复核、告警和检索评测
│   └── web/         # 浏览器界面的静态文件
├── knowledge-pack/  # 公开电路笔记与原厂资料清单
├── designs/         # 设计样例输入与已锁定的器件规则
├── docs/            # 使用、部署、评测报告与维护文档
├── scripts/         # 本地启动、构建、评测和维护脚本
├── tests/           # 单元测试与 CLI 回归
├── checks/          # 跨模块流程和工具链验证
│   └── cases/       # 随仓库提交的题集与验收判据
├── tools/           # KiCad 与布线工具链的版本清单和本地安装位置
├── requirements/   # PDF、云端资料、检索和 EDA 的依赖清单
├── requirements.txt    # 默认 Python 安装入口
└── config.example.json # 本机配置模板
```

本机运行还会用到 `config.json`、`.venv/` 和 `.venv-eda/`。个人知识库存放在 `vault/`，工作区和生成工程分别在 `workspaces/` 与 `artifacts/`，索引、检查点和日志在 `runtime/`，本地评测数据可放在 `benchmarks/`。这些内容保存在本机。

CLI 从 `__main__.py` 进入 `api/cli.py`。网页请求经过 `api/web.py` 和 `api/service.py`。两者都由 `agent/conversation.py` 启动或恢复对话。LangGraph 在 `agent/conversation_graph.py` 中调度检索、模型调用、工具和答复核验，检查点由 `memory/conversations.py` 写入。网页任务模式由 `agent/task_agent.py` 管理规划、验收和重试，每轮复用同一套对话执行链。

`tools/registry.py` 提供模型可见的工具及分发入口。具体操作由检索、电路核验、工程文件和 KiCad 设计模块执行。迁移说明及旧 Python 导入入口见 [维护文档](docs/maintenance.md#源码分层与迁移)。

## 文档导航

| 主题 | 文档 |
| --- | --- |
| 日常使用 | [Agent 使用说明](docs/using-agent.md) · [会话与配置](docs/agent-usage.md) · [网页界面](docs/web-interface.md) |
| 任务与监控 | [任务模式](docs/task-mode.md) · [Harness](docs/agent-harness.md) · [质量监控](docs/online-quality.md) |
| 独立工程评测 | [固定题集、评分方法与 DeepSeek 基线](docs/engineering-benchmark.md) · [条件更新、复算与 P0 复测](docs/engineering-worksheet.md) |
| 知识与资料 | [云端资料](docs/cloud-sources.md) · [检索升级](docs/retrieval-upgrade.md) |
| 设计建议核验 | [候选参数复算、本轮引用与 DeepSeek 实测](docs/verified-design-advice.md) |
| 电路设计与仿真 | [组合信号链](docs/signal-chain.md) · [电路模板与 ngspice](docs/topology-designs.md) · [导入、编辑与局部布线](docs/kicad-project-editing.md) |
| TMP117 专用工具 | [固定样例](docs/m0-tmp117.md) · [参数设计](docs/tmp117-design.md) · [PCB](docs/tmp117-pcb.md) |
| 开发维护 | [缓存、验证与 GitHub 同步](docs/maintenance.md) |
| 项目审查 | [问题清单与修复结果](docs/project-audit.md) · [逐文件范围](docs/audit-inventory.md) |

## 开发验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m unittest discover -s checks -p '*_flow.py' -v
```

专项 EDA 检查需要独立工具环境；真实模型验证会产生 API 请求，应由使用者单独执行。维护整理不加载私有配置或调用真实模型。

README 的信息组织参考了 [Local Deep Researcher](https://github.com/langchain-ai/local-deep-researcher) 的项目介绍、Quickstart 与配置说明形式；功能与命令以本项目源码为准。
### 目录外的原厂资料

工程对话可以在本地笔记和静态来源目录缺少证据时调用 `search_manufacturer`。给出完整产品型号时，工具查 TI 和 Analog Devices 的产品页；给出电路需求时，工具按拓扑从 TI 模拟电路目录找参考设计。随后由 `read_url` 读取正文，核对型号、页码和工作条件。产品页命名、订货后缀和厂商覆盖会影响命中率。发现资料与支持自动生成该器件的 KiCad 工程是两项独立能力。
