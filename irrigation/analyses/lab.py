"""The laboratory-report collection of a project: ``project.analyses[]``.

One document is one report as the laboratory delivered it: the client and
sample header, one block of values per sampling depth, the laboratory's own
interpretation and its fertilisation plan.  The parameters follow the Agrilabo
soil sheet (acido-basic status, major elements, salinity, humus, texture,
dissolved salts, trace elements), so a report can be entered or read back
field by field instead of being reduced to pH / EC / N / P / K.

The collection is embedded in the project document, like ``project.followup``;
``irrigation/storage.py`` explains the two-collection (user / project) model.

    project.analyses[] {
        id, lab, report_no, date,
        client  {name, code, address},
        parcel  {reference, location, area_ha, culture, previous_culture, gps},
        sample  {nature, mode, sampled_by},
        samples [{depth, lab_no, values: {<field key>: number | text}}],
        interpretation [paragraph, ...],
        plan    [{stage, nutrient, quantity}],
        notes, created_at, created_by
    }
"""

from __future__ import annotations

import datetime

from irrigation.extensions import mongo

#: Key of the collection on the project document.
KEY = 'analyses'

#: Sampling depths a report can carry, in the order the sheet prints them.
DEPTHS = ('0-30', '30-60', '60-90')

#: The parameter groups of the sheet, each with its fields.
#: A field value is a number when the laboratory printed one, the printed
#: text otherwise (``Traces``), and ``None`` when it was left empty.
GROUPS = (
    {
        'key': 'acido_basique',
        'label': 'Acido-basic status',
        'label_fr': 'Statut acido-basique',
        'label_ar': 'مقياس الحموضة والقاعدية',
        'fields': (
            {'key': 'ph_water', 'label': 'pH eau', 'label_ar': 'pH الماء', 'unit': ''},
            {'key': 'ph_kcl', 'label': 'pH KCl', 'label_ar': 'pH كلور البوتاسيوم', 'unit': ''},
            {'key': 'calcaire_total', 'label': 'Calcaire total', 'label_ar': 'الكلس الكلي', 'unit': '%'},
            {'key': 'calcaire_actif', 'label': 'Calcaire actif', 'label_ar': 'الكلس النشط', 'unit': '%'},
        ),
    },
    {
        'key': 'majeurs',
        'label': 'Major elements',
        'label_fr': 'Éléments majeurs',
        'label_ar': 'العناصر الغذائية الكبرى',
        'fields': (
            {'key': 'p2o5', 'label': 'Phosphore assimilable P2O5', 'label_ar': 'الفوسفور', 'unit': 'ppm'},
            {'key': 'k2o', 'label': 'Potassium échangeable K2O', 'label_ar': 'البوتاسيوم', 'unit': 'ppm'},
            {'key': 'cao', 'label': 'Calcium échangeable CaO', 'label_ar': 'الكالسيوم', 'unit': 'ppm'},
            {'key': 'mgo', 'label': 'Magnésium échangeable MgO', 'label_ar': 'المغنيزيوم', 'unit': 'ppm'},
        ),
    },
    {
        'key': 'salinite',
        'label': 'Salinity',
        'label_fr': 'Salinité',
        'label_ar': 'الملوحة',
        'fields': (
            {'key': 'ec', 'label': 'EC (extrait 1/5)', 'label_ar': 'الملوحة', 'unit': 'mmhos/cm'},
            {'key': 'na2o', 'label': 'Sodium échangeable Na2O', 'label_ar': 'الصوديوم', 'unit': 'mg/kg'},
        ),
    },
    {
        'key': 'humus',
        'label': 'Humus and nitrogen',
        'label_fr': "Taux d'humus",
        'label_ar': 'الآزوت والمادة العضوية',
        'fields': (
            {'key': 'n_min', 'label': 'Azote minéral', 'label_ar': 'الآزوت المعدني', 'unit': 'mg/100 g'},
            {'key': 'om', 'label': 'Matière organique', 'label_ar': 'المادة العضوية', 'unit': '%'},
        ),
    },
    {
        'key': 'texture',
        'label': 'Texture',
        'label_fr': 'Texture',
        'label_ar': 'التوزيع الحجمي',
        'fields': (
            {'key': 'clay', 'label': 'Argile', 'label_ar': 'الطين', 'unit': '%'},
            {'key': 'silt_fine', 'label': 'Limon fin', 'label_ar': 'الطمي الناعم', 'unit': '%'},
            {'key': 'silt_coarse', 'label': 'Limon grossier', 'label_ar': 'الطمي الخشن', 'unit': '%'},
            {'key': 'silt_total', 'label': 'Limons totaux', 'label_ar': 'الطمي الكلي', 'unit': '%'},
            {'key': 'sand_fine', 'label': 'Sable fin', 'label_ar': 'الرمل الناعم', 'unit': '%'},
            {'key': 'sand_coarse', 'label': 'Sable grossier', 'label_ar': 'الرمل الخشن', 'unit': '%'},
            {'key': 'sand_total', 'label': 'Sables totaux', 'label_ar': 'الرمل الكلي', 'unit': '%'},
        ),
    },
    {
        'key': 'sels',
        'label': 'Dissolved salts',
        'label_fr': 'Sels dissous',
        'label_ar': 'الأملاح المذابة',
        'fields': (
            {'key': 'cl', 'label': 'Chlorures Cl-', 'label_ar': 'الكلور', 'unit': 'mg/100 g'},
            {'key': 'ca', 'label': 'Calcium soluble Ca++', 'label_ar': 'الكالسيوم الذائب', 'unit': 'mg/100 g'},
            {'key': 'mg', 'label': 'Magnésium soluble Mg++', 'label_ar': 'المغنيزيوم الذائب', 'unit': 'mg/100 g'},
            {'key': 'na', 'label': 'Sodium soluble Na+', 'label_ar': 'الصوديوم الذائب', 'unit': 'mg/100 g'},
            {'key': 'k', 'label': 'Potassium soluble K+', 'label_ar': 'البوتاسيوم الذائب', 'unit': 'mg/100 g'},
            {'key': 'hco3', 'label': 'Bicarbonates HCO3-', 'label_ar': 'البيكربونات', 'unit': 'mg/100 g'},
            {'key': 'so4', 'label': 'Sulfates SO4--', 'label_ar': 'الكبريتات', 'unit': 'mg/100 g'},
        ),
    },
    {
        'key': 'oligo',
        'label': 'Trace elements',
        'label_fr': 'Oligo-éléments',
        'label_ar': 'العناصر الغذائية الدقيقة',
        'fields': (
            {'key': 'cu', 'label': 'Cuivre Cu', 'label_ar': 'النحاس', 'unit': 'ppm'},
            {'key': 'zn', 'label': 'Zinc Zn', 'label_ar': 'الزنك', 'unit': 'ppm'},
            {'key': 'fe', 'label': 'Fer Fe', 'label_ar': 'الحديد', 'unit': 'ppm'},
            {'key': 'mn', 'label': 'Manganèse Mn', 'label_ar': 'المنغنيز', 'unit': 'ppm'},
        ),
    },
)

