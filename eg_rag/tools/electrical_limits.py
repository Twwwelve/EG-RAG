"""Read operating limits from a single versioned manual, preserving conditions."""
import math
import re
from contextlib import closing


def manual_rows(kb, anchor):
    """Never join rows from another path, revision or a user note."""
    if not anchor.get('document_hash') or not anchor.get('path','').startswith('@cloud/'):
        return []
    with closing(kb.connect()) as db:
        rows = db.execute("""SELECT c.* FROM chunks c JOIN documents d ON c.path=d.path
            WHERE c.path=? AND d.hash=? AND (EXISTS (SELECT 1 FROM datasheet_rows s WHERE s.id=c.id)
            OR c.text LIKE '%VIH%' OR c.text LIKE '%VIL%' OR c.text LIKE '%absolute input voltage%'
            OR c.text LIKE '%supply voltage%') ORDER BY c.page,c.line""",
            (anchor['path'],anchor['document_hash']))
        return [kb.evidence(db,row) for row in rows]


class Limits:
    """Only unambiguous min/max values can become bounds. No absolute ratings or typicals."""
    def __init__(self, hits, ref):
        self.hits, self.ref = hits, ref
        self.used = {}
        self.sources = {}

    def unique(self, name, candidates):
        if not candidates or any(v != candidates[0][0] for v,_,_ in candidates):
            return None
        value, hit, condition = candidates[0]
        self.used[hit['id']] = hit
        self.sources[name] = dict(device=self.ref, id=hit['id'], page=hit['page'],
            hash=hit['document_hash'], url=hit.get('source_url') or hit.get('url'),
            condition=condition, value=list(value) if isinstance(value,tuple) else value)
        return value

    def bound(self, name, section, parameter, unit, column, condition=''):
        values = []
        for hit in self.hits:
            spec = hit.get('spec',{})
            if (not spec or not spec['section'].lower().endswith(section.lower())
                    or spec['unit']!=unit or not re.fullmatch(parameter,spec['parameter'],re.I)
                    or not re.fullmatch(condition,spec.get('conditions',''),re.I)):
                continue
            raw = spec['limits'].get(column,'')
            if re.fullmatch(r'-?\d+(?:\.\d+)?',raw):
                values.append((float(raw),hit,' '.join((spec['parameter'],column,unit,
                    spec.get('conditions',''),spec.get('defaults','')))))
        return self.unique(name,values)

    def expression(self, name, pattern, section):
        choices = []
        for h in self.hits:
            if h.get('spec'):
                continue
            text = h['text']
            for line in text.splitlines():
                norm = ' '.join(line.replace('–','-').replace('−','-').split())
                match = re.fullmatch(pattern,norm,re.I)
                if match and section.lower() in text[:text.index(line)].lower():
                    choices.append((tuple(map(float,match.groups())),h,norm))
        return self.unique(name,choices)

    def supply(self, supply_input=False):
        pattern = (r'(?:VIN\s+)?Input voltage' if supply_input else
                   r'(?:(?:V\+|VDD|VS|VCC)\s+)?(?:supply voltage|power supply(?: \(VDD to GND\))?)')
        key = 'input' if supply_input else 'supply'
        return tuple(self.bound(key+'_'+col,'Recommended Operating Conditions',pattern,'V',col)
                     for col in ('min','max'))

    def low_output(self, vdd):
        choices = []
        for h in self.hits:
            s = h.get('spec',{})
            if not (s.get('section','').lower().endswith('electrical characteristics')
                    and s['unit']=='V' and re.fullmatch(r'V\s*OL (?:Output logic SDA|Low-level output voltage)',s['parameter'],re.I)):
                continue
            m = re.fullmatch(r'(?:(?:V\+|VDD|VCC)\s*(>|≥)\s*([\d.]+)\s*V,\s*)?IOL\s*=\s*([\d.]+)\s*mA',s['conditions'],re.I)
            if not m or 'max' not in s['limits']:
                continue
            if m[1] and not (vdd>float(m[2]) or (m[1]=='≥' and vdd==float(m[2]))):
                continue
            pair = (float(s['limits']['max']),float(m[3]))
            if all(math.isfinite(n) and n>0 for n in pair):
                choices.append((pair,h,s['conditions']+' '+s.get('defaults','')))
        return self.unique('vol_v_iol_ma',choices)
