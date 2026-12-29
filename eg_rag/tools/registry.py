"""Tool schemas exposed to the model by the Agent."""
from .circuit_review import ENGINEERING_REVIEW_TOOL as REVIEW_TOOL

KNOWLEDGE_TOOLS = [
    {"type": "function", "function": {
        "name": "search_knowledge", "description": "检索电路原理、模块、设计计算与器件资料。无指定型号时用功能和条件检索，part 留空；明确单型号时传 part。返回证据 ID、来源和正文。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "part": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20}
        }, "required": ["query"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "read_evidence", "description": "通过证据 ID 读取索引中的完整证据片段。",
        "parameters": {"type": "object", "properties": {
            "chunk_id": {"type": "string"}
        }, "required": ["chunk_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "read_url", "description": "读取公开 HTTPS 网页或 PDF 并自动建立全文文字索引。首次返回有限片段，可用 query 检索全文或 page 读取 PDF 页序。保留来源 URL、抓取日期和警告；refresh 可重新抓取。",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"}, "query": {"type": "string"},
            "page": {"type": "integer", "minimum": 1},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            "refresh": {"type": "boolean"}
        }, "required": ["url"], "additionalProperties": False}}}
]

PROJECT_TOOLS = [
    {"type": "function", "function": {
        "name": "list_project_files", "description": "列出当前项目操作文件夹中的文件，path 为相对路径。",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "read_project_file", "description": "读取当前项目内 UTF-8 文本文件，返回内容和 SHA256，path 为相对路径。",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                       "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "write_project_file", "description": "按用户任务在绑定项目中创建或修改 UTF-8 文本文件。修改已有文件时先读取，提供其 SHA256。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}, "expected_sha256": {"type": "string"}},
            "required": ["path", "content"], "additionalProperties": False}}},
]

KICAD_PROJECT_TOOLS = [
    {"type": "function", "function": {
        "name": "import_kicad_project",
        "description": "在用户要求导入时，从绑定文件夹读取同目录同名的原理图和 PCB，按 name 登记，并运行基线 ERC/DRC。path 是 .kicad_sch 相对路径。返回可跨会话沿用的工程修订。",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "path": {"type": "string"}},
                       "required": ["name", "path"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "inspect_kicad_project",
        "description": "按名称查看当前修订、层级页、位号与标注。提供 sheet 路径可查看该页导线 UUID、坐标和网表。有 wire_next_offset 时用 wire_offset 查看后续导线。query 可过滤位号、标注、导线 UUID 或网名。",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "query": {"type": "string"},
            "sheet": {"type": "string"}, "wire_offset": {"type": "integer", "minimum": 0}},
                       "required": ["name"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "edit_kicad_project",
        "description": "按当前 revision 修改已导入工程副本，以网表差异、ERC、DRC 验收。set_value 同步器件值；replace_text 改已导入页或 pcb 的唯一标注；move_footprint 改封装绝对坐标。reconnect_wire 指定页 file、wire_id、端点 end=0或1、新坐标 x_mm/y_mm、预期迁移 pin、from_net、to_net。每个受影响网络需附 reroute_net，提供实际网名、首选 layer=F.Cu或B.Cu、width_mm。双层板跨层须同时提供通孔外径 via_diameter_mm 和钻孔 via_drill_mm。空列表只重跑校验。禁止放宽规则以过检。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "revision": {"type": "string"},
            "operations": {"type": "array", "maxItems": 30, "items": {
                "type": "object", "properties": {"op": {"type": "string"}, "ref": {"type": "string"},
                    "value": {"type": "string"}, "file": {"type": "string"}, "old": {"type": "string"},
                    "text": {"type": "string"}, "x_mm": {"type": "number"}, "y_mm": {"type": "number"},
                    "wire_id": {"type": "string"}, "end": {"type": "integer", "enum": [0, 1]},
                    "pin": {"type": "string"}, "from_net": {"type": "string"}, "to_net": {"type": "string"},
                    "net": {"type": "string"}, "layer": {"type": "string", "enum": ["F.Cu", "B.Cu"]},
                    "width_mm": {"type": "number"}, "via_diameter_mm": {"type": "number"},
                    "via_drill_mm": {"type": "number"}},
                "required": ["op"], "additionalProperties": False}}},
            "required": ["name", "revision", "operations"], "additionalProperties": False}}},
]

