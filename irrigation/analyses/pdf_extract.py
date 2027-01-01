"""Read the values inside an uploaded laboratory report (PDF text or text file).

The built-in analysis is local: it reads the text of the PDF (``pypdf``),
then picks the usual laboratory readings with simple patterns:

* soil report: pH eau, EC, organic matter, nitrogen, P2O5, K2O, CaO, MgO,
  limestone, Na2O, one column per sampling depth.
* water report: pH, conductivity (EC), total salts (TDS), hardness, nitrate,
  sodium, potassium, magnesium, calcium, chloride, bicarbonate, sulfate.

When the file has no readable text (a scanned image, for example), the result
is empty and the caller says so. Nothing is invented.
"""

from __future__ import annotations

import os
import re

MAX_PAGES = 20
MAX_CHARS = 200000

_NUMBER = r'\d+(?:[.,]\d+)?'
_MISSING = '—'

#: key, label (with unit), pattern; the value is the first group of the match.
SOIL_FIELDS = (
    ('ph', 'pH', r'pHeau\s+(%s)' % _NUMBER),
    ('ec', 'EC (dS/m)', r'EC \([^)]*\)\s*mmhos/cm\s+(%s)' % _NUMBER),
    ('om', 'Organic matter (%)', r'Matière organique\s*%%\s*(%s)' % _NUMBER),
    ('n', 'Nitrogen (ppm)', r'Azote minéral\s+mg/100\s*g\s+(%s)' % _NUMBER),
    ('p', 'P2O5 (ppm)', r'Phosphore Assim\.\s*P2O5\s+(%s)' % _NUMBER),
    ('k', 'K2O (ppm)', r'Potassium échang\.\s*K2O\s+(%s)' % _NUMBER),
    ('cao', 'CaO (ppm)', r'Calcium échang\.\s*CaO\s+(%s)' % _NUMBER),
    ('mgo', 'MgO (ppm)', r'Magnésium échang\.\s*MgO\s+(%s)' % _NUMBER),
    ('calcaire', 'Limestone (%)', r'Calcaire total[^\n]*?(%s)' % _NUMBER),
    ('na', 'Na2O (mg/kg)', r'Sodium échang\.\s*Na2O\s+mg/Kg\s+(%s)' % _NUMBER),
)

