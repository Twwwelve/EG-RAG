# 云端电子电路资料

工程对话可调用 `find_cloud_sources` 按型号或功能查询仓库维护的原厂链接目录，再由 `read_url` 读取网页或 PDF。前者返回资料标题和地址，后者生成可回读的正文证据。目录搜索范围限于清单条目；用户也可以直接发送清单外的公开资料链接。

2026-12-06 使用隔离索引实测，查询 INA219 找到 TI 原厂 PDF，按 `shunt voltage` 返回 PDF 页序 20、12，并成功按证据 ID 回读正文。另在项目默认知识库使用公开配置增量索引，得到 71 份资料、2511 个片段，其中标题或路径含 TMP117 的有 3 份、133 个片段。词法检索“分流电阻 直流负载 电流检测”“定时器 单稳态 脉宽”“低速模拟采样 模数转换器”分别首位命中 INA219、NE555、ADS1115。这些是检索结果，本轮未调用真实模型评估最终答复。

| 资料库 | 适用问题 | 当前使用方式 |
| --- | --- | --- |
| [TI 模拟电路库](https://www.ti.com/en-us/design-development/analog-circuits)与[参考设计库](https://www.ti.com/reference-designs/index.html) | 从放大、滤波、电源等功能找到电路与设计依据 | 引用具体设计说明或原厂 PDF；交互式目录用于找入口 |
| [ADI Circuits from the Lab 示例 CN0398](https://www.analog.com/en/resources/reference-designs/circuits-from-the-lab/cn0398.html) | 查传感器前端、ADC、基准和调理电路怎样协作 | 该设计的电路说明 PDF 已加入目录。网页还提供原理图、BOM 和布局等下载资源 |
| [DigiKey Product Information V4](https://developer.digikey.com/products/product-information-v4/productsearch/productdetails?prod=true) | 跨厂商查料号、参数与数据手册链接 | 可作为后续选型接口，须配置 DigiKey OAuth；本项目本次未接入账户 |
| [Nexar / Octopart Supply](https://support.nexar.com/support/solutions/articles/101000470421-working-with-octopart-s-supply-data) | 跨厂商搜索零件与供应信息 | 可作为后续 GraphQL 数据源，须配置 Nexar 应用凭据及相应权限 |

## 直接读取网页和 PDF

安装解析依赖，然后读取链接。fetch 不调用模型 API，不需要 API Key。

```powershell
python -m pip install -r requirements/cloud.txt
python -m eg_rag fetch "https://www.ti.com/lit/ds/symlink/ina219.pdf" --query "shunt voltage" --limit 3
python -m eg_rag fetch "https://www.analog.com/media/en/reference-design-documentation/reference-designs/cn0398.pdf" --page 2
python -m eg_rag fetch "https://developer.analog.com/docs/system-level/university/courses/tutorials/" --query "amplifier"
```

## 批量导入电子电路资料

仓库的[原厂资料清单](../knowledge-pack/cloud-sources.json)覆盖温度传感器、运放、定时器、ADC、电流检测、电压基准、Buck/Boost、LDO、数字逻辑和模拟参考设计。

`sync-sources` 优先读取 `--manifest` 指定的文件，其次读取配置文件旁的 `cloud-sources.json`，缺省时使用仓库内置清单。

```powershell
python -m eg_rag sync-sources
python -m eg_rag sources
python -m eg_rag search "运放 噪声" --limit 3
python -m eg_rag search "input bias current" --limit 3
```

`sync-sources` 从清单读取正文，逐条报告成功、缓存命中或失败；有失败时退出码为 1，但已成功的资料仍可使用。再次运行会复用成功缓存并重试失败项。可用 `--limit 5` 先导入前 5 项，用 `--manifest 路径` 指定其他 JSON 清单。清单每项填写 `url` 和可选的中文关键词 `title`，无需写摘要。

NXP 文档站的 UM10204 链接在本次实际下载中返回 404，清单使用 NXP 官方社区公开的 Rev. 7.0 附件。引用时核对原件版本。

## Agent 按链接读取并引用

Agent 已增加 `read_url(url, query, page, limit, refresh)` 工具。配置模型 API Key 后可直接提问：

```powershell
python -m eg_rag ask "读取 https://www.ti.com/lit/ds/symlink/tmp117.pdf ，说明去耦要求，引用原文链接和 PDF 页码。"
python -m eg_rag ask "运放输入偏置电流如何影响精度？检索英文原文 input bias current 并给出来源。"
```

每次读取自动索引整份可提取文字，工具只返回有限片段。`--query` 在该文档中检索，`--page` 指定从 1 开始的 PDF 页序；网页行号对应提取正文快照。英文原文建议用英文技术词检索。清单中文关键词会进入标题索引，帮助定位相关文档；它们不能代替正文技术证据。

云端证据返回 `source_url`（请求地址）、`url`（实际地址）、`fetched_at`、`document_hash`、`page`/`line` 和提取警告。模型引用 `[证据ID]` 并附原文链接，返回的 evidence 可供核对。模型生成的引用正确性仍需审阅。

## 缓存和更新

缓存存于配置的 SQLite 数据库（默认 `runtime/knowledge.sqlite3`），不保存原始 PDF 文件。普通 index/search 不联网，也不会删除云端索引。缓存没有自动过期机制；需要检查新版时使用 `fetch URL --refresh` 或 `sync-sources --refresh`。刷新失败保留上次成功快照，错误会明确报告。

原始标题保存在 `document_title`，清单标题用于补充中文检索词。更新正文后证据 ID 会变化，应重新检索；查询记录保留当时返回的证据文本与哈希，便于复核。

可定位的规格表按文档哈希缓存参数行、单位、限值及工况。使用现有刷新命令可为旧云端快照建立表格证据。同一 PDF 哈希和解析版本的参数行有稳定证据 ID。[结构化手册与评测](structured-datasheet-evaluation.md)

## 当前范围

只读取公开 HTTPS 默认端口链接；拒绝内网、回环、保留地址和带账号密码的 URL，每次重定向都会重新检查目标，连接固定到已检查的 IP。单份响应最大 20 MiB、PDF 最多 1000 页、正文最多 300 万字符；超时和失败会作为工具错误返回。

不会登录网盘或执行网页 JavaScript，不会自动爬取网页的所有链接。网页正文保留链接目标，Agent 可以继续读取其中的文档。需要登录或交互验证的资料，应后续接入具备授权的连接器。

扫描 PDF 需要 OCR。当前会报告无文字页，其他有文字页仍可索引。有明确列头和可定位工况的数字规格表可生成结构化证据。电路图、曲线及无法定位列或脚注的表格需对照原件。

## 验证

```powershell
python -m unittest discover -s tests -v
```

云端测试覆盖 HTML/PDF 提取、按页读取、来源元数据、缓存和刷新、刷新失败保留旧证据、批量失败隔离、非法 URL、重定向目标、响应大小限制、工具参数和 Agent 工具循环。CLI 端到端测试使用本机模拟模型服务；不调用付费模型。
