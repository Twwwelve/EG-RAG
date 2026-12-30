"""Shared response policy for generation and evidence review."""
import re

from .harness import requested_cad


def qualitative(question):
    """Separate reasoning about a circuit from requests for rated values and comparisons."""
    if wants_excerpt(question) or requested_cad(question) or re.search(
            r'典型|最大|最小|额定|绝对最大|具体数值|多少|沿用|实测|超限|限值|全温|保证值|容差|计算|复算|核算|[<>≤≥]', question):
        return False
    return bool(re.search(r'如何选|怎样选|怎么选|取舍|选型思路|排查|故障|可能原因|示波器|'
                          r'怎么验证|能保证|仅凭|只解释|原理|要考虑|注意什么|有什么不同|区别在哪|如何判断', question))


def wants_excerpt(question):
    """Looking something up in a source is different from asking to see it."""
    if re.search(r'(?:不要|不用|不需要|别|无需|不想).{0,12}(?:原文|原句|摘录|照抄)|'
                 r'(?:根据|结合|依据|按照|参考).{0,10}原文.{0,8}(?:总结|概括|分析|回答|解释)', question):
        return False
    return bool(re.search(
        r'(?:贴出|附上|列出|展示|摘录|给我|给出|提供|发我|显示|照抄|逐字引用|只要|直接引用)(?:(?!根据|参考|依据|结合).){0,12}(?:原文|原句)|'
        r'(?:原文|原句)(?:是什么|怎么写|怎么说|发我|给我)|\b(?:verbatim|quote the exact)\b', question, re.I))


def answer_focus(question):
    """The model resolves the task in context. These hints do not dispatch tools."""
    if requested_cad(question):
        return '优先完成用户要求的工程。先说明产物和真实检查结果，未完成则说具体阻碍和下一步。'
    if re.search(r'排查|不工作|故障|异常|怎么修|怎么解决|不稳定|没反应', question):
        return '先判断可能原因，再按优先级给能区分原因的测量或操作，区分猜测与已证实的故障。'
    if re.search(r'选型|选哪|选什么|怎么选|如何选|怎样选|选择|对比|比较|推荐哪|哪[个种款]更', question):
        return ('先回答如何选择或优先选谁，结合给定工况说明筛选顺序、理由和取舍。'
                '问方法就解释方法，不强行指定型号或追问完整设计参数。只有决定具体选择时才追问关键缺量。')
    if re.search(r'能否|是否|能不能|可以吗|沿用|超限|合适吗', question):
        return '先逐项说能、不能或暂不能确定，再说明决定判断的限值、工况和缺少的依据。'
    if re.search(r'为什么|为何|原理|原因|怎么理解', question):
        return '先回答为什么，说明原因如何影响结果，再联系用户的应用举例或给出验证办法。'
    return '先直接回答当前问题，再说明必要的理由和可操作的下一步。'


def response_guidance(question):
    style = ('按要求附上对应短原句，标明出处。' if wants_excerpt(question) else
             '用自己的话综合证据。不要照搬原句、标题、索引、检索过程或按资料顺序罗列。')
    return ('结合上文判断用户这次想完成什么，追问只补变化和影响，换话题不沿用旧任务。'
            '尊重用户指定的格式与长度。改写或举改写例时严格保真。示例用两句以内短原文，再删冗词。'
            '原文未明确的日期、期限、数量、名称、页码、动作和承诺一律不添加，完成前对照检查。'
            '只要求改写时只交付改写文本。代码只解释所需类型。'
            '区分题设、目标、规格和你主动建议的新取值。只复算时不另选参数。' + answer_focus(question) + style)
