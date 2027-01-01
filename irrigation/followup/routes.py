"""Follow Up tab: track the growth of trees/crops over time.

Sub-sections (after Report):
  1. Soil analysis on every Sector/Zone
  2. Water analysis on every water point
  3. History of Visit
  4. Visit: photo of tree/crop + timestamp + notes (audio + text)
  5. Suggest what is needed for the soil according to the plants
  6. Yearly Planning: the activities planned for the year, by date and zone
  7. Lab Analyses: the soil laboratory reports and the water analyses

The records are kept on the project document, under ``project.followup``::

    followup.soil[]   {id, date, sector, zone, ph, ec, om, n, p, k, notes}
    followup.water[]  {id, date, source, ph, ec, tds, hardness, nitrate, notes}
    followup.visits[] {id, date, sector, zone, plant, notes, photo, audio}
    followup.yearly[] {id, date, sector, zone, activity, notes}

The visit photo and its audio note are stored under ``uploads/followup/<id>/``
and served by the application's own ``auth.uploaded_file`` route.
"""

from __future__ import annotations

import datetime
import os

from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, url_for)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from irrigation.access import require_project
from irrigation.analyses import lab as lab_data
from irrigation.analyses import pdf_extract
from irrigation.extensions import mongo

followup_bp = Blueprint('followup', __name__, url_prefix='/followup')

SECTIONS = ('soil', 'water', 'history', 'visit', 'suggest', 'yearly', 'lab')

PHOTO_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp', '.gif')
AUDIO_EXTENSIONS = ('.webm', '.mp3', '.wav', '.ogg', '.m4a', '.mp4', '.aac')


# ---------------------------------------------------------------------------
# Project and record helpers
# ---------------------------------------------------------------------------
def _project_or_redirect(project_id):
    project = require_project(project_id)
    if not project:
        return None
    project['_id'] = str(project['_id'])
    return project


def _records(project):
    """The project's follow-up records, one list per section."""
    raw = project.get('followup')
    if not isinstance(raw, dict):
        raw = {}
    data = {}
    for key in ('soil', 'water', 'visits', 'yearly'):
        value = raw.get(key)
        data[key] = ([dict(record) for record in value if isinstance(record, dict)]
                     if isinstance(value, list) else [])
    return data


def _save(project_id, project, data):
    mongo.db.projects.update_one({'id': project_id}, {'$set': {'followup': data}})
    project['followup'] = data


def _next_id(records):
    used = [record['id'] for record in records
            if isinstance(record.get('id'), int)]
    return (max(used) + 1) if used else 1


def _zones(project):
    """Every zone of the project, with its sector, as a flat list."""
    zones = []
    for sector in project.get('sectors') or []:
        if not isinstance(sector, dict):
            continue
        sector_name = (sector.get('short_name') or sector.get('name_en')
                       or sector.get('name') or 'Sector %s' % sector.get('id'))
        for zone in sector.get('zones') or []:
            if not isinstance(zone, dict):
                continue
            zone_name = (zone.get('short_name') or zone.get('name_en')
                         or zone.get('name') or 'Zone %s' % zone.get('id'))
            zones.append({
                'sector_id': sector.get('id'),
                'sector': sector_name,
                'zone_id': zone.get('id'),
                'zone': zone_name,
                'label': '%s — %s' % (sector_name, zone_name),
            })
    return zones


def _water_points(project):
    spec = project.get('spec') or {}
    sources = spec.get('water_sources')
    if sources is None:
        sources = project.get('water') or []
    points = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        name = (source.get('name') or source.get('name_ar')
                or 'Water point %s' % source.get('id'))
        points.append({'id': source.get('id'), 'name': name,
                       'type': source.get('type') or 'other'})
    return points


def _plants(project):
    """The crops planted on the project: {name: {'trees': n, 'zones': [...]}}."""
    found = {}
    for sector in project.get('sectors') or []:
        if not isinstance(sector, dict):
            continue
        sector_name = (sector.get('short_name') or sector.get('name_en')
                       or sector.get('name') or '')
        for zone in sector.get('zones') or []:
            if not isinstance(zone, dict):
                continue
            zone_name = (zone.get('short_name') or zone.get('name_en')
                         or zone.get('name') or '')
            label = ' — '.join(part for part in (sector_name, zone_name) if part)
            for row in zone.get('rows') or []:
                if not isinstance(row, dict):
                    continue
                for tree in row.get('trees') or []:
                    if not isinstance(tree, dict):
                        continue
                    name = (tree.get('variety_en') or tree.get('variety')
                            or tree.get('name') or 'Culture')
                    name = str(name).strip() or 'Culture'
                    entry = found.setdefault(name, {'trees': 0, 'zones': []})
                    entry['trees'] += 1
                    if label and label not in entry['zones']:
                        entry['zones'].append(label)
    return found


# ---------------------------------------------------------------------------
# Form helpers
# ---------------------------------------------------------------------------
def _text(name):
    return (request.form.get(name) or '').strip()


def _number(name):
    raw = (request.form.get(name) or '').strip().replace(',', '.')
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _date(name):
    raw = (request.form.get(name) or '').strip()
    if not raw:
        return datetime.date.today().isoformat()
    try:
        return datetime.date.fromisoformat(raw[:10]).isoformat()
    except ValueError:
        return datetime.date.today().isoformat()


def _timestamp(name):
    raw = (request.form.get(name) or '').strip()
    if not raw:
        return datetime.datetime.now().replace(microsecond=0).isoformat(sep=' ')
    try:
        return datetime.datetime.fromisoformat(raw.replace('Z', '')).replace(
            microsecond=0).isoformat(sep=' ')
    except ValueError:
        return datetime.datetime.now().replace(microsecond=0).isoformat(sep=' ')


