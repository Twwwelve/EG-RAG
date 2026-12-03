"""Versioned design conditions owned by the workspace's conversation database."""

import json
import re
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal

from .conversations import Conversations, validate_session_id

FIELDS = {
    'input_v': ('输入电压', '输入电压|输入电源|输入|Vin', 'V', {'v': 1, 'mv': .001}),
    'output_v': ('输出电压', '输出电压|输出|Vout', 'V', {'v': 1, 'mv': .001}),
    'supply_v': ('供电电压', '供电电压|传感器电源|供电|VDD', 'V', {'v': 1, 'mv': .001}),
    'load_ma': ('最大负载', '最大负载(?:电流)?|负载(?:电流)?|输出要带', 'mA', {'a': 1000, 'ma': 1, 'ua': .001}),
    'i2c_speed_hz': ('I²C 速率', r'I[²2]C\s*(?:总线)?\s*(?:速率|频率)?|总线速率', 'Hz', {'khz': 1000, 'mhz': 1000000, 'hz': 1}),
    'bus_capacitance_pf': ('总线电容', '总线电容', 'pF', {'pf': 1, 'nf': 1000, 'uf': 1000000}),
    'pullup_ohms': ('上拉电阻', '上拉(?:电阻|阻值)?', 'Ω', {'ω': 1, 'kω': 1000, 'ohm': 1, 'kohm': 1000}),
    'board_width_mm': ('板宽', '板宽|电路板宽度', 'mm', {'mm': 1, 'cm': 10}),
    'board_height_mm': ('板高', '板高|电路板高度', 'mm', {'mm': 1, 'cm': 10}),
    'bandwidth_hz': ('带宽', '带宽', 'Hz', {'hz': 1, 'khz': 1000, 'mhz': 1000000}),
    'gain': ('增益', '电压增益|增益', '倍', {'倍': 1}),
    'alert_low_c': ('ALERT 下限', r'ALERT\s*(?:温度)?下限', '°C', {'°c': 1, '℃': 1}),
    'alert_high_c': ('ALERT 上限', r'ALERT\s*(?:温度)?上限', '°C', {'°c': 1, '℃': 1}),
    'temperature_min_c': ('最低工作温度', '最低工作温度', '°C', {'°c': 1, '℃': 1}),
    'temperature_max_c': ('最高工作温度', '最高工作温度', '°C', {'°c': 1, '℃': 1}),
    'address': ('I²C 地址', r'I[²2]C\s*(?:七位)?地址|七位地址|地址', '', {}),
    'package': ('封装', '封装', '', {}),
    'alert_mode': ('ALERT 模式', r'ALERT\s*模式', '', {}),
    'alert_active_low': ('ALERT 极性', r'ALERT\s*(?:极性|有效电平)', '', {}),
}

DESIGN = re.compile(r'设计\s*[「『“"]([^」』”"\n]{1,60})[」』”"]|(?:^|[，。\s])(?:(?:这|那)块)?([\w-]{1,30}(?:板|放大器))的')
HYPOTHETICAL = re.compile(r'假设|假如|如果|估算|暂按|假定|例如|比如|能否|是否|可以吗|行吗|还是|要不要|若|would|suppose', re.I)
FOLLOW_UP = re.compile(r'重新.{0,5}(?:核算|计算|检查|生成)|(?:设计|项目)(?:条件|参数)|沿用.{0,10}(?:条件|参数)|修改.{0,6}设计')
OPERATIVE = re.compile(r'^[\s]*(?:(?:请)?(?:把|将|要求)\s*)?', re.I)


