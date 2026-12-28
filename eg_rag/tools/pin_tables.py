"""Bind physical pin numbers to one identifiable column of a PDF pin table."""
import re

TABLE = re.compile(r'\bpin functions?\b',re.I)
ALIASES = {
    'out': {'OUT','VOUT'}, 'vin': {'IN','VIN'}, 'vdd': {'VDD','VCC','V+'},
    'gnd': {'VSS','GND','V-'}, 'enable': {'EN','ENABLE'}, 'address': {'ADD0','ADDR','A0'},
    'plus': {'VIN+','IN+','+'}, 'minus': {'VIN-','IN-','-'},
}


def _rows(text, part, count):
    """Yield (pad, function, column, row). Never choose a column by matching its values."""
    match = TABLE.search(text)
    if not match:
        return
    lines = [s.split() for s in text[match.end():].upper().replace('−','-').splitlines() if s.strip()]
    for i, header in enumerate(lines[:10]):
        if header[:2] in (['NO.','NAME'],['NUMBER','NAME']):
            packages = re.findall(r'\b([A-Z]{2,5})\s+Package\b',text[:match.start()])
            if len(set(packages)) != 1 or packages[0] not in part:
                return
            for row in lines[i+1:]:
                if len(row)>=2 and row[0].isdigit():
                    yield row[0], row[1], packages[0], ' '.join(row)
            return
        if header[0]=='NAME' and len(header)>1:
            cols = [j for j,key in enumerate(header[1:],1) if len(key)>=2 and part.endswith((key,key+'R',key+'T'))]
            if not cols:
                # Some tables group packages in the caption and put device variants in columns.
                caption = text[match.start():].splitlines()[0].upper()
                cols = [j for j,key in enumerate(header[1:],1)
                        if re.fullmatch(r'[A-Z]+\d+[A-Z0-9]*',key) and part.startswith(key)
                        and any(part.endswith((pkg,pkg+'R',pkg+'T')) for pkg in re.findall(r'\b[A-Z]{3}\b',caption))]
            if len(cols)!=1:
                return
            col, symbol = cols[0], 0
        elif all(re.fullmatch(r'[A-Z]+\d+[A-Z0-9]*',s) for s in header) and header.count(part)==1:
            col, symbol = header.index(part), -1
        else:
            continue
        for row in lines[i+1:]:
            if symbol == 0:
                if len(row)>col and row[col].isdigit() and re.fullmatch(r'[A-Z][\w+/-]*',row[0]):
                    # A comma-separated group in an earlier column shifts the split.
                    if not any(',' in v for v in row[1:col]):
                        yield row[col], row[0], header[col], ' '.join(row)
            else:
                numbers = 0
                while numbers<len(row) and re.fullmatch(r'\d+|[-—–]',row[numbers]):
                    numbers += 1
                if numbers < len(header) or numbers == len(row) or not row[col].isdigit():
                    continue
                # Some PDFs merge a part heading over multiple package columns.
                # Only use an unambiguous leading group of one column per part.
                if numbers != len(header):
                    leads = re.findall(r'\b(\d+)-LEAD\b',' '.join(' '.join(l) for l in lines[i+1:i+6]))
                    if len(leads)!=numbers or leads.count(str(count))!=sum(
                            p.rstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ')==part.rstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ') for p in header):
                        continue
                    if col>=leads.count(str(count)) or any(
                            p.rstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ')!=part.rstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ') for p in header[:col+1]):
                        continue
                yield row[col], row[numbers].rstrip(','), part, ' '.join(row)
        return


def pin_proof(card, evidence):
    """Missing or ambiguous evidence is distinct from a contradicted part binding."""
    candidates = []
    evidence = list(evidence)
    for hit in list(evidence):
        if not TABLE.search(hit.get('text','')) or not hit.get('line'):
            continue
        rest = sorted((h for h in evidence if h.get('path')==hit.get('path') and h.get('page')==hit.get('page')
                       and h.get('document_hash')==hit.get('document_hash') and h.get('line',0)>hit['line']),
                      key=lambda h:h['line'])
        if rest and not TABLE.search(rest[0]['text']):
            evidence.append(dict(hit,text=hit['text']+rest[0]['text'],continuation=rest[0]['id']))
    for hit in evidence:
        if not all(hit.get(k) for k in ('id','document_hash','page')):
            continue
        if card.source not in (hit.get('source_url'),hit.get('url')):
            continue
        text = hit.get('text','')
        if not any(re.search(r'(?<![A-Z0-9])'+re.escape(name)+r'(?![A-Z0-9])',
                             (hit.get('title','')+' '+text).upper()) for name in (card.part,*card.aliases)):
            continue
        rows = list(_rows(text,card.part,len(card.pins)))
        if not rows:
            continue
        functions = {n:f for n,f,_,_ in rows}
        if len(functions)!=len(rows) or set(functions)!={str(i) for i in range(1,len(card.pins)+1)}:
            continue
        wrong = [n for n,f in functions.items() if f not in ALIASES.get(card.pins[int(n)-1][0],
                 {card.pins[int(n)-1][0].upper(),card.pins[int(n)-1][1].upper()})]
        if wrong:
            raise ValueError('手册引脚表与器件库冲突，停止生成。请复核型号、封装及引脚 '+', '.join(wrong))
        candidates.append(dict(status='matched', part=card.part, column=rows[0][2],
                               **({'continuation':hit['continuation']} if hit.get('continuation') else {}),
                               functions=functions, source_id=hit['id'], document_hash=hit['document_hash'],
                               page=hit['page'], url=card.source))
    if candidates and all(c['functions']==candidates[0]['functions'] for c in candidates):
        return candidates[0]
    return dict(status='unresolved',part=card.part,reason='缺少能唯一匹配型号与封装的完整引脚表')
