"""Find source-backed application limits in the already indexed PDF revision."""
import re

from .datasheet_values import AMOUNT, NUMBER, amount, normalize, tagged_limits

# Index rows are split for retrieval, occasionally in the middle of a table row.
# Return both original IDs. Never join across page, version or document boundaries.
ANCHORS = {
    'signal': re.compile(r'analog signal range|signal path input/output voltage|source or drain voltage', re.I),
    'capacitance': re.compile(r'output capacitance|effective capacitance|output capacitor selection', re.I),
    'swing': re.compile(r'output swing|swing-to-rail|output voltage swing', re.I),
}


def cached_passages(knowledge, path, digest, topic):
    db = knowledge.connect()
    try:
        records = db.execute(
            """SELECT c.* FROM chunks c JOIN documents d ON d.path=c.path
               LEFT JOIN datasheet_rows s ON s.id=c.id
               WHERE c.path=? AND d.hash=? AND c.page IS NOT NULL AND s.id IS NULL
               ORDER BY c.page,c.rowid""", (path,digest))
        found = {}
        last = None
        pending = False
        positions = {}
        for index,row in enumerate(records):
            positions[row["id"]] = index
            match = ANCHORS[topic].search(row['text'])
            same_page = last is not None and last['page'] == row['page']
            if match or (pending and same_page):
                if match and same_page and match.start() < 160:
                    found[last['id']] = last
                found[row['id']] = row
            pending = bool(match and match.end() > len(row['text']) - 180)
            last = row
            if len(found) > 16:
                # Ambiguous long documents stay with ordinary retrieval.
                return []
        results = []
        for row in found.values():
            hit = knowledge.evidence(db,row)
            if hit['document_hash'] != digest:
                return []
            if results and positions[results[-1]['id']]+1 == positions[row['id']] and results[-1]['page']==row['page']:
                hit['page_group'] = results[-1].get('page_group',results[-1]['id'])
            hit['page_position'] = positions[row['id']]
            results.append(hit)
        return results
    finally:
        db.close()


def documents(hits):
    groups = {}
    for item in hits:
        if item.get('page') and not item.get('spec') and item.get('text'):
            # Fragments can only be joined if adjacency has been checked by the index.
            key = item.get('page'), item.get('path'), item.get('document_hash'), item.get('page_group',item['id'])
            groups.setdefault(key,[]).append(item)
    for pieces in groups.values():
        pieces.sort(key=lambda item:item.get('page_position',0))
        text = '\n'.join(item['text'] for item in pieces)
        yield normalize(text), ' '.join('['+item['id']+']' for item in pieces)


CAP = re.compile(
    rf'(?:requires?\s+(?:an?\s+)?(?:effective\s+)?output capacitance of|'
    rf'(?:effective\s+)?output capacitance (?:must|shall) be (?:at least|no less than))\s*'
    rf'({NUMBER})\s*([pnuμm]?F)(?:\s+or\s+(?:larger|greater|higher|more))?\s+for stability[.]',re.I)


def stability_minimum(text):
    """Only unconditional output-capacitance requirements, not curves or examples."""
    for sentence in re.split(r'(?<=[.!?])\s+|\n\s*\n',text):
        sentence = ' '.join(sentence.split())
        match = CAP.search(sentence)
        if not match or re.search(r'\b(if|when|except|unless|typical|example|only|not|at +\d|with)\b',sentence,re.I):
            continue
        if not re.search(r' at least | no less than | or (larger|greater|higher|more) ',sentence,re.I):
            continue
        value,unit = match.groups()
        if unit not in {'pF','nF','uF','μF','mF','F'} or value.startswith('±'):
            continue
        normalized = amount(value,unit)
        if normalized[1]>0:
            yield normalized[1], value+' '+unit, sentence


RAIL = r'(?:VDD|VSS|GND|VCC|[+-]?(?:\d+(?:\.\d+)?)\s*V?)'
SIGNAL = re.compile(rf'(?:analog signal range|signal path input/output voltage|source or drain voltage)'
                    rf'(?:\s*\([^()\n]*\))*\s+({RAIL})\s+(?:to\s+)?({RAIL})\s+V\b',re.I)