#: Every field of the sheet, by key, with its group.
FIELDS = {
    field['key']: field
    for group in GROUPS
    for field in group['fields']
}


# ---------------------------------------------------------------------------
# Reading and writing the collection
# ---------------------------------------------------------------------------
def records(project):
    """The reports of a project, newest sampling date first."""
    raw = project.get(KEY)
    reports = ([dict(report) for report in raw if isinstance(report, dict)]
               if isinstance(raw, list) else [])
    return sorted(reports, key=lambda report: (report.get('date') or '',
                                               report.get('id') or 0),
                  reverse=True)


def save(project_id, project, reports):
    mongo.db.projects.update_one({'id': project_id}, {'$set': {KEY: reports}})
    project[KEY] = reports


def next_id(reports):
    used = [report['id'] for report in reports
            if isinstance(report.get('id'), int)]
    return (max(used) + 1) if used else 1


# ---------------------------------------------------------------------------
# Form parsing
# ---------------------------------------------------------------------------
def _text(form, name):
    return (form.get(name) or '').strip()


def _number(form, name):
    return _value(_text(form, name))


def _value(raw):
    """A printed value: a number when it is one, the text otherwise, else None."""
    raw = (raw or '').strip()
    if not raw or raw in ('—', '-'):
        return None
    try:
        return float(raw.replace(',', '.').replace(' ', ''))
    except ValueError:
        return raw