def normalize(field, raw):
    if field not in FIELDS or not isinstance(raw, str) or not 1 <= len(raw.strip()) <= 100:
        raise ValueError('请选择设计条件并填写有效值。')
    value = raw.strip().lower().replace('μ', 'u').replace('µ', 'u')
    _, _, unit, factors = FIELDS[field]
    if factors:
        match = re.fullmatch(r'([+-]?\d{1,12}(?:\.\d{1,9})?)\s*(\S+)', value)
        if match and match[2] in factors:
            number = Decimal(match[1]) * Decimal(str(factors[match[2]]))
            if field == 'i2c_speed_hz' and number != number.to_integral_value():
                raise ValueError('I²C 速率必须是整数 Hz。')
            return (int(number) if number == number.to_integral_value() else float(number)), unit
    elif field == 'address' and re.fullmatch(r'0x[0-7]?[0-9a-f]', value):
        return f'0x{int(value, 16):02x}', unit
    elif field == 'package' and re.fullmatch(r'[a-z0-9][a-z0-9 _()./-]{0,39}', value):
        return raw.strip().upper(), unit
    elif field == 'alert_mode' and value in {'disabled', 'alert', 'therm', 'data_ready'}:
        return value, unit
    elif field == 'alert_active_low' and value in {'低有效', '高有效', '低电平有效', '高电平有效'}:
        return value.startswith('低'), unit
    raise ValueError(f'{FIELDS[field][0]}的值无效' + (f'，请填写数值和单位（例如 {unit}）。' if unit else '。'))


def explicit_conditions(question):
    """Accept complete user-written assignments, never infer facts from model text."""
    matches = {}
    ambiguous = set()
    conditional = bool(HYPOTHETICAL.search(question) or re.search(r'[?？]', question))
    for clause in re.split(r'[，,、。；;\n]', question):
        clause = DESIGN.sub('', clause).strip(' ：:')
        clause = re.sub(r'^(?:先)?(?:假设|暂按|假定)\s*', '', clause)
        if re.search(r'(?:不存在|不要|不能|不是|不等于|不超过|至少|区间|范围|~|～)', clause):
            continue
        forgetting = re.match(r'^(?:请)?(?:忘记|移除)\s*(?:这块板的)?', clause)
        if forgetting:
            clause = clause[forgetting.end():].removesuffix('要求').strip()
        else:
            clause = OPERATIVE.sub('', clause)
        for field, (_, aliases, _, _) in FIELDS.items():
            match = re.fullmatch(
                rf'(?:{aliases})\s*(?:从\s*[^，,;；]+?\s*(?=改成|改为))?'
                rf'(?:上限为|设为|改成|改为|设定为|为|是|等于|[=:：])?\s*(.*)', clause, re.I)
            if not match:
                continue
            raw = match[1].strip()
            if forgetting and not raw:
                entry = {'field': field, 'forgotten': True}
            else:
                try:
                    value, unit = normalize(field, raw)
                except ValueError:
                    continue
                entry = {'field': field, 'raw': raw, 'value': value, 'unit': unit}
            if field in matches and matches[field] != entry:
                ambiguous.add(field)
            matches[field] = entry
            break
    return [entry for field, entry in matches.items() if field not in ambiguous], conditional


def mark_outdated(artifact, entries):
    snapshot = artifact.get('condition_snapshot')
    if not snapshot:
        return artifact
    current = {entry['field']: entry['version'] for entry in entries
               if entry['design'] == snapshot['design'] and not entry['forgotten']}
    return {**artifact, 'conditions_need_review': snapshot['versions'] != current}