SUPPLY = re.compile(rf'(?<![A-Za-z0-9_])(VDD|VSS|GND|VCC)\s*=\s*({NUMBER})\s*(m?V)(?![A-Za-z0-9])')


def rails(text):
    result = {}
    for key,value,unit in SUPPLY.findall(text):
        _,volts,plus_minus = amount(value,unit)
        if plus_minus or (key in result and result[key] != volts):
            return {}
        result[key] = volts
    return result


def signal_ranges(text, supply):
    for match in SIGNAL.finditer(text):
        prefix = text[:match.start()]
        sections = list(re.finditer(r'recommended operating conditions|absolute maximum ratings|'
                                    r'(?:single|dual) supply|typical characteristics|application example', prefix,re.I))
        if not sections:
            continue
        heading = sections[-1].group().lower()
        if heading not in {'recommended operating conditions','single supply','dual supply'}:
            continue
        context = prefix[sections[-1].end():]
        if heading == 'recommended operating conditions':
            if supply.get('VSS',0) != 0:
                continue
            limits = re.search(r'V(DD|CC)\s+Supply voltage\s+([.\d]+)\s+([.\d]+)\s+V\b',context)
            if not limits or not re.fullmatch(NUMBER,limits[2]) or not re.fullmatch(NUMBER,limits[3]):
                continue
            if not amount(limits[2],'V')[1] <= supply.get('V'+limits[1],-1) <= amount(limits[3],'V')[1]:
                continue
        else:
            defaults = rails(context.split('Table')[0])
            if not defaults or not any(key in defaults for key in ('VDD','VCC')):
                continue
            if any(supply.get(k) != v for k,v in defaults.items() if k!='GND'):
                continue
        if supply.get('GND',0) != 0 or supply.get('VSS',0)>0:
            continue
        endpoints = []
        for token in match.groups():
            name = token.upper()
            if name == 'GND':
                endpoints.append(0)
            elif name.startswith('V'):
                endpoints.append(supply.get(name))
            else:
                endpoints.append(amount(token.rstrip(' V'),'V')[1])
        low,high = endpoints
        if low is not None and high is not None and low<high:
            yield low,high,' '.join(match[0].split())


# A correct quantity with a reversed inequality is still an incorrect claim.
LOWER = re.compile(r'(?:at least|no less than|not less than|minimum(?: of)?|不低于|至少|下限(?:为)?|≥|>=)\s*$',re.I)
UPPER = re.compile(r'(?:at most|no more than|not more than|maximum(?: of)?|不高于|不超过|至多|上限(?:为)?|≤|<=)\s*$',re.I)


def limit_directions(raw):
    directions = {}
    text = normalize(raw)
    for label,value in tagged_limits(text):
        if label in {'min','max'}:
            directions.setdefault(value,set()).add(label)
    for match in AMOUNT.finditer(text):
        left,right = text[max(0,match.start()-35):match.start()],text[match.end():match.end()+25]
        for kind, prefix, suffix in (
            ('min', LOWER, r'\s*(?:or (?:higher|greater|larger|more)|或更大|以上)'),
            ('max', UPPER, r'\s*(?:or (?:lower|smaller|less)|或更小|以下)')):
            if prefix.search(left) or re.match(suffix,right,re.I):
                directions.setdefault(amount(*match.groups()),set()).add(kind)
    return directions


def verify_limit_direction(raw, prose, kind):
    directions = limit_directions(raw)
    if not directions:
        return
    stated = limit_directions(prose)
    for match in AMOUNT.finditer(normalize(prose)):
        value = amount(*match.groups())
        if value not in directions:
            continue
        claims = set(stated.get(value,()))
        if kind in {'min','max'}:
            claims.add(kind)
        if claims and (len(directions[value]) != 1 or claims != directions[value]):
            raise ValueError('手册正文的上下限方向与回答不一致或存在歧义。')