WATER_FIELDS = (
    ('ph', 'pH', r'pH[^\n]*?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('ec', 'EC (dS/m)', r'Conductivité[^\n]*?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('tds', 'TDS (ppm)', r'Salinité[^\n]*?g/l[^\n]*?(%s)' % _NUMBER),
    ('hardness', 'Hardness (mg/L)',
     r'AUTRES PARAMETRES[\s\S]*?NM ISO 8467\s*:\s*2012\s*\n\s*(%s)' % _NUMBER),
    ('nitrate', 'Nitrate NO3 (ppm)',
     r'Nitrates\s*NO3-[\s\S]{0,200}?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('sodium', 'Sodium (mg/L)',
     r'Sodium\s+Na\+[\s\S]{0,200}?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('potassium', 'Potassium (mg/L)',
     r'Potassium\s+K\+[\s\S]{0,200}?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('magnesium', 'Magnesium (mg/L)',
     r'Magnésium\s+Mg2\+[\s\S]{0,200}?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('calcium', 'Calcium (mg/L)',
     r'Calcium\s+Ca2\+[\s\S]{0,200}?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('chloride', 'Chloride (mg/L)',
     r'Chlorures\s*Cl-[\s\S]{0,200}?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('bicarbonate', 'Bicarbonate (mg/L)',
     r'Bicarbonates\s+HCO3-[\s\S]{0,200}?:\s*\d{4}\s+(%s)' % _NUMBER),
    ('sulfate', 'Sulfate (mg/L)',
     r'Sulfates\s+SO42-[\s\S]{0,200}?:\s*\d{4}\s+(%s)' % _NUMBER),
)

#: The readings shown in the short summary line of a report.
SOIL_BRIEF = ('ph', 'ec', 'om', 'n', 'p', 'k')
WATER_BRIEF = ('ph', 'ec', 'tds', 'hardness', 'nitrate')


def read_text(path):
    """The plain text of a PDF or a text file, or an empty string."""
    extension = os.path.splitext(path or '')[1].lower()
    if extension in ('.txt', '.csv'):
        try:
            with open(path, encoding='utf-8', errors='ignore') as handle:
                return handle.read(MAX_CHARS)
        except OSError:
            return ''
    if extension != '.pdf':
        return ''
    try:
        from pypdf import PdfReader
    except ImportError:
        return ''
    try:
        reader = PdfReader(path)
        parts = []
        for page in reader.pages[:MAX_PAGES]:
            parts.append(page.extract_text() or '')
            if sum(len(part) for part in parts) > MAX_CHARS:
                break
        return '\n'.join(parts)
    except Exception:
        return ''


def _number(pattern, text):
    match = re.search(pattern, text)
    if not match:
        return None
    try:
        return float(match.group(1).replace(',', '.'))
    except ValueError:
        return None


def _fmt(value):
    if value is None:
        return _MISSING
    text = ('%.3f' % round(float(value), 3)).rstrip('0').rstrip('.')
    return text or '0'


def _date(text, pattern):
    match = re.search(pattern, text)
    if not match:
        return ''
    return '%s-%s-%s' % (match.group(3), match.group(2), match.group(1))


def _parse_soil(text):
    """One sample per 'pHeau' block, with its depth, date and readings."""
    starts = [match.start() for match in
              re.finditer(r'pHeau\s+' + _NUMBER, text)]
    samples = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(text)
        chunk = text[start:end]
        values = {}
        for key, _label, pattern in SOIL_FIELDS:
            value = _number(pattern, chunk)
            if value is not None:
                values[key] = value
        if values.get('n') is not None:
            values['n'] = round(values['n'] * 10.0, 2)  # mg/100 g -> ppm
        depth = re.search(r'Prof\. prélèv\.\s*:\s*([^\n]+)', chunk)
        lab_no = re.search(r'N° Labo\.\s*:\s*(\S+)', chunk)
        samples.append({
            'depth': (depth.group(1).strip() if depth else ''),
            'date': _date(chunk, r'Date\. prélèv\.\s*:\s*(\d{2})/(\d{2})/(\d{4})'),
            'lab_no': lab_no.group(1).strip() if lab_no else '',
            'values': values,
        })
    return samples


def _parse_water(text):
    values = {}
    for key, _label, pattern in WATER_FIELDS:
        value = _number(pattern, text)
        if value is not None:
            values[key] = value
    if values.get('ec') is not None:
        values['ec'] = round(values['ec'] / 1000.0, 3)  # µs/cm -> dS/m
    if values.get('tds') is not None:
        values['tds'] = round(values['tds'] * 1000.0, 1)  # g/l -> ppm
    if values.get('hardness') is not None:
        values['hardness'] = round(values['hardness'] * 10.0, 1)  # °f -> mg/L
    code = re.search(r'Code échantillon\.\s*:\s*(\S+)', text)
    return [{
        'depth': '',
        'date': _date(text, r'Edité\s+à\s+Fès,\s*le\s*:\s*(\d{2})/(\d{2})/(\d{4})'),
        'lab_no': code.group(1).strip() if code else '',
        'values': values,
    }]


def _rows_and_meta(samples, fields, brief_keys):
    columns = []
    for index, sample in enumerate(samples, 1):
        columns.append(sample.get('depth') or 'Sample %d' % index)

    rows = []
    for key, label, _pattern in fields:
        cells = [_fmt(sample['values'].get(key)) for sample in samples]
        if any(cell != _MISSING for cell in cells):
            rows.append({'label': label, 'cells': cells})

    meta_rows = []
    if any(sample.get('date') for sample in samples):
        meta_rows.append({'label': 'Sampling date',
                          'cells': [sample.get('date') or _MISSING
                                    for sample in samples]})
    if any(sample.get('lab_no') for sample in samples):
        meta_rows.append({'label': 'Laboratory no.',
                          'cells': [sample.get('lab_no') or _MISSING
                                    for sample in samples]})

    values = {}
    for key, _label, _pattern in fields:
        found = [sample['values'][key] for sample in samples
                 if sample['values'].get(key) is not None]
        if found:
            values[key] = sum(found) / len(found)

    labels = {key: label for key, label, _pattern in fields}
    brief = ' · '.join(
        '%s: %s' % (labels[key], _fmt(values[key]))
        for key in brief_keys if key in values)

    return {
        'columns': columns,
        'rows': meta_rows + rows,
        'values': values,
        'brief': brief,
    }


def extract(path):
    """Read one report file and return its kind, table rows and values."""
    text = read_text(path)
    result = {'kind': None, 'text_chars': len(text.strip()),
              'columns': [], 'rows': [], 'values': {}, 'samples': [],
              'brief': ''}
    if not text.strip():
        return result

    if re.search(r'pHeau\s+' + _NUMBER, text):
        samples = _parse_soil(text)
        result.update(_rows_and_meta(samples, SOIL_FIELDS, SOIL_BRIEF))
        result.update(kind='soil', samples=samples)
    elif re.search(r'Conductivité|BA-D.EAU|Nature d.échantillon', text):
        samples = _parse_water(text)
        result.update(_rows_and_meta(samples, WATER_FIELDS, WATER_BRIEF))
        result.update(kind='water', samples=samples)
    return result