def parse_values(form, depth):
    """The values of one depth block, keyed by field, ``None`` when empty."""
    return {key: _number(form, 'val__%s__%s' % (depth, key)) for key in FIELDS}


def _has_values(values):
    return any(value not in (None, '') for value in values.values())


def parse_interpretation(raw):
    """The laboratory commentary: one paragraph per line."""
    return [line.strip() for line in (raw or '').splitlines() if line.strip()]


def parse_plan(raw):
    """The fertilisation plan: ``stage | nutrient | quantity`` per line."""
    rows = []
    for line in (raw or '').splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split('|')]
        parts += [''] * (3 - len(parts))
        rows.append({'stage': parts[0], 'nutrient': parts[1],
                     'quantity': parts[2]})
    return rows


def build_report(form, report_id, created_by=''):
    """One report from the submitted form; ``None`` when it holds no value."""
    samples = []
    for depth in DEPTHS:
        values = parse_values(form, depth)
        lab_no = _text(form, 'labno__%s' % depth)
        if not lab_no and not _has_values(values):
            continue
        samples.append({'depth': depth, 'lab_no': lab_no, 'values': values})

    if not samples:
        return None

    return {
        'id': report_id,
        'lab': _text(form, 'lab_name'),
        'report_no': _text(form, 'report_no'),
        'date': _date(form, 'date'),
        'client': {
            'name': _text(form, 'client_name'),
            'code': _text(form, 'client_code'),
            'address': _text(form, 'client_address'),
        },
        'parcel': {
            'reference': _text(form, 'parcel_ref'),
            'location': _text(form, 'parcel_location'),
            'area_ha': _number(form, 'area_ha'),
            'culture': _text(form, 'culture'),
            'previous_culture': _text(form, 'previous_culture'),
            'gps': _text(form, 'gps'),
        },
        'sample': {
            'nature': _text(form, 'nature') or 'Sol',
            'mode': _text(form, 'sampling_mode'),
            'sampled_by': _text(form, 'sampled_by'),
        },
        'samples': samples,
        'interpretation': parse_interpretation(form.get('interpretation')),
        'plan': parse_plan(form.get('plan')),
        'notes': _text(form, 'notes'),
        'created_at': datetime.datetime.now().replace(microsecond=0).isoformat(sep=' '),
        'created_by': created_by,
    }


def _date(form, name):
    raw = _text(form, name)
    if not raw:
        return datetime.date.today().isoformat()
    try:
        return datetime.date.fromisoformat(raw[:10]).isoformat()
    except ValueError:
        return datetime.date.today().isoformat()


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------
def fmt(value):
    """A printed value, trimmed: 2134.0 -> 2134, 4.55 -> 4.55, Traces -> Traces."""
    if value is None:
        return '—'
    if isinstance(value, str):
        return value or '—'
    text = ('%.2f' % value).rstrip('0').rstrip('.')
    return text or '0'


def report_tables(report):
    """The value blocks of a report, one table per group, one column per depth."""
    samples = report.get('samples') or []
    tables = []
    for group in GROUPS:
        rows = []
        for field in group['fields']:
            cells = [fmt((sample.get('values') or {}).get(field['key']))
                     for sample in samples]
            if all(cell == '—' for cell in cells):
                continue
            rows.append({'label': field['label'], 'label_ar': field['label_ar'],
                         'unit': field['unit'], 'cells': cells})
        if rows:
            tables.append({'label': group['label'], 'label_fr': group['label_fr'],
                           'label_ar': group['label_ar'], 'rows': rows})
    return tables


def depth_label(depth):
    return '%s cm' % depth


def decorate(report):
    """A report ready for the page: its tables and its depth labels."""
    decorated = dict(report)
    decorated['tables'] = report_tables(report)
    decorated['depths'] = [{'depth': sample.get('depth'),
                            'label': depth_label(sample.get('depth') or ''),
                            'lab_no': sample.get('lab_no') or '—'}
                           for sample in (report.get('samples') or [])]
    return decorated