KICAD_PROJECT_NAMES = {tool['function']['name'] for tool in KICAD_PROJECT_TOOLS}

DESIGN_TOOLS = [{"type":"function","function":{
    "name":"build_tmp117_schematic",
    "description":"依据知识库已核验器件规则设计 TMP117AIDRVR 电路，计算上拉、地址接线与 ALERT 外围/主机初始化配置，实际生成原理图并按网表和 ERC 有限自动修复。供电1.7–5.5V受温度约束，I²C1–400kHz，七位地址0x48–0x4B。主机电平/上拉电压等于供电，无其他并联上拉；仅WSON-6 DRV，无PCB或实物验证。多轮修改时传入全部已确认参数，不能恢复默认值覆盖用户之前要求。",
    "parameters":{"type":"object","properties":{
        "supply_v":{"type":"number","minimum":1.7,"maximum":5.5},"i2c_speed_hz":{"type":"integer","minimum":1000,"maximum":400000},
        "address":{"type":"string","enum":["0x48","0x49","0x4a","0x4b"]},
        "alert_mode":{"type":"string","enum":["disabled","alert","therm","data_ready"]},
        "alert_active_low":{"type":"boolean"},"alert_low_c":{"type":"number"},"alert_high_c":{"type":"number"},
        "temperature_min_c":{"type":"number"},"temperature_max_c":{"type":"number"},
        "bus_capacitance_pf":{"type":"number"},"pullup_ohms":{"type":"number"},
        "package":{"type":"string","enum":["WSON-6 DRV"]}},"additionalProperties":False}}}]

DESIGN_TOOLS.append({'type':'function','function':{
    'name':'build_tmp117_pcb',
    'description':'按用户 TMP117 参数先生成并核验原理图，再自动布局、离线布线、KiCad DRC与焊盘网表核验，返回PCB双面预览和完整KiCad项目。仅支持单TMP117 WSON/DRV、双层矩形模块；默认32×24mm，可调宽28–60mm、高24–60mm。其他电气参数同原理图工具；不可宣称已做EMC、热精度或制造实物验收。',
    'parameters':{**DESIGN_TOOLS[0]['function']['parameters'],'properties':{
        **DESIGN_TOOLS[0]['function']['parameters']['properties'],
        'board_width_mm':{'type':'number','minimum':28,'maximum':60},
        'board_height_mm':{'type':'number','minimum':24,'maximum':60}}}}})

SOURCE_CATALOG = {"type": "function", "function": {
    "name": "find_cloud_sources", "description": "本地证据不足时，按料号或功能查找原厂公开手册和参考设计的链接。",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 10}}, "required": ["query"],
        "additionalProperties": False}}}

MANUFACTURER_SEARCH = {"type": "function", "function": {
    "name": "search_manufacturer", "description": "本地和清单缺少适用资料时实时查原厂。查芯片时 part 传准确料号；找参考电路时只传 query，可用英文拓扑词。",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"},
        "part": {"type": "string"}}, "required": ["query"], "additionalProperties": False}}}

TOPOLOGY_TOOL = {"type":"function","function":{
    "name":"build_topology_project",
    "description":"按明确生成需求创建并核验 KiCad 工程。amplifier 为低频同相放大器，需 gain,input_min_v,input_max_v；ldo 需 output_v,load_ma；i2c_temperature 为固定地址 0x48 温度外设，需 speed_khz,bus_pf。均需 supply_v。不可替换用户指定的其他器件或功能。",
    "parameters":{"type":"object","properties":{"family":{"type":"string","enum":["amplifier","ldo","i2c_temperature"]},
        **{key:{"type":"number"} for key in ("supply_v","gain","input_min_v","input_max_v","output_v","load_ma","speed_khz","bus_pf")}},
        "required":["family","supply_v"],"additionalProperties":False}}}