def _option_value(raw):
    """``'sector:zone'`` -> ``(sector_id, zone_id)``; an id alone stays a zone."""
    raw = (raw or '').strip()
    if not raw:
        return None, None

    def _int(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    if ':' in raw:
        sector_part, zone_part = raw.split(':', 1)
        return _int(sector_part), _int(zone_part)
    return None, _int(raw)


def _zone_label(zones, sector_id, zone_id):
    for zone in zones:
        if zone['zone_id'] == zone_id and (sector_id is None
                                           or zone['sector_id'] == sector_id):
            return zone['sector'], zone['zone']
    return '', ''


def _save_media(project_id, record_id, field, upload, allowed):
    """Store one uploaded photo/audio clip; returns its path inside uploads."""
    if upload is None or not getattr(upload, 'filename', ''):
        return None
    extension = os.path.splitext(upload.filename)[1].lower()
    if extension not in allowed:
        return None
    folder = os.path.join(current_app.config.get('UPLOAD_FOLDER', 'uploads'),
                          'followup', str(project_id))
    os.makedirs(folder, exist_ok=True)
    filename = 'visit_%s_%s%s' % (record_id, field, extension)
    upload.save(os.path.join(folder, filename))
    return 'followup/%s/%s' % (project_id, filename)


def _remove_media(record):
    root = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    for key in ('photo', 'audio'):
        path = record.get(key)
        if not path:
            continue
        try:
            os.remove(os.path.join(root, path))
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 5. Suggestions: what the soil needs, according to the plants
# ---------------------------------------------------------------------------
#: pH window and the N / P / K appetite of the usual crops.
PLANT_PROFILES = (
    (('olive', 'olivier', 'زيتون'),
     {'ph': (6.5, 8.0), 'n': 'Low', 'p': 'Medium', 'k': 'High',
      'advice': 'Olive tolerates poor soil; keep potassium up for the fruit '
                'and avoid excess nitrogen.'}),
    (('citrus', 'orange', 'clementine', 'lemon', 'citron', 'برتقال', 'ليمون'),
     {'ph': (5.5, 7.0), 'n': 'High', 'p': 'Medium', 'k': 'High',
      'advice': 'Citrus needs nitrogen split over the season; watch for lime '
                'induced chlorosis above pH 7.'}),
    (('almond', 'amandier', 'لوز'),
     {'ph': (6.0, 8.0), 'n': 'Medium', 'p': 'Medium', 'k': 'Medium',
      'advice': 'Almond is sensitive to waterlogging; keep the soil drained '
                'and boron in the normal range.'}),
    (('vine', 'grape', 'vigne', 'عنب'),
     {'ph': (6.0, 7.5), 'n': 'Low', 'p': 'Medium', 'k': 'High',
      'advice': 'Vine: moderate nitrogen, generous potassium for sugar and '
                'colour.'}),
    (('fig', 'figuier', 'تين'),
     {'ph': (6.0, 7.8), 'n': 'Low', 'p': 'Medium', 'k': 'Medium',
      'advice': 'Fig copes with poor soil; compost and potassium are enough.'}),
    (('apple', 'pommier', 'تفاح'),
     {'ph': (6.0, 7.0), 'n': 'High', 'p': 'Medium', 'k': 'High',
      'advice': 'Apple needs regular nitrogen and potassium; mulch to keep '
                'the root zone cool.'}),
    (('pomegranate', 'grenadier', 'رمان'),
     {'ph': (6.0, 7.5), 'n': 'Medium', 'p': 'Medium', 'k': 'Medium',
      'advice': 'Pomegranate is tolerant; avoid heavy nitrogen which fruits '
                'soft.'}),
    (('date', 'palm', 'نخيل'),
     {'ph': (6.5, 8.5), 'n': 'Medium', 'p': 'Medium', 'k': 'High',
      'advice': 'Palm needs potassium and magnesium; it tolerates salinity '
                'better than most crops.'}),
    (('tomato', 'tomate', 'طماطم'),
     {'ph': (6.0, 7.0), 'n': 'High', 'p': 'High', 'k': 'High',
      'advice': 'Tomato is a heavy feeder; split nitrogen and keep calcium '
                'steady to prevent blossom-end rot.'}),
)

DEFAULT_PROFILE = {
    'ph': (6.0, 7.5), 'n': 'Medium', 'p': 'Medium', 'k': 'Medium',
    'advice': 'Keep the soil pH near neutral and feed according to the '
              'analysis below.',
}


def _profile_for(plant):
    name = str(plant or '').strip().lower()
    for keys, profile in PLANT_PROFILES:
        for key in keys:
            if key in name:
                return profile
    return DEFAULT_PROFILE


def _latest_soil(records):
    """Latest soil analysis per 'Sector — Zone' key."""
    latest = {}
    for record in sorted(records, key=lambda item: item.get('date') or ''):
        key = ' — '.join(part for part in (record.get('sector'),
                                           record.get('zone')) if part)
        latest[key] = record
    return latest


def _soil_notes(record, profile):
    """What the analysis says the soil is missing, for that plant."""
    if not record:
        return ['No soil analysis for this zone yet / لا يوجد تحليل تربة لهذه المنطقة']
    notes = []
    low, high = profile['ph']
    ph = record.get('ph')
    if ph is not None and ph < low:
        notes.append('pH %.1f is low: apply agricultural lime / الحموضة مرتفعة، أضف الكلس' % ph)
    elif ph is not None and ph > high:
        notes.append('pH %.1f is high: add organic matter or sulfur / القلوية مرتفعة، أضف المادة العضوية أو الكبريت' % ph)
    organic = record.get('om')
    if organic is not None and organic < 1.5:
        notes.append('Organic matter %.1f%% is low: add compost or manure / المادة العضوية منخفضة، أضف السماد العضوي' % organic)
    phosphorus = record.get('p')
    if phosphorus is not None and phosphorus < 20:
        notes.append('Phosphorus %g ppm is low: add TSP at planting / الفوسفور منخفض، أضف الفوسفات عند الغرس' % phosphorus)
    potassium = record.get('k')
    if potassium is not None and potassium < 150:
        notes.append('Potassium %g ppm is low: add potassium sulfate / البوتاسيوم منخفض، أضف كبريتات البوتاسيوم' % potassium)
    ec = record.get('ec')
    if ec is not None and ec > 2.0:
        notes.append('EC %.2f dS/m is high: leach with extra water and avoid chloride fertilisers / الملوحة مرتفعة' % ec)
    if not notes:
        notes.append('Soil is within range for this plant / التربة ضمن المدى المناسب')
    return notes


def _suggestions(project, records):
    zones = _zones(project)
    latest = _latest_soil(records['soil'])
    plants = _plants(project)
    rows = []
    for plant, entry in sorted(plants.items(), key=lambda item: (-item[1]['trees'], item[0])):
        profile = _profile_for(plant)
        analyses = []
        notes = []
        for label in entry['zones'] or ['']:
            record = latest.get(label)
            if record:
                analyses.append(record)
                notes.extend(_soil_notes(record, profile))
        if not entry['zones']:
            notes = _soil_notes(None, profile)
        rows.append({
            'plant': plant,
            'trees': entry['trees'],
            'zones': ', '.join(entry['zones']) or '—',
            'ph': '%.1f – %.1f' % profile['ph'],
            'n': profile['n'], 'p': profile['p'], 'k': profile['k'],
            'advice': profile['advice'],
            'notes': list(dict.fromkeys(notes))[:5],
            'analysed': len(analyses),
        })
    return zones, rows


# ---------------------------------------------------------------------------
# Laboratory reports, shown with the soil analyses
# ---------------------------------------------------------------------------
#: The readings of a laboratory report given its own column, one row per depth.
LAB_SOIL_COLUMNS = (
    ('ph_water', 'pH eau'),
    ('ec', 'EC (mmhos/cm)'),
    ('om', 'OM (%)'),
    ('p2o5', 'P2O5 (ppm)'),
    ('k2o', 'K2O (ppm)'),
)


def _lab_rows(project):
    """One row per sampling depth of every laboratory report of the project."""
    rows = []
    for report in lab_data.records(project):
        for sample in report.get('samples') or []:
            if not isinstance(sample, dict):
                continue
            values = sample.get('values') or {}
            rows.append({
                'id': report.get('id'),
                'date': report.get('date') or '—',
                'lab': report.get('lab') or '—',
                'report_no': report.get('report_no') or '—',
                'depth': lab_data.depth_label(sample.get('depth') or ''),
                'lab_no': sample.get('lab_no') or '—',
                'cells': [lab_data.fmt(values.get(key))
                          for key, _label in LAB_SOIL_COLUMNS],
            })
    return rows


def _upload_soil_rows(soil_records):
    """Rows of the soil analyses saved from an uploaded file, for the soil card."""
    rows = []
    for record in soil_records:
        if not record.get('upload_id'):
            continue
        values = {'ph_water': record.get('ph'), 'ec': record.get('ec'),
                  'om': record.get('om'), 'p2o5': record.get('p'),
                  'k2o': record.get('k')}
        depth = (record.get('depth') or '').strip()
        if depth.lower().endswith('cm'):
            depth = depth[:-2].strip()
        rows.append({
            'id': record.get('id'),
            'date': record.get('date') or '—',
            'lab': 'Uploaded file',
            'report_no': record.get('source_file') or '—',
            'depth': lab_data.depth_label(depth) if depth else '—',
            'lab_no': record.get('lab_no') or '—',
            'cells': [lab_data.fmt(values.get(key))
                      for key, _label in LAB_SOIL_COLUMNS],
        })
    return rows


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 7. Lab analyses: uploaded files and the built-in AI analysis
# ---------------------------------------------------------------------------
ANALYSIS_EXTENSIONS = ('.pdf', '.jpg', '.jpeg', '.png', '.webp',
                       '.xls', '.xlsx', '.csv', '.txt', '.doc', '.docx')

UPLOAD_KINDS = {'soil': 'Soil analysis', 'water': 'Water analysis'}


def _lab_uploads(project):
    """The analysis files uploaded on the project, newest first."""
    raw = project.get('lab_uploads')
    uploads = ([dict(item) for item in raw if isinstance(item, dict)]
               if isinstance(raw, list) else [])
    return sorted(uploads, key=lambda item: (item.get('uploaded_at') or '',
                                             item.get('id') or 0),
                  reverse=True)


def _save_lab_uploads(project_id, project, uploads):
    mongo.db.projects.update_one({'id': project_id},
                                 {'$set': {'lab_uploads': uploads}})
    project['lab_uploads'] = uploads


def _file_extract(item):
    """Read the uploaded file and return the values found inside it."""
    root = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    return pdf_extract.extract(os.path.join(root, item.get('file') or ''))


def _save_file_analysis(project_id, project, records, item):
    """Save the values read from one uploaded file as analysis records.

    A water file lands in ``followup.water[]`` (Water Analyses card), a soil
    file in ``followup.soil[]`` (Soil Analyses card), one record per sample.
    A new analysis of the same file replaces its old records.
    """
    extraction = _file_extract(item)
    kind = item.get('kind')
    if kind not in ('soil', 'water'):
        return []
    samples = [sample for sample in (extraction.get('samples') or [])
               if isinstance(sample, dict) and sample.get('values')]
    if not samples:
        return []
    upload_id = item.get('id')
    name = item.get('original_name') or item.get('file') or 'file'
    today = datetime.date.today().isoformat()
    note = 'Analysed from uploaded file / من الملف المرفوع: %s' % name
    kept = [record for record in records[kind]
            if record.get('upload_id') != upload_id]
    saved = []
    for sample in samples:
        values = sample.get('values') or {}
        if kind == 'water':
            keys = ('ph', 'ec', 'tds', 'hardness', 'nitrate')
        else:
            keys = ('ph', 'ec', 'om', 'n', 'p', 'k')
        if not any(values.get(key) is not None for key in keys):
            continue
        record = {'id': _next_id(kept), 'date': sample.get('date') or today,
                  'notes': note, 'upload_id': upload_id, 'source_file': name}
        for key in keys:
            record[key] = values.get(key)
        if kind == 'water':
            record['source_id'] = ''
            record['source'] = sample.get('lab_no') or name
        else:
            record['sector'] = ''
            record['zone'] = ''
            record['depth'] = sample.get('depth') or ''
            record['lab_no'] = sample.get('lab_no') or ''
        kept.append(record)
        saved.append(record)
    records[kind] = kept
    if saved:
        _save(project_id, project, records)
    return saved


def _extract_findings(item, extraction):
    """Findings that come from the text read inside one uploaded file."""
    from irrigation.analyses import scoring
    from irrigation.analyses.routes import _water_findings

    name = item.get('original_name') or item.get('file') or 'file'
    kind = item.get('kind')
    rows = [{'level': 'secondary',
             'text': 'File: %s (%s).' % (name, UPLOAD_KINDS.get(kind, kind))}]
    if not extraction.get('rows'):
        rows.append({'level': 'secondary',
                     'text': 'No text could be read from the file (scanned '
                             'document or image).'})
        return rows

    if extraction.get('brief'):
        rows.append({'level': 'secondary',
                     'text': 'Read from the file: %s.' % extraction['brief']})
    values = extraction.get('values') or {}
    if kind == 'water':
        parts = _water_findings(dict(values, source=name))
        alerts = [row for row in parts if row[0] in ('warning', 'danger')]
        for level, text in alerts:
            rows.append({'level': level, 'text': text})
        if not alerts:
            rows.append({'level': 'success',
                         'text': 'Water values are within the usual range.'})
    else:
        result = scoring.score_record(values)
        if result:
            rows.append({
                'level': result['tone'] if result['tone'] in (
                    'success', 'warning', 'danger', 'dark') else 'primary',
                'text': 'Soil score from the file: %.1f / 100 (%s). '
                        'Weakest: %s (%.0f%%).'
                        % (result['percent'], result['label'],
                           result['weakest']['label'],
                           result['weakest']['score_percent']),
            })
        for note in _soil_notes(values, DEFAULT_PROFILE):
            level = 'warning' if ' is low' in note or ' is high' in note else 'success'
            if note.startswith('Soil is within range'):
                continue
            rows.append({'level': level, 'text': 'From the file: %s' % note})
    return rows


def _ai_analysis(project, records, uploads, focus=None):
    """Built-in analysis: soil score, water findings and the uploaded files.

    With ``focus`` (one uploaded file), the analysis reads that file and the
    records of its kind (soil or water). Without it, it reads every uploaded
    file and every recorded analysis.
    """
    from irrigation.analyses import scoring
    from irrigation.analyses.routes import _water_findings, _worst

    kind = (focus or {}).get('kind')
    findings = []
    targets = [focus] if focus else list(uploads or [])
    extractions = []
    for item in targets:
        extraction = _file_extract(item)
        extractions.append(extraction)
        findings.extend(_extract_findings(item, extraction))
    focus_ext = extractions[0] if focus else None
    focus_values = (focus_ext or {}).get('values') or {}
    text_read = any(entry.get('rows') for entry in extractions)

    land = None
    score_rows = []
    if kind in (None, 'soil'):
        for record in sorted(records['soil'], key=lambda item: item.get('date') or ''):
            result = scoring.score_record(record)
            if not result:
                continue
            score_rows.append(result)
            if result['tone'] in ('warning', 'danger', 'dark'):
                label = ' — '.join(part for part in (record.get('sector'),
                                                     record.get('zone')) if part)
                findings.append({
                    'level': 'danger' if result['tone'] == 'dark' else result['tone'],
                    'text': '%s: soil score %.1f / 100 (%s). Weakest: %s '
                            '(%.0f%%).'
                            % (label or 'Zone', result['percent'], result['label'],
                               result['weakest']['label'],
                               result['weakest']['score_percent']),
                })

        if focus and focus_values:
            land = scoring.score_record(focus_values)
        if not land:
            land = scoring.classify(scoring.average([row['score'] for row in score_rows]))

    latest_water = {}
    if kind in (None, 'water'):
        for record in sorted(records['water'], key=lambda item: item.get('date') or ''):
            key = str(record.get('source_id') or record.get('source') or '')
            latest_water[key] = record
        for record in latest_water.values():
            parts = _water_findings(record)
            status = _worst(parts)
            if status in ('warning', 'danger'):
                name = record.get('source') or 'Water point'
                for level, text in parts:
                    if level == status:
                        findings.append({'level': level,
                                         'text': '%s: %s' % (name, text)})

    if kind in (None, 'soil') and not records['soil'] and not (
            focus and focus_values):
        findings.append({'level': 'secondary',
                         'text': 'No soil analysis recorded yet. Upload a soil '
                                 'report or add a soil analysis.'})
    if kind in (None, 'water') and not latest_water and not (
            focus and focus_values):
        findings.append({'level': 'secondary',
                         'text': 'No water analysis recorded yet. Upload a water '
                                 'report or add a water analysis.'})
    if targets:
        if text_read:
            findings.append({
                'level': 'secondary',
                'text': 'The built-in rules check the recorded values and the '
                        'text read from the uploaded files.',
            })
        else:
            findings.append({
                'level': 'secondary',
                'text': 'The built-in rules check the recorded values. No text '
                        'could be read from the uploaded files.',
            })
    if not focus and uploads:
        counts = {'soil': 0, 'water': 0}
        for item in uploads:
            if item.get('kind') in counts:
                counts[item['kind']] += 1
        findings.append({
            'level': 'secondary',
            'text': '%d file(s) uploaded: %d soil, %d water.'
                    % (len(uploads), counts['soil'], counts['water']),
        })

    result = {
        'generated_at': datetime.datetime.now().replace(
            microsecond=0).isoformat(sep=' '),
        'source': (focus or {}).get('original_name') or '',
        'result_kind': ((focus or {}).get('kind') or '') if focus else '',
        'columns': [],
        'rows': [],
        'land_percent': land['percent'] if land else None,
        'land_label': land['label'] if land else '',
        'land_tone': land['tone'] if land else 'secondary',
        'soil_count': len(records['soil']),
        'water_count': len(records['water']),
        'report_count': len(lab_data.records(project)),
        'upload_count': len(uploads),
        'findings': findings,
    }
    if focus:
        if focus_ext.get('rows'):
            result['columns'] = focus_ext['columns']
            result['rows'] = focus_ext['rows']
        else:
            table = _recorded_table(records, focus.get('kind'))
            result['columns'] = table['columns']
            result['rows'] = table['rows']
    return result


def _section_view(project_id, section):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    if section not in SECTIONS:
        section = 'history'
    records = _records(project)
    zones, suggestions = _suggestions(project, records)
    yearly = sorted(records['yearly'],
                    key=lambda record: (record.get('date') or '',
                                        record.get('id') or 0))
    visits = sorted(records['visits'],
                    key=lambda record: record.get('date') or '', reverse=True)
    return render_template(
        'followup/index.html',
        project=project,
        section=section,
        zones=zones,
        water_points=_water_points(project),
        soil_records=sorted(records['soil'],
                            key=lambda record: record.get('date') or '',
                            reverse=True),
        water_records=sorted(records['water'],
                             key=lambda record: record.get('date') or '',
                             reverse=True),
        visits=visits,
        suggestions=suggestions,
        lab_rows=_lab_rows(project) + _upload_soil_rows(records['soil']),
        lab_columns=[label for _key, label in LAB_SOIL_COLUMNS],
        lab_uploads=_lab_uploads(project),
        lab_kinds=UPLOAD_KINDS,
        lab_ai=(project.get('lab_ai')
                if isinstance(project.get('lab_ai'), dict) else None),
        yearly=yearly,
        yearly_calendars=_yearly_calendars(project, yearly),
        today=datetime.date.today().isoformat(),
        now=datetime.datetime.now().replace(microsecond=0).isoformat(sep='T')[:16],
    )


def _section_endpoint(project_id, section):
    """Back to the form's own tab: Analyses reuses these save endpoints."""
    if (request.form.get('next') or '').strip() == 'analyses' and section in ('soil', 'water'):
        return redirect(url_for('analyses.%s' % section, project_id=project_id))
    return redirect(url_for('followup.%s' % section, project_id=project_id))


@followup_bp.route('/<int:project_id>')
@followup_bp.route('/<int:project_id>/index')
@login_required
def index(project_id):
    section = request.args.get('section') or 'history'
    return _section_view(project_id, section)


@followup_bp.route('/<int:project_id>/soil')
@followup_bp.route('/<int:project_id>/soil-analysis')
@followup_bp.route('/<int:project_id>/soil_analysis')
@login_required
def soil(project_id):
    return _section_view(project_id, 'soil')


@followup_bp.route('/<int:project_id>/water')
@followup_bp.route('/<int:project_id>/water-analysis')
@followup_bp.route('/<int:project_id>/water_analysis')
@login_required
def water(project_id):
    return _section_view(project_id, 'water')


@followup_bp.route('/<int:project_id>/history')
@followup_bp.route('/<int:project_id>/visit-history')
@followup_bp.route('/<int:project_id>/visit_history')
@followup_bp.route('/<int:project_id>/history-of-visit')
@login_required
def history(project_id):
    return _section_view(project_id, 'history')


@followup_bp.route('/<int:project_id>/visit')
@followup_bp.route('/<int:project_id>/visits')
@login_required
def visit(project_id):
    return _section_view(project_id, 'visit')


@followup_bp.route('/<int:project_id>/suggest')
@followup_bp.route('/<int:project_id>/suggestion')
@followup_bp.route('/<int:project_id>/suggestions')
@followup_bp.route('/<int:project_id>/soil-suggestion')
@followup_bp.route('/<int:project_id>/soil_suggestion')
@followup_bp.route('/<int:project_id>/soil-suggestions')
@login_required
def suggest(project_id):
    return _section_view(project_id, 'suggest')


@followup_bp.route('/<int:project_id>/yearly-planning')
@followup_bp.route('/<int:project_id>/yearly_planning')
@followup_bp.route('/<int:project_id>/yearly-plan')
@followup_bp.route('/<int:project_id>/year-plan')
@followup_bp.route('/<int:project_id>/yearly')
@login_required
def yearly(project_id):
    return _section_view(project_id, 'yearly')


@followup_bp.route('/<int:project_id>/lab-analyses')
@followup_bp.route('/<int:project_id>/lab_analyses')
@followup_bp.route('/<int:project_id>/lab')
@login_required
def lab(project_id):
    return _section_view(project_id, 'lab')


# ---------------------------------------------------------------------------
# 7b. Lab Result Trend: the recorded analyses as graphs over time
# ---------------------------------------------------------------------------
#: The readings shown in the trend graphs: key and label.
SOIL_TREND = (
    ('ph', 'pH'),
    ('ec', 'EC (dS/m)'),
    ('om', 'Organic matter (%)'),
    ('n', 'Nitrogen (ppm)'),
    ('p', 'Phosphorus (ppm)'),
    ('k', 'Potassium (ppm)'),
)
WATER_TREND = (
    ('ph', 'pH'),
    ('ec', 'EC (dS/m)'),
    ('tds', 'TDS (ppm)'),
    ('hardness', 'Hardness (mg/L)'),
    ('nitrate', 'Nitrate (ppm)'),
)


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _trend(records, specs):
    """Trend series of one analysis kind, oldest first, one point per record."""
    rows = sorted((record for record in records if record.get('date')),
                  key=lambda record: record['date'])
    labels = []
    for record in rows:
        place = record.get('source') or ' — '.join(
            part for part in (record.get('sector'), record.get('zone')) if part)
        parts = [record.get('date') or '']
        if place:
            parts.append(place)
        labels.append(' · '.join(parts))
    series = []
    for key, label in specs:
        data = [_num(record.get(key)) for record in rows]
        if any(value is not None for value in data):
            series.append({'key': key, 'label': label, 'data': data})
    return {'labels': labels, 'series': series, 'count': len(rows)}


@followup_bp.route('/<int:project_id>/lab-trend')
@followup_bp.route('/<int:project_id>/lab_trend')
@login_required
def lab_trend(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    return render_template(
        'followup/lab_trend.html',
        project=project,
        soil_trend=_trend(records['soil'], SOIL_TREND),
        water_trend=_trend(records['water'], WATER_TREND),
    )


# ---------------------------------------------------------------------------
# 1. Soil analysis
# ---------------------------------------------------------------------------
@followup_bp.route('/<int:project_id>/soil/add', methods=['POST'])
@login_required
def soil_add(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    zones = _zones(project)

    sector_id, zone_id = _option_value(_text('zone'))
    sector, zone = _zone_label(zones, sector_id, zone_id)
    if not zone and not sector:
        zone = _text('zone')

    record = {
        'id': _next_id(records['soil']),
        'date': _date('date'),
        'sector': sector or _text('sector'),
        'zone': zone,
        'ph': _number('ph'),
        'ec': _number('ec'),
        'om': _number('om'),
        'n': _number('n'),
        'p': _number('p'),
        'k': _number('k'),
        'notes': _text('notes'),
    }
    if not record['zone'] and not record['sector']:
        flash('Choose the sector/zone of the analysis / '
              'اختر القطاع أو المنطقة', 'warning')
        return _section_endpoint(project_id, 'soil')

    records['soil'].append(record)
    _save(project_id, project, records)
    flash('Soil analysis saved / تم حفظ تحليل التربة', 'success')
    return _section_endpoint(project_id, 'soil')


@followup_bp.route('/<int:project_id>/soil/remove', methods=['POST'])
@login_required
def soil_remove(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    try:
        record_id = int(_text('record_id'))
    except ValueError:
        record_id = None
    kept = [record for record in records['soil'] if record.get('id') != record_id]
    if len(kept) == len(records['soil']):
        flash('Soil analysis not found / تحليل التربة غير موجود', 'warning')
    else:
        records['soil'] = kept
        _save(project_id, project, records)
        flash('Soil analysis removed / تمت إزالة تحليل التربة', 'success')
    return _section_endpoint(project_id, 'soil')


# ---------------------------------------------------------------------------
# 2. Water analysis
# ---------------------------------------------------------------------------
@followup_bp.route('/<int:project_id>/water/add', methods=['POST'])
@login_required
def water_add(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    points = {str(point['id']): point['name'] for point in _water_points(project)}

    source_id = _text('source')
    record = {
        'id': _next_id(records['water']),
        'date': _date('date'),
        'source_id': source_id,
        'source': points.get(source_id) or _text('source_name'),
        'ph': _number('ph'),
        'ec': _number('ec'),
        'tds': _number('tds'),
        'hardness': _number('hardness'),
        'nitrate': _number('nitrate'),
        'notes': _text('notes'),
    }
    if not record['source']:
        flash('Choose the water point of the analysis / '
              'اختر نقطة الماء', 'warning')
        return _section_endpoint(project_id, 'water')

    records['water'].append(record)
    _save(project_id, project, records)
    flash('Water analysis saved / تم حفظ تحليل الماء', 'success')
    return _section_endpoint(project_id, 'water')


@followup_bp.route('/<int:project_id>/water/remove', methods=['POST'])
@login_required
def water_remove(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    try:
        record_id = int(_text('record_id'))
    except ValueError:
        record_id = None
    kept = [record for record in records['water'] if record.get('id') != record_id]
    if len(kept) == len(records['water']):
        flash('Water analysis not found / تحليل الماء غير موجود', 'warning')
    else:
        records['water'] = kept
        _save(project_id, project, records)
        flash('Water analysis removed / تمت إزالة تحليل الماء', 'success')
    return _section_endpoint(project_id, 'water')


# ---------------------------------------------------------------------------
# 4. Visit: photo + timestamp + notes (audio + text)
# ---------------------------------------------------------------------------
@followup_bp.route('/<int:project_id>/visit/add', methods=['POST'])
@login_required
def visit_add(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    zones = _zones(project)

    sector_id, zone_id = _option_value(_text('zone'))
    sector, zone = _zone_label(zones, sector_id, zone_id)
    if not zone and not sector:
        zone = _text('zone')

    record_id = _next_id(records['visits'])
    record = {
        'id': record_id,
        'date': _timestamp('date'),
        'sector': sector or _text('sector'),
        'zone': zone,
        'plant': _text('plant'),
        'notes': _text('notes'),
        'photo': _save_media(project_id, record_id, 'photo',
                             request.files.get('photo'), PHOTO_EXTENSIONS),
        'audio': _save_media(project_id, record_id, 'audio',
                             request.files.get('audio'), AUDIO_EXTENSIONS),
    }
    if not (record['zone'] or record['plant'] or record['notes']):
        flash('Add a zone, a plant or a note to the visit / '
              'أضف منطقة أو نباتا أو ملاحظة للزيارة', 'warning')
        return _section_endpoint(project_id, 'visit')

    records['visits'].append(record)
    _save(project_id, project, records)
    flash('Visit saved / تم حفظ الزيارة', 'success')
    return _section_endpoint(project_id, 'visit')


@followup_bp.route('/<int:project_id>/visit/remove', methods=['POST'])
@login_required
def visit_remove(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    try:
        record_id = int(_text('record_id'))
    except ValueError:
        record_id = None
    kept = []
    removed = None
    for record in records['visits']:
        if record.get('id') == record_id:
            removed = record
            continue
        kept.append(record)
    if removed is None:
        flash('Visit not found / الزيارة غير موجودة', 'warning')
    else:
        _remove_media(removed)
        records['visits'] = kept
        _save(project_id, project, records)
        flash('Visit removed / تمت إزالة الزيارة', 'success')
    return _section_endpoint(project_id, 'visit')


# ---------------------------------------------------------------------------
# 6. Yearly Planning: what is planned for the year
# ---------------------------------------------------------------------------
@followup_bp.route('/<int:project_id>/yearly/add', methods=['POST'])
@login_required
def yearly_add(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    zones = _zones(project)

    sector_id, zone_id = _option_value(_text('zone'))
    sector, zone = _zone_label(zones, sector_id, zone_id)

    record = {
        'id': _next_id(records['yearly']),
        'date': _date('date'),
        'sector': sector,
        'zone': zone,
        'crop': _text('crop'),
        'activity': _text('activity'),
        'notes': _text('notes'),
    }
    if not record['activity']:
        flash('Write the planned activity / اكتب النشاط المخطط', 'warning')
        return _section_endpoint(project_id, 'yearly')

    records['yearly'].append(record)
    _save(project_id, project, records)
    flash('Yearly plan saved / تم حفظ الخطة السنوية', 'success')
    return _section_endpoint(project_id, 'yearly')


@followup_bp.route('/<int:project_id>/yearly/remove', methods=['POST'])
@login_required
def yearly_remove(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    try:
        record_id = int(_text('record_id'))
    except ValueError:
        record_id = None
    kept = [record for record in records['yearly'] if record.get('id') != record_id]
    if len(kept) == len(records['yearly']):
        flash('Plan entry not found / بند الخطة غير موجود', 'warning')
    else:
        records['yearly'] = kept
        _save(project_id, project, records)
        flash('Plan entry removed / تمت إزالة بند الخطة', 'success')
    return _section_endpoint(project_id, 'yearly')


# Generic section dispatcher for other slug spellings
@followup_bp.route('/<int:project_id>/lab/upload', methods=['POST'])
@login_required
def lab_upload(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    kind = _text('kind')
    if kind not in UPLOAD_KINDS:
        flash('Choose the analysis type / اختر نوع التحليل', 'warning')
        return redirect(url_for('followup.lab', project_id=project_id))
    upload = request.files.get('file')
    if upload is None or not upload.filename:
        flash('Choose a file to upload / اختر ملفا للرفع', 'warning')
        return redirect(url_for('followup.lab', project_id=project_id))
    original = secure_filename(upload.filename) or 'analysis'
    extension = os.path.splitext(original)[1].lower()
    if extension not in ANALYSIS_EXTENSIONS:
        flash('File type not allowed / نوع الملف غير مسموح', 'warning')
        return redirect(url_for('followup.lab', project_id=project_id))

    uploads = _lab_uploads(project)
    used = [item['id'] for item in uploads if isinstance(item.get('id'), int)]
    record_id = (max(used) + 1) if used else 1
    folder = os.path.join(current_app.config.get('UPLOAD_FOLDER', 'uploads'),
                          'analyses', str(project_id))
    os.makedirs(folder, exist_ok=True)
    stamp = int(datetime.datetime.now().timestamp())
    stored = '%s_%s_%s%s' % (kind, record_id, stamp, extension)
    upload.save(os.path.join(folder, stored))
    uploads.append({
        'id': record_id,
        'kind': kind,
        'file': 'analyses/%s/%s' % (project_id, stored),
        'original_name': original,
        'size': os.path.getsize(os.path.join(folder, stored)),
        'note': _text('note'),
        'uploaded_at': datetime.datetime.now().replace(
            microsecond=0).isoformat(sep=' '),
        'uploaded_by': str(getattr(current_user, 'full_name', '') or ''),
    })
    _save_lab_uploads(project_id, project, uploads)
    flash('%s uploaded / تم رفع التحليل' % UPLOAD_KINDS[kind], 'success')
    return redirect(url_for('followup.lab', project_id=project_id))


@followup_bp.route('/<int:project_id>/lab/upload/remove', methods=['POST'])
@login_required
def lab_upload_remove(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    try:
        record_id = int(_text('record_id'))
    except ValueError:
        record_id = None
    kept, removed = [], None
    for item in _lab_uploads(project):
        if item.get('id') == record_id:
            removed = item
        else:
            kept.append(item)
    if removed is None:
        flash('Uploaded file not found / الملف غير موجود', 'warning')
    else:
        path = removed.get('file')
        if path:
            try:
                os.remove(os.path.join(
                    current_app.config.get('UPLOAD_FOLDER', 'uploads'), path))
            except OSError:
                pass
        _save_lab_uploads(project_id, project, kept)
        flash('Uploaded file removed / تمت إزالة الملف', 'success')
    return redirect(url_for('followup.lab', project_id=project_id))


@followup_bp.route('/<int:project_id>/lab/ai', methods=['POST'])
@login_required
def lab_ai(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    records = _records(project)
    result = _ai_analysis(project, records, _lab_uploads(project))
    mongo.db.projects.update_one({'id': project_id},
                                 {'$set': {'lab_ai': result}})
    flash('AI analyses done / تم التحليل بالذكاء الاصطناعي', 'success')
    return redirect(url_for('followup.lab', project_id=project_id))


@followup_bp.route('/<int:project_id>/lab/ai/clear', methods=['POST'])
@login_required
def lab_ai_clear(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    mongo.db.projects.update_one({'id': project_id},
                                 {'$unset': {'lab_ai': ''}})
    flash('AI analysed result cleared / تم مسح نتيجة التحليل بالذكاء الاصطناعي',
          'success')
    return redirect(url_for('followup.lab', project_id=project_id))


@followup_bp.route('/<int:project_id>/lab/upload/analyse', methods=['POST'])
@login_required
def lab_upload_ai(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    try:
        record_id = int(_text('record_id'))
    except ValueError:
        record_id = None
    item = next((upload for upload in _lab_uploads(project)
                 if upload.get('id') == record_id), None)
    if item is None:
        flash('Uploaded file not found / الملف غير موجود', 'warning')
    else:
        records = _records(project)
        result = _ai_analysis(project, records, [item], focus=item)
        saved = _save_file_analysis(project_id, project, records, item)
        if saved:
            result['saved_count'] = len(saved)
        mongo.db.projects.update_one({'id': project_id},
                                     {'$set': {'lab_ai': result}})
        if saved:
            flash('File analysed and saved in the %s / تم تحليل الملف وحفظه'
                  % ('Water Analyses' if item.get('kind') == 'water'
                     else 'Soil Analyses'), 'success')
        else:
            flash('File analysed / تم تحليل الملف', 'success')
    return redirect(url_for('followup.lab', project_id=project_id))


@followup_bp.route('/<int:project_id>/lab/upload/<int:record_id>/view')
@login_required
def lab_upload_view(project_id, record_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    item = next((upload for upload in _lab_uploads(project)
                 if upload.get('id') == record_id), None)
    if item is None:
        flash('Uploaded file not found / الملف غير موجود', 'warning')
        return redirect(url_for('followup.lab', project_id=project_id))
    records = _records(project)
    return render_template(
        'followup/lab_view.html',
        project=project,
        item=item,
        synthesis=_synthesis(project, records, item),
    )


def _average_value(rows, key):
    """Mean of the numeric values of one reading, or None."""
    values = [row.get(key) for row in rows
              if isinstance(row.get(key), (int, float))]
    return (sum(values) / len(values)) if values else None


def _recorded_table(records, kind):
    """Fallback table: the averages of the recorded analyses of that kind."""
    if kind == 'water':
        rows = records['water']
        specs = (('ph', 'pH', '%.1f'), ('ec', 'EC (dS/m)', '%.2f'),
                 ('tds', 'TDS (ppm)', '%g'),
                 ('hardness', 'Hardness (mg/L)', '%g'),
                 ('nitrate', 'Nitrate (ppm)', '%g'))
    else:
        rows = records['soil']
        specs = (('ph', 'pH', '%.1f'), ('ec', 'EC (dS/m)', '%.2f'),
                 ('om', 'OM (%)', '%.1f'), ('n', 'N (ppm)', '%g'),
                 ('p', 'P (ppm)', '%g'), ('k', 'K (ppm)', '%g'))
    table = []
    for key, label, fmt in specs:
        value = _average_value(rows, key)
        table.append({'label': label,
                      'cells': [fmt % value if value is not None else '—']})
    return {'columns': ['Average'], 'rows': table, 'record_count': len(rows)}


def _synthesis(project, records, item):
    """Result table of one uploaded file: the values read inside the file."""
    kind = item.get('kind')
    extraction = _file_extract(item)
    result = _ai_analysis(project, records, [item], focus=item)
    if extraction.get('rows'):
        table = {'columns': extraction['columns'], 'rows': extraction['rows'],
                 'record_count': len(records['water' if kind == 'water' else 'soil'])}
        note = ''
    else:
        table = _recorded_table(records, kind)
        note = ('No text could be read from the file (scanned document or '
                'image). The table shows the averages of the recorded analyses. / '
                'لا يوجد نص مقروء من الملف. الجدول يعرض معدل التحاليل المسجلة.')
    return {
        'kind_label': UPLOAD_KINDS.get(kind, kind or ''),
        'record_count': table['record_count'],
        'columns': table['columns'],
        'rows': table['rows'],
        'note': note,
        'score': result['land_percent'] if kind == 'soil' else None,
        'score_label': result['land_label'] if kind == 'soil' else '',
        'score_tone': result['land_tone'],
        'findings': result['findings'],
    }


# ---------------------------------------------------------------------------
# 6b. AI Calendar suggestion for Yearly Planning
# ---------------------------------------------------------------------------
#: The usual orchard work of the year: month -> (activity, note).
YEARLY_CALENDAR = (
    (1, 'Winter pruning', 'Prune the trees before the new growth / التقليم الشتوي'),
    (2, 'Shredded wood and compost', 'Add compost or manure around the trees / أضف السماد العضوي'),
    (3, 'Base fertiliser', 'Apply phosphate at the start of the growth / أضف الفوسفات في بداية النمو'),
    (4, 'Irrigation check', 'Check the drippers, the filters and the valves / افحص النقاطات والمصفيات'),
    (5, 'Potassium and calcium', 'Feed potassium and calcium for the fruit set / أضف البوتاسيوم والكالسيوم'),
    (6, 'Summer irrigation follow-up', 'Check the water balance and the pump hours / راقب ميزان الماء'),
    (7, 'Pest and disease watch', 'Watch the leaves and the fruit, treat if needed / راقب الآفات والأمراض'),
    (8, 'Fruit thinning and potassium', 'Thin the fruit and keep the potassium high / خف الثمار وأضف البوتاسيوم'),
    (9, 'Harvest and soil sampling', 'Start the harvest and take soil samples / ابدأ الحصاد وخذ عينات التربة'),
    (10, 'Soil analysis', 'Send the soil samples to the laboratory / أرسل عينات التربة للمخبر'),
    (11, 'Harvest and cover crop', 'Finish the harvest and sow a cover crop if needed / أنه الحصاد وازرع غطاء نباتيا'),
    (12, 'Year review and next plan', 'Review the season and prepare the next year plan / راجع الموسم وحضّر خطة العام القادم'),
)

#: Soil notes that ask for an action, not a status.
_STATUS_NOTES = ('within range', 'No soil analysis')

#: Month names of the yearly calendars: English and Arabic.
CALENDAR_MONTHS = (
    ('January', 'يناير'), ('February', 'فبراير'), ('March', 'مارس'),
    ('April', 'أبريل'), ('May', 'ماي'), ('June', 'يونيو'),
    ('July', 'يوليوز'), ('August', 'غشت'), ('September', 'شتنبر'),
    ('October', 'أكتوبر'), ('November', 'نونبر'), ('December', 'دجنبر'),
)

#: The crop name of the global calendar that mixes every crop.
GLOBAL_CROP = 'All crops'


def _month_index(date):
    try:
        return int(str(date or '')[5:7])
    except ValueError:
        return 0


def _calendar_months(entries, show_crop=False):
    """The entries placed in the 12 months of the year."""
    months = []
    for index, (name_en, name_ar) in enumerate(CALENDAR_MONTHS, start=1):
        rows = []
        for entry in entries:
            if _month_index(entry.get('date')) != index:
                continue
            rows.append({
                'date': entry.get('date') or '',
                'activity': entry.get('activity') or '—',
                'notes': entry.get('notes') or '',
                'crop': ((entry.get('crop') or '').strip() or GLOBAL_CROP)
                        if show_crop else '',
            })
        months.append({'name_en': name_en, 'name_ar': name_ar,
                       'entries': rows})
    return months


def _yearly_calendars(project, yearly):
    """One 12-month calendar per crop, then the global one mixing every crop."""
    names = list(_plants(project))
    for entry in yearly:
        crop = (entry.get('crop') or '').strip()
        if crop and crop != GLOBAL_CROP and crop not in names:
            names.append(crop)
    crops = []
    for name in names:
        entries = [entry for entry in yearly
                   if (entry.get('crop') or '').strip() == name]
        crops.append({'name': name, 'months': _calendar_months(entries)})
    return {'crops': crops,
            'global': {'months': _calendar_months(yearly, show_crop=True)}}


def _calendar_suggestions(project, records, year):
    """Suggested yearly entries: one calendar per crop and the soil corrections."""
    crops = sorted(_plants(project))
    rows = []
    for crop in crops:
        for month, activity, note in YEARLY_CALENDAR:
            rows.append({
                'date': '%04d-%02d-15' % (year, month),
                'sector': '',
                'zone': '',
                'crop': crop,
                'activity': activity,
                'notes': '%s — Tree / الشجرة: %s' % (note, crop),
            })
    if not crops:
        for month, activity, note in YEARLY_CALENDAR:
            rows.append({
                'date': '%04d-%02d-15' % (year, month),
                'sector': '',
                'zone': '',
                'crop': '',
                'activity': activity,
                'notes': '%s — All crops / كل المحاصيل' % note,
            })

    _zones, suggestions = _suggestions(project, records)
    for row in suggestions:
        actions = [text for text in row['notes']
                   if not any(status in text for status in _STATUS_NOTES)]
        if not actions:
            continue
        rows.append({
            'date': '%04d-03-01' % year,
            'sector': '',
            'zone': '',
            'crop': row['plant'],
            'activity': 'Soil correction: %s' % row['plant'],
            'notes': ' | '.join(actions[:3]),
        })
    return rows


@followup_bp.route('/<int:project_id>/yearly/ai', methods=['POST'])
@login_required
def yearly_ai(project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    try:
        year = int(_text('year'))
    except ValueError:
        year = datetime.date.today().year
    if year < 2000 or year > 2100:
        year = datetime.date.today().year

    records = _records(project)
    existing = {(item.get('date'), item.get('activity'),
                 (item.get('crop') or '').strip())
                for item in records['yearly']}
    added = 0
    for row in _calendar_suggestions(project, records, year):
        key = (row['date'], row['activity'], (row.get('crop') or '').strip())
        if key in existing:
            continue
        row['id'] = _next_id(records['yearly'])
        records['yearly'].append(row)
        existing.add(key)
        added += 1

    if added:
        _save(project_id, project, records)
        flash('AI calendar suggestion: %d entries added for %d / تمت إضافة %d بند'
              % (added, year, added), 'success')
    else:
        flash('The %d plan already holds every suggestion / الخطة تحتوي كل الاقتراحات'
              % year, 'info')
    return redirect(url_for('followup.yearly', project_id=project_id))


# Generic section dispatcher for other slug spellings
@followup_bp.route('/<int:project_id>/<section>')
@login_required
def section(project_id, section):
    mapping = {
        'soilanalysis': 'soil', 'wateranalysis': 'water',
        'visithistory': 'history', 'historyofvisit': 'history',
        'visits': 'visit', 'suggestions': 'suggest',
        'soilsuggestions': 'suggest', 'soilsuggestion': 'suggest',
        'recommendation': 'suggest',
        'yearlyplanning': 'yearly', 'yearplan': 'yearly',
        'yearlyplan': 'yearly', 'plan': 'yearly',
        'lab': 'lab', 'labanalyses': 'lab', 'labanalysis': 'lab',
        'laboratory': 'lab', 'laboratoryanalyses': 'lab',
    }
    slug = section.lower().replace('-', '').replace('_', '')
    if slug in SECTIONS:
        return _section_view(project_id, slug)
    return _section_view(project_id, mapping.get(slug, 'history'))
