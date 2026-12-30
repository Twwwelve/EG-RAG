"""Validate the strength and provenance of an engineering inference."""
import re

from ..tools.datasheet_values import quantities


GUIDANCE = (
    '先识别要判定的对象、成立条件和证据范围，直接回答本轮问题。'
    '必要条件只说明缺它会怎样。要断言充分，须说明在哪种模型或工况下排除了哪些其他限制。'
    '尝试找一个满足前提却不满足结论的反例；有反例就说不能保证并指出缺的条件。'
    '区分硬性要求与经验起点，建议给验证办法而非绝对规则。'
    '用户描述只代表其样品、测点与工况；观察到相关变化不能单独证明原因。'
    '排障给能区分假设的测量和判据。不能把仿真或手册当作实测。'
    '若题设已明确给出足以判断的定义或单项标准，直接判断该项，勿追加无关条件。'
    '不能擅自假定未给出的参数或验收阈值。说明方法时保留可执行的验证步骤。'
)

REVIEW = (
    '判定证据是否直接支持答复的强度。'
    '核对限定工况，区分可用建议与强制要求、当次观测与原因、必要与充分。'
    '证据不足时指出仍可能成立的另一种解释。只说本轮未查到，不断言全部资料缺失。'
    '已有定性判断就先答，用户未要求定量验收时不额外索要参数。'
    '推论类型只影响回答措辞，不增加字段。verdict 只允许 supported、conditional、contradicted、gap 或 table。'
)

INFERENCE = re.compile(
    r'必要条件|充分条件|前提|足以|是否够|能否据此|能据此|断定|断言|证明|排除|确定是|判定|'
    r'一定|必然|肯定|保证|经验|一律|只要|就能|故障|排查|实测|测到|测得|示波器|'
    r'验证|成立吗|硬性|必须|怎么判断|如何区分|意味着|能说明|正常吗|能下结论|就够|合格吗|是否通过')
SPEC = re.compile(
    r'典型值|最大(?:值|额定)|最小值|手册.{0,12}(?:数值|上下限|工况|范围)|限值|全温|超限|'
    r'沿用|查表|给出.{0,8}参数|多少|[<>≤≥]|计算|复算|核算|实测.{0,18}\d')
MANDATE = re.compile(r'必须|硬性|必要条件|不可缺少|缺一不可|只有.{1,32}才|不得|至少需要')
CERTAIN = re.compile(r'(?:就|即可|能够|可以|能|足以|必然|一定)(?:能|可以)?(?:保证|确保|断定|证明|确定|排除)|'
                     r'只要.{1,40}就(?:能|会|可以|可)|必然|一定会|肯定会|唯一原因|根因就是|充分条件|足以说明|'
                     r'(?:说明|证实|可见).{0,15}(?:就是|必定|均能|均可)|(?:已|可以|完全)排除|'
                     r'每次.{0,18}都会|无论.{1,32}都能|全部工况均|所有批次都')
OBSERVED = re.compile(r'实测|测得|量得|测到|测了|观察到|测试发现|已验证|验证通过|记录显示|波形显示')
REPORT = re.compile(r'实测|测得|测到|量到|量得|记录|观察到|捕获|我.{0,14}(?:测|看到|试过)|测试结果|波形')
SOFT = re.compile(r'经验|通常|一般建议|建议|优先|可考虑|推荐|起点|估算|典型|typically|recommend|rule of thumb', re.I)
RULE = re.compile(r'必须|必要条件|不得|要求|仅当|只有|否则|禁止|需要满足|shall|must|required|only if', re.I)
DENIAL = re.compile(r'(?:并不|不能|无法|不足以|不一定|并非|未必|不是|不代表|不等于|不意味着|未能|没有|不应)'
                    r'(?:据此|说明|直接|简单|就|把|认定|证明|说|是|能|都|就能|一定|可以|作为|视为|会){0,4}'
                    r'(?:保证|确保|断定|证明|排除|充分条件|必要条件|必须|必然|一定|只有|足以|硬性|每次|确定)?')


def reasoning_question(question):
    return bool(INFERENCE.search(question) and not SPEC.search(question))


def _affirmative(text):
    # Remove the denied predicate only. A later positive guarantee still needs support.
    text = re.sub(r'(?:不能|无法|不足以|不应)(?:仅|只)?凭[^。，；\n]{1,36}?(?:就能|就)?(?:保证|断定|证明|排除|确定)', ' ', text)
    return DENIAL.sub(' ', text)


def _reported(text):
    return bool(REPORT.search(text) and not re.search(r'假设|如果|假如|尚未|没(?:有)?测|未测|[?？]', text))


def _observations(text):
    for clause in re.split(r'[，,。；;！？\n]', text):
        if OBSERVED.search(clause) and not re.search(
                r'建议|请|应当|需要|需|待|尚未|没|未|再测|若|如果|可用|例如|假设|如何|应在|通过实测|实测确认|实测验证|再用|可测|可以测|实测时|对比|须测|是否|能否|不能|无法|并非', clause):
            yield clause