class Conditions:
    def __init__(self, knowledge):
        self.sessions = Conversations(knowledge)
        self.workspace = knowledge.config.get('project_id') or 'default'
        self.shared = bool(knowledge.config.get('project_directory') and self.workspace != 'default')

    def _owner(self, session_id):
        if self.shared:
            return ''
        validate_session_id(session_id)
        return session_id

    def _read(self, db, owner):
        rows = db.execute("""SELECT design,field,data,source_session,version,forgotten,updated_at
            FROM design_conditions WHERE workspace=? AND owner=? ORDER BY design,field""", (self.workspace, owner))
        return [{'design': design, 'field': field, **json.loads(data), 'source_session': source,
                 'version': version, 'forgotten': bool(forgotten), 'updated_at': updated}
                for design, field, data, source, version, forgotten, updated in rows]

    def _write(self, db, owner, design, entry, session_id):
        field = entry['field']
        forgotten = bool(entry.get('forgotten'))
        data = {} if forgotten else {key: entry[key] for key in ('value', 'unit', 'raw')}
        db.execute("""INSERT INTO design_conditions VALUES (?,?,?,?,?,?,1,?,?)
            ON CONFLICT(workspace,owner,design,field) DO UPDATE SET data=excluded.data,
            source_session=excluded.source_session, version=design_conditions.version+1,
            forgotten=excluded.forgotten, updated_at=excluded.updated_at
            WHERE design_conditions.data<>excluded.data OR design_conditions.forgotten<>excluded.forgotten""",
            (self.workspace, owner, design, field, json.dumps(data, ensure_ascii=False), session_id,
             forgotten, datetime.now(timezone.utc).isoformat()))

    def entries(self, session_id):
        if not self.shared and not session_id:
            return []
        with closing(self.sessions.connect()) as db:
            return self._read(db, self._owner(session_id))

    def edit(self, session_id, design, field, raw, version, *, forget=False):
        owner = self._owner(session_id)
        if not isinstance(design, str) or not 1 <= len(design.strip()) <= 60 or not re.fullmatch(r'[^\x00-\x1f\x7f]+', design):
            raise ValueError('设计名称需要 1 到 60 个可显示字符。')
        if not isinstance(field, str) or field not in FIELDS or type(version) is not int or version < 0:
            raise ValueError('设计条件或版本无效。')
        design = design.strip()
        entry = {'field': field, 'forgotten': forget}
        if not forget:
            value, unit = normalize(field, raw)
            entry.update(raw=raw.strip(), value=value, unit=unit)
        with closing(self.sessions.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if owner and not db.execute('SELECT 1 FROM agent_sessions WHERE id=? AND vault=?',
                                        (owner, self.sessions.vault)).fetchone():
                raise ValueError('请先在当前会话发送一条消息。')
            current = next((r for r in self._read(db, owner) if r['design'] == design and r['field'] == field), None)
            if (current['version'] if current else 0) != version:
                raise ValueError('条件已更新，请刷新后重试。')
            self._write(db, owner, design, entry, None)
            return self._read(db, owner)

    def prepare(self, question, session_id, turn_id, previous_design=None):
        updates, conditional = explicit_conditions(question)
        named = {next(value for value in match.groups() if value) for match in DESIGN.finditer(question)}
        owner = self._owner(session_id)
        with closing(self.sessions.connect()) as db, db:
            if updates and not conditional and turn_id:
                db.execute('BEGIN IMMEDIATE')
            rows = self._read(db, owner)
            known = {r['design'] for r in rows if not r['forgotten']}
            design = next(iter(named)) if len(named) == 1 else None
            if not named:
                if previous_design in known:
                    design = previous_design
                elif len(known) <= 1:
                    design = next(iter(known), '当前设计')
            unrelated_board = not named and re.search(r'另一[块个]|新[的]?设计|另一种|另外一块|其他板', question)
            ambiguous = bool(len(named) > 1 or (not design and known) or unrelated_board)
            if unrelated_board:
                design = None
            if updates and not conditional and not ambiguous and turn_id:
                inserted = db.execute('INSERT OR IGNORE INTO condition_turns VALUES (?,?,?,?)',
                                      (self.workspace, owner, turn_id, session_id)).rowcount
                if inserted:
                    for entry in updates:
                        self._write(db, owner, design, entry, session_id)
                    rows = self._read(db, owner)
            return {'design': design, 'ambiguous': ambiguous, 'conditional': conditional,
                    'explicit': bool(updates or named or FOLLOW_UP.search(question)),
                    'assumptions': [entry for entry in updates if 'value' in entry] if conditional else [],
                    'active': [r for r in rows if r['design'] == design and not r['forgotten']],
                    'forgotten_after': max((r['updated_at'] for r in rows if r['forgotten']), default=None),
                    'forgotten_fields': [r['field'] for r in rows if r['design'] == design and r['forgotten']]}
