"""Extract electrical specification rows with their original PDF positions."""

import re

from ..tools.datasheet_values import INTERVAL, NUMBER, UNIT, normalize, restore_condition_symbols

VERSION = 3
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
    from .onnx_runtime import pdf_module
    pymupdf = pdf_module()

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
    headers = {}
    for header_row, raw in enumerate(grid[:5]):
        labels = [NOTE_MARK.sub('', tidy(cell)).strip().upper() for cell in raw]
        columns = {i: label.split() for i, label in enumerate(labels)
                   if label and set(label.split()) <= LIMIT_HEADERS.keys()}
        headers.update((i, label) for i, label in enumerate(labels) if label)
        if columns and 'UNIT' in headers.values():
            break
    else:
        return
    units = [i for i, label in headers.items() if label == 'UNIT']
    if len(units) != 1:
        return
    unit_column, = units
    first_limit = min(columns)
    first_condition = next((i for i in range(first_limit)
                            if 'CONDITION' in headers.get(i, '') or headers.get(i) in {'FROM (INPUT)', 'LOAD CAPACITANCE'}),
                           first_limit)
    if not first_condition or unit_column <= max(columns):
        return
    groups = limit_groups(table, grid, header_row, columns, words, default)
    if not groups:
        return
    inherited = {}
    for row_index in range(header_row + 1, len(grid)):
        row = table.rows[row_index]
        cells = row.cells
        raw = grid[row_index]
        if len(raw) != len(labels):
            continue
        values = [tidy(cell) for cell in raw]
        for i in [*range(first_limit), unit_column]:
            if cells[i] is None and not values[i]:
                value, bottom = inherited.get(i, ('', 0))
                if row.bbox[1] < bottom - 0.01:
                    values[i] = value
            else:
                inherited[i] = (values[i], cells[i][3] if cells[i] else row.bbox[3])
        parameter = tidy(' '.join(values[:first_condition]))
        condition_cells = []
        for i in range(first_condition, first_limit):
            value = values[i]
            if not value:
                continue
            label = headers.get(i, '').replace(' ', '')
            if label in {'VCC', 'VDD', 'VS', 'VIN', 'VOUT'}:
                if re.fullmatch(NUMBER, normalize(value)):
                    value += ' V'
                value = f'{label} = {value}'
            condition_cells.append(value)
        conditions = ', '.join(condition_cells) if first_condition < first_limit - 1 else ' '.join(condition_cells)
        # A trailing subscript in the same cell is common in exported PDFs.
        conditions = restore_condition_symbols(conditions)
        unit = normalize(values[unit_column])
        if not parameter or not re.fullmatch(UNIT, unit):
            continue
        for scope, grouped_cells in groups.items():
            limits = row_limits(values, cells, grouped_cells, words)
            if not limits:
                continue
            group_conditions = ', '.join(filter(None, (conditions, *scope)))
            relevant = [*range(first_limit), unit_column, *grouped_cells]
            marks = set(NOTE_MARK.findall(' '.join([parameter, group_conditions, default,
                       *(raw[i] or '' for i in relevant), *(grid[header_row][i] or '' for i in relevant)])))
            if marks - notes.keys():
                continue
            row_box = [round(float(x), 2) for x in row.bbox]
            yield {'section': heading, 'row': row_index + 1, 'bbox': row_box, 'parameter': parameter,
                   **({'group':min(grouped_cells)} if scope else {}),
                   'unit': unit, 'limits': limits, 'conditions': group_conditions, 'defaults': default,
                   'footnotes': [notes[key] for key in sorted(marks)]}


def limit_groups(table, grid, header_row, columns, words, default):
    """Bind limit labels to their physical header cell and enclosing conditions."""
    groups = {}
    for index, titles in columns.items():
        box = table.rows[header_row].cells[index]
        if not box:
            return {}
        center = (box[0] + box[2]) / 2
        scope = []
        for i in range(header_row):
            for parent, raw in zip(table.rows[i].cells, grid[i]):
                label = tidy(raw)
                if parent and parent[0] <= center < parent[2] and label:
                    label = re.sub(r'(?<=\d)\s+C(?=\s+to\s+[+-]?\d+\s*°C)', '°C', label, flags=re.I)
                    if (INTERVAL.search(normalize(label)) and '°' in label and re.search(r'free.air|ambient', default, re.I)
                            and not re.search(r'\bT\s*_?[AJ]\s*=', label, re.I)):
                        label = 'TA = ' + label
                    scope.append(label)
        positions = [(NOTE_MARK.sub('', word[4]), (word[0] + word[2]) / 2)
                     for word in box_words(words, box) if NOTE_MARK.sub('', word[4]) in LIMIT_HEADERS]
        if [name for name, _ in positions] != titles:
            return {}
        group = groups.setdefault(tuple(scope), {})
        if set(titles) & {name for prior in group.values() for name in prior}:
            return {}
        group[index] = dict(positions)
    return groups


def row_limits(values, cells, group, words):
    limits = {}
    for i, positions in group.items():
        value = normalize(NOTE_MARK.sub('', values[i]).strip())
        if value in {'', '-', 'N/A'}:
            continue
        if not cells[i]:
            return {}
        by_position = limit_values(words, cells[i], positions, positions)
        if not by_position or list(by_position.values()) != value.split():
            return {}
        limits.update(by_position)
    return limits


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


def evidence_text(record):
    result = [record['section'], f"PARAMETER: {record['parameter']}"]
    result.extend(f"{kind.upper()} {value} {record['unit']}" for kind, value in record['limits'].items())
    if record['conditions']:
        result.append('ROW CONDITIONS: ' + record['conditions'])
    if record['defaults']:
        result.append('TABLE DEFAULTS (row conditions take precedence): ' + record['defaults'])
    result.extend('FOOTNOTE: ' + note for note in record['footnotes'])
    return '\n'.join(result)