def _user_parts(request):
    texts = [request['question']]
    if re.search(r'此前|刚才|继续|接着|上次|上述|上面|前面|那次|这次|这份|该板|这块', request['question']):
        texts.append(request.get('previous_question', ''))
    for text in texts:
        for part in re.split(r'[。；！\n]|(?<=[？?])|[，,](?=[^。；，,]{0,36}[？?])', text):
            if part.strip() and not re.search(r'[？?]|听说|有人说|据说|声称|是否|能否|是不是', part):
                yield part.strip()


def check_direct(text, request):
    """Without retrieved sources only reject concrete provenance errors or explicit leaps."""
    for sentence in re.split(r'[。；！？\n]', text):
        positive = _affirmative(sentence)
        if (CERTAIN.search(positive)
                or re.search(r'(?:经验|典型|建议|通常).{0,24}(?:必须|一律|不得)', positive)
                or re.search(r'(?:我|本次工具|本系统|本轮已).{0,6}(?:实测|测得|测到|量得|上板验证)', sentence)
                or re.search(r'(?:知识库|手册)(?:里|中)?(?:并未|没有|未给出|不存在|不包含)', sentence)):
            check_inference(sentence, {}, request, {})
        else:
            for clause in _observations(sentence):
                if quantities(clause) or re.search(r'(?:你|本次|该次|已).{0,6}(?:实测|测得|测到|量得)', clause):
                    check_inference(clause, {}, request, {})


def check_inference(text, row, request, quotes):
    """Called before streaming and before committing. A model label never grants permission."""
    relation = row.get('relation', '')
    if not isinstance(relation, str) or relation not in {
            '', 'necessary','sufficient','heuristic','observation','hypothesis','limited','fact'}:
        raise ValueError('推论类型无效。')
    premise = row.get('premise')
    premise = premise.strip() if isinstance(premise, str) else ''
    user = list(_user_parts(request))
    proof = [line for lines in quotes.values() for line in lines]
    anchor = [s for s in proof + user if len(premise) >= 3 and premise in s]
    positive = _affirmative(text)
    must = bool(MANDATE.search(re.sub(r'必须(?:检查|确认|验证|复核|核对|排查)', '', positive))
                or re.search(r'没有[^。！？]{1,16}(?:就)?无法(?:工作|通过|运行|读回|启动|写入)', text))
    certain = bool(CERTAIN.search(positive))
    if re.search(r'(?:整个|全部|本地)?(?:知识库|手册)(?:里|中)?(?:并未|没有|未给出|不存在|不包含)', text):
        raise ValueError('不能从本轮检索缺口推断全部资料缺失。')
    if re.search(r'(?:我|我们|本次工具|本系统|本轮已)(?:已|已经|刚刚|实际)?(?:实测|测得|测到|量得|上板验证)', text):
        raise ValueError('没有本轮实物测量回执。')
    observations = list(_observations(text))
    if observations or relation == 'observation':
        measured = [s for s in user if _reported(s) and (not premise or premise in s)]
        if not measured or (relation == 'observation' and len(premise) < 3):
            raise ValueError('实测结论未绑定用户报告的测量。')
        if certain or any(not any(quantities(clause) <= quantities(sample) for sample in measured)
                          for clause in observations or [text]):
            raise ValueError('超出样品测量范围或从现象直接推出因果。')
        if not must:
            return 'observation'
    if (must or certain) and relation in {'heuristic','hypothesis','limited'}:
        raise ValueError('经验、待验证原因或缺少条件的推论不能作为硬性结论。')
    if not must and not certain and re.search(r'不够|不足以|不能|无法|未必|不一定|不代表|不能据此|不等于', text):
        return 'limited'
    if relation in {'necessary','sufficient'} and not anchor:
        raise ValueError('必要或充分关系缺少可定位的前提。')
    # An explicit acceptance rule supplied by the user is evidence for that rule alone.
    rules = [s for s in user if re.search(r'定义为|判据为|验收规定|规定.{1,32}(?:才|即可|就算)|标准是', s)
             and not (quantities(text) - quantities(s))]
    grounds = anchor or proof or rules
    if (must or certain or relation in {'necessary','sufficient'}) and (
            not grounds or all(SOFT.search(s) and not RULE.search(s) for s in grounds)):
        raise ValueError('建议或典型表现不构成硬性保证。')
    if certain or relation == 'sufficient':
        if not re.search(r'当|若|在|按|仅就|题设|给定|条件下|只要|时|对于', text):
            raise ValueError('充分性需要明确适用前提和结论范围。')
        if not any(re.search(r'即可|足以|只要|保证|确保|定义|判据|规定|标准|满足.{0,20}则|guarantee|sufficient', s, re.I)
                   for s in grounds):
            raise ValueError('该依据没有给出充分性保证。')
    if (must or relation == 'necessary') and not any(RULE.search(s) for s in grounds):
        raise ValueError('未定位到硬性要求，需说明依据或作为建议。')
    if certain:
        return 'sufficient'
    if must:
        return 'necessary'
    if SOFT.search(text) or re.search(r'优先|可先|可用|先测|检查|核对|复测|验证方法', text):
        return 'heuristic'
    if re.search(r'可能|假设|怀疑|猜测', text):
        return 'hypothesis'
    return relation or 'fact'
