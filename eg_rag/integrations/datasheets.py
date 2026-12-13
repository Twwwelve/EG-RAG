"""Extract electrical specification rows with their original PDF positions."""

import re

from ..tools.datasheet_values import NUMBER, UNIT, normalize

VERSION = 1
HEADING = re.compile(r'^(?:\d+(?:\.\d+)*\s+)?(?:absolute maximum ratings|recommended operating conditions|'
                     r'electrical characteristics|switching characteristics|timing requirements)(?:\b.*)?$', re.I)
LIMIT_HEADERS = {'MIN': 'min', 'TYP': 'typical', 'NOM': 'nominal', 'MAX': 'max'}
NOTE_MARK = re.compile(r'\((\d{1,2})\)')


def tidy(value):
    return ' '.join((value or '').split())


def page_specs(page, text):
    if not re.search(r'\b(?:MIN|TYP|MAX)\b', text) or not re.search(r'\bUNIT\b', text):
        return
    # Delimit the extraction to pages likely to contain specifications. Other
    # pages still follow the normal text indexing path.
    import pymupdf

    try:
        tables = page.find_tables(strategy='lines_strict').tables
    except (ValueError, RuntimeError):
        return
    words = page.get_text('words')
    for table_index, table in enumerate(tables, 1):
        left, top, right, bottom = table.bbox
        above = page.get_text(clip=pymupdf.Rect(0, max(0, top - 100), page.rect.width, top), sort=True).splitlines()
        heading_idx = next((i for i in reversed(range(len(above))) if HEADING.fullmatch(above[i].strip())), None)
        if heading_idx is None:
            continue
        heading = above[heading_idx].strip()
        default = tidy(' '.join(above[heading_idx + 1:]))
        end = tables[table_index].bbox[1] if table_index < len(tables) else page.rect.height
        below = page.get_text(clip=pymupdf.Rect(left, bottom, page.rect.width, min(end, bottom + 200)), sort=True)
        below_lines = below.splitlines()
        next_heading = next((i for i, line in enumerate(below_lines) if HEADING.fullmatch(line.strip())), len(below_lines))
        below = '\n'.join(below_lines[:next_heading])
        notes = {}
        for match in re.finditer(r'(?ms)^\s*\((\d{1,2})\)\s*(.*?)(?=^\s*\(\d{1,2}\)|\Z)', below):
            notes[match[1]] = tidy(match[2])[:650]
        for record in table_specs(table, words, heading, default, notes):
            yield {**record, 'table': table_index, 'page': page.number + 1}


def table_specs(table, words, heading, default, notes):
    grid = table.extract()
    for header_row, raw in enumerate(grid[:5]):
        labels = [NOTE_MARK.sub('', tidy(cell)).strip().upper() for cell in raw]
        columns = {i: label.split() for i, label in enumerate(labels)
                   if label and set(label.split()) <= LIMIT_HEADERS.keys()}
        if columns and 'UNIT' in labels:
            break
    else:
        return
    header_names = [name for names in columns.values() for name in names]
    if len(header_names) != len(set(header_names)) or labels.count('UNIT') != 1:
        return
    unit_column = labels.index('UNIT')
    first_limit = min(columns)
    first_condition = next((i for i in range(first_limit) if 'CONDITION' in labels[i]), first_limit)
    if not first_condition or unit_column <= max(columns):
        return
    positions = {}
    header_box = table.rows[header_row].bbox
    for word in box_words(words, header_box):
        name = NOTE_MARK.sub('', word[4])
        if name in header_names:
            if name in positions:
                return
            positions[name] = (word[0] + word[2]) / 2
    if set(positions) != set(header_names):
        return
    inherited = {}
    for row_index in range(header_row + 1, len(grid)):
        cells = table.rows[row_index].cells
        raw = grid[row_index]
        if len(raw) != len(labels):
            continue
        values = [tidy(cell) for cell in raw]
        for i in [*range(first_limit), unit_column]:
            if cells[i] is None and not values[i]:
                values[i] = inherited.get(i, '')
            else:
                inherited[i] = values[i]
        parameter = tidy(' '.join(values[:first_condition]))
        conditions = tidy(' '.join(values[first_condition:first_limit]))
        # A trailing subscript in the same cell is common in exported PDFs.
        conditions = re.sub(r'\b([VT])\s*(=\s*[^,;]+?)\s+(CC|DD|IN|A|J)(?=[,;]|$)',
                            r'\1\3 \2', conditions)
        unit = normalize(values[unit_column])
        if not parameter or not re.fullmatch(UNIT, unit):
            continue
        limits = {}
        for i, titles in columns.items():
            value = normalize(NOTE_MARK.sub('', values[i]).strip())
            if value in {'', '-', 'N/A'}:
                continue
            if not cells[i]:
                break
            by_position = limit_values(words, cells[i], titles, positions)
            if not by_position or list(by_position.values()) != value.split():
                break
            limits.update(by_position)
        else:
            if not limits:
                continue
            marks = set(NOTE_MARK.findall(' '.join([parameter, conditions, default, *raw_text(raw), *raw_text(grid[header_row])])))
            if marks - notes.keys():
                continue
            row_box = [round(float(x), 2) for x in table.rows[row_index].bbox]
            yield {'section': heading, 'row': row_index + 1, 'bbox': row_box, 'parameter': parameter,
                   'unit': unit, 'limits': limits, 'conditions': conditions, 'defaults': default,
                   'footnotes': [notes[key] for key in sorted(marks)]}


def box_words(words, box):
    left, top, right, bottom = box
    return sorted((word for word in words
                   if left <= (word[0] + word[2]) / 2 < right and top <= (word[1] + word[3]) / 2 < bottom),
                  key=lambda word: word[0])


def limit_values(words, box, titles, positions):
    result = {}
    for word in box_words(words, box):
        value = normalize(NOTE_MARK.sub('', word[4]))
        if value in {'', '-', 'N/A'}:
            continue
        center = (word[0] + word[2]) / 2
        title = min(titles, key=lambda name: abs(center - positions[name]))
        kind = LIMIT_HEADERS[title]
        if kind in result or not re.fullmatch(NUMBER, value) or abs(center - positions[title]) > 16:
            return {}
        result[kind] = value
    return result


def raw_text(cells):
    return [tidy(cell) for cell in cells if cell]


def evidence_text(record):
    result = [record['section'], f"PARAMETER: {record['parameter']}"]
    result.extend(f"{kind.upper()} {value} {record['unit']}" for kind, value in record['limits'].items())
    if record['conditions']:
        result.append('ROW CONDITIONS: ' + record['conditions'])
    if record['defaults']:
        result.append('TABLE DEFAULTS (row conditions take precedence): ' + record['defaults'])
    result.extend('FOOTNOTE: ' + note for note in record['footnotes'])
    return '\n'.join(result)