SIMULATION_TOOL = {"type":"function","function":{
    "name":"simulate_topology",
    "description":"运行 ngspice 简化仿真。amplifier 同相增益及输出端点需 gain,input_min_v,input_max_v；ldo 输出电容独立供电 1μs 压降需 output_v,load_ma；i2c_temperature 上升时间需 speed_khz,bus_pf。均需 supply_v。缺参数先询问，无法验证真实芯片动态。",
    "parameters":TOPOLOGY_TOOL["function"]["parameters"]}}

CHAIN_FIELDS = {
    "family":{"type":"string","enum":["signal_chain"]},
    "stages":{"type":"array","minItems":2,"maxItems":3,"uniqueItems":True,
              "items":{"type":"string","enum":["divider","lowpass","amplifier"]}},
    **{key:{"type":"number"} for key in ("supply_v","input_min_v","input_max_v","gain","ratio","cutoff_hz")}
}


def family_tool(tool, family, planned=False):
    if family=='multi':
        return {'type':'function','function':dict(name=tool['function']['name'],
            description='多器件同板规划、出图、布线和核验。只传 family=multi。原始需求由规划器解析。',
            parameters=dict(type='object',properties={'family':dict(type='string',enum=['multi'])},
                            required=['family'],additionalProperties=False))}
    if family != 'signal_chain':
        return tool
    action = '生成 KiCad 原理图和 PCB' if tool is TOPOLOGY_TOOL else '执行 ngspice 简化仿真'
    if planned:
        return {"type":"function","function":{
            "name":tool["function"]["name"], "description":action+"。使用本轮已核对的端点规划，只传 family。",
            "parameters":{"type":"object","properties":{"family":CHAIN_FIELDS["family"]},
                          "required":["family"],"additionalProperties":False}}}
    return {"type":"function","function":{
        "name":tool["function"]["name"],
        "description":action+"。signal_chain 按输入到输出排列 stages。amplifier 必选一次，gain 为该级增益，跟随器填 1。divider 要求 ratio 为分压后/前电压比，lowpass 要求 cutoff_hz。缺供电、输入范围、级顺序或目标先询问。",
        "parameters":{"type":"object","properties":CHAIN_FIELDS,
                      "required":["family","stages","supply_v","input_min_v","input_max_v","gain"],
                      "additionalProperties":False}}}


TOOLS = KNOWLEDGE_TOOLS + [REVIEW_TOOL, SOURCE_CATALOG, MANUFACTURER_SEARCH, TOPOLOGY_TOOL, SIMULATION_TOOL] + PROJECT_TOOLS + KICAD_PROJECT_TOOLS + DESIGN_TOOLS


def tools_for_turn(config):
    if config.get('_pro_planning'):
        from ..design.circuit_ir import tool_for
        return [tool_for(config.get('_admitted') or {})]
    selected = list(KNOWLEDGE_TOOLS)
    if config.get('_engineering'):
        selected.extend([REVIEW_TOOL, SOURCE_CATALOG, MANUFACTURER_SEARCH])
    if config.get('_topology_family'):
        selected.append(family_tool(TOPOLOGY_TOOL,config['_topology_family'],config.get('_planned_chain')))
    if config.get('_simulation_family'):
        selected.append(family_tool(SIMULATION_TOOL,config['_simulation_family'],config.get('_planned_chain')))
    if config.get('project_directory'):
        selected.extend(PROJECT_TOOLS)
        if config.get('_kicad_project'):
            selected.extend(KICAD_PROJECT_TOOLS)
    if config.get('_cad_enabled'):
        selected.extend(DESIGN_TOOLS)
    return selected


def tool_failed(result):
    return isinstance(result, dict) and ('error' in result or result.get('status') == 'failed' or
           isinstance(result.get('checks'), dict) and result['checks'].get('passed') is False)


def execute_tool(knowledge, name, arguments, *, context=None):
    """Validate model-supplied arguments before invoking a local tool."""
    if not isinstance(arguments, dict):
        raise ValueError("工具参数必须是 JSON 对象。")
    if name == 'simulate_topology':
        from ..design.simulation import simulate
        report = simulate(arguments)
        return {'status':'verified' if report['passed'] else 'failed', 'simulation':report}
    if name == 'build_topology_project':
        from ..design.chat import DesignArtifacts
        context = context or {}
        return DesignArtifacts(knowledge, context.get('emit')).build_topology(arguments, context.get('session_id'),
                                                         simulation=context.get('simulation', False),
                                                         plan=context.get('chain_plan'), peer=context.get('peer',''),
                                                         approved=context.get('admitted'),
                                                         request=context.get('request',''))
    if name == 'search_manufacturer':
        from ..integrations.manufacturer import discover
        if 'query' not in arguments or set(arguments) - {'query', 'part'}:
            raise ValueError('请传 query，查手册时另传 part。')
        return discover(**arguments)
    if name == 'find_cloud_sources':
        from ..integrations.source_catalog import find_sources
        if 'query' not in arguments or set(arguments) - {'query', 'limit'}:
            raise ValueError('请传 query，可选 limit。')
        return find_sources(**arguments)
    if name == 'review_circuit_claim':
        from .circuit_review import review_claim
        context = context or {}
        return review_claim(knowledge, arguments, context.get('evidence', {}), context.get('designs', []),
                            context.get('question', ''), context.get('condition_memory'))
    if name in {'build_tmp117_schematic','build_tmp117_pcb'}:
        from ..design.chat import DesignArtifacts
        context = context or {}
        return DesignArtifacts(knowledge, context.get('emit')).build(
            arguments,session_id=context.get('session_id'),generate_pcb=name=='build_tmp117_pcb')
    if name in KICAD_PROJECT_NAMES:
        from ..design.imported_project import ImportedProjects
        store = ImportedProjects(knowledge)
        context = context or {}
        if name == 'import_kicad_project' and set(arguments) == {'name', 'path'}:
            return store.import_project(**arguments, session_id=context.get('session_id'))
        if name == 'inspect_kicad_project' and 'name' in arguments and set(arguments) <= {'name', 'query', 'sheet', 'wire_offset'}:
            return store.inspect(**arguments)
        if name == 'edit_kicad_project' and set(arguments) == {'name', 'revision', 'operations'}:
            return store.edit(**arguments, session_id=context.get('session_id'), action_id=context.get('action_id'))
        raise ValueError('KiCad 工程工具参数缺失或含未知字段。')
    if name == "search_knowledge":
        if set(arguments) - {"query", "part", "limit"}:
            raise ValueError("search_knowledge 包含未知参数。")
        query = arguments.get("query")
        part = arguments.get("part", "")
        limit = arguments.get("limit", 5)
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query 必须是非空字符串。")
        if not isinstance(part, str):
            raise ValueError("part 必须是字符串。")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("limit 必须是 1 到 20 之间的整数。")
        if hasattr(knowledge, "index"):
            knowledge.index()
        return knowledge.search(query, limit=limit, part=part)
    if name == "read_evidence":
        if set(arguments)-{'chunk_id'}:
            raise ValueError('read_evidence 只支持 chunk_id；请移除多余参数：'+', '.join(sorted(set(arguments)-{'chunk_id'})))
        if set(arguments) != {"chunk_id"} or not isinstance(arguments["chunk_id"], str):
            raise ValueError("read_evidence 需要字符串参数 chunk_id。")
        return knowledge.read(arguments["chunk_id"])
    if name == "read_url":
        if 'url' not in arguments or set(arguments) - {'url', 'query', 'page', 'limit', 'refresh'}:
            raise ValueError('read_url 需要 url，且不得包含未知参数。')
        return knowledge.read_url(**arguments)
    if name in {"list_project_files", "read_project_file", "write_project_file"}:
        from .project_files import ProjectFiles
        allowed = {"path", "content", "expected_sha256"} if name == "write_project_file" else {"path"}
        if set(arguments) - allowed:
            raise ValueError("项目文件工具包含未知参数。")
        required = {'path', 'content'} if name == 'write_project_file' else {'path'} if name == 'read_project_file' else set()
        if required - set(arguments):
            raise ValueError('项目文件工具缺少参数：' + ', '.join(sorted(required - set(arguments))))
        operations = {"list_project_files": "list", "read_project_file": "read", "write_project_file": "write"}
        return getattr(ProjectFiles(knowledge), operations[name])(**arguments)
    raise ValueError("未知工具。")
