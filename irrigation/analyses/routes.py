"""Analyses tab: the analysis log of a project, water, soil and both together.

Sub-sections (after Follow Up):
  1. Water   - what every water point gives, judged against irrigation limits
  2. Soil    - every soil analysis ever recorded, scored with the Soil Quality
               Index, and the score of each zone, sector and the land
  3. Synthes - the two side by side, zone by zone, with the actions to take

Recording happens in one place: the forms here post to the Follow Up endpoints,
so a new analysis lands in the same log whichever tab the user is on, and both
tabs always show the same numbers.
"""

from __future__ import annotations

import datetime

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from irrigation.access import require_project
from irrigation.analyses import lab as lab_data
from irrigation.analyses import scoring
from irrigation.followup.routes import _plants, _records, _water_points, _zones

analyses_bp = Blueprint('analyses', __name__, url_prefix='/analyses')

SECTIONS = ('water', 'soil', 'synthes', 'lab')

#: Worst first: the badge of a reading is the worst finding it carries.
_LEVEL_ORDER = {'secondary': 0, 'success': 1, 'warning': 2, 'danger': 3}

#: A project with hundreds of zones must not print its whole log at once.
HISTORY_LIMIT = 200


def _fmt(value, pattern='%g'):
    return (pattern % value) if value is not None else '—'


def _worst(findings):
    level = 'success'
    for kind, _text in findings:
        if _LEVEL_ORDER[kind] > _LEVEL_ORDER[level]:
            level = kind
    return level


# ---------------------------------------------------------------------------
# Reading helpers
# ---------------------------------------------------------------------------
def _latest_by(records, key_of):
    """Latest record per key, so a zone or a point shows its last reading."""
    latest = {}
    for record in sorted(records, key=lambda item: item.get('date') or ''):
        latest[key_of(record)] = record
    return latest


def _group_by_key(records, key_of):
    """Every record per key, oldest first: the history of a zone or point."""
    grouped = {}
    for record in sorted(records, key=lambda item: (item.get('date') or '',
                                                    item.get('id') or 0)):
        grouped.setdefault(key_of(record), []).append(record)
    return grouped


def _zone_key(record):
    return ' — '.join(part for part in (record.get('sector'), record.get('zone'))
                      if part)


def _point_key(record):
    return str(record.get('source_id') or record.get('source') or '')


def _zone_entries(project, records):
    """Every zone of the project plus any zone that only lives in the log."""
    entries = [{'label': zone['label'], 'sector': zone['sector'],
                'zone': zone['zone']} for zone in _zones(project)]
    known = {entry['label'] for entry in entries}
    for record in records['soil']:
        label = _zone_key(record)
        if label and label not in known:
            known.add(label)
            entries.append({'label': label,
                            'sector': record.get('sector') or '',
                            'zone': record.get('zone') or ''})
    return entries


# ---------------------------------------------------------------------------
# 1. Water
# ---------------------------------------------------------------------------
def _water_findings(record):
    if not record:
        return [('secondary', 'No analysis yet / لا يوجد تحليل بعد')]

    findings = []
    ec = record.get('ec')
    if ec is not None:
        if ec > 3.0:
            findings.append(('danger', 'EC %g dS/m: too salty for most crops — '
                                       'leach and prefer salt-tolerant crops / '
                                       'الملوحة مرتفعة، اغسل التربة' % ec))
        elif ec > 0.7:
            findings.append(('warning', 'EC %g dS/m: acceptable, watch the salt '
                                        'build-up / الملوحة متوسطة، راقب التراكم' % ec))
        else:
            findings.append(('success', 'EC %g dS/m: good for irrigation / '
                                        'الملوحة جيدة' % ec))

    ph = record.get('ph')
    if ph is not None:
        if ph < 6.0:
            findings.append(('warning', 'pH %.1f: acidic water / ماء حمضي' % ph))
        elif ph > 8.4:
            findings.append(('warning', 'pH %.1f: alkaline water, may block some '
                                        'nutrients / ماء قلوي' % ph))
        else:
            findings.append(('success', 'pH %.1f: normal / طبيعي' % ph))

    tds = record.get('tds')
    if tds is not None:
        if tds > 2000:
            findings.append(('danger', 'TDS %g ppm: very high, drip lines will '
                                       'clog / الأملاح الذائبة مرتفعة جدا' % tds))
        elif tds > 1000:
            findings.append(('warning', 'TDS %g ppm: high / الأملاح الذائبة مرتفعة' % tds))

    hardness = record.get('hardness')
    if hardness is not None and hardness > 180:
        findings.append(('warning', 'Hardness %g mg/L: scale in the network / '
                                    'عسر الماء مرتفع' % hardness))

    nitrate = record.get('nitrate')
    if nitrate is not None:
        if nitrate > 45:
            findings.append(('danger', 'Nitrate %g ppm: too high, it also feeds '
                                       'the weeds / النترات مرتفعة' % nitrate))
        elif nitrate > 20:
            findings.append(('warning', 'Nitrate %g ppm: high, reduce the nitrogen '
                                        'in the fertigation / النترات مرتفعة' % nitrate))

    return findings or [('secondary', 'Not enough values to judge / '
                                      'لا توجد قيم كافية للحكم')]


def _water_rows(project, records):
    points = _water_points(project)
    grouped = _group_by_key(records['water'], _point_key)
    rows = []
    for point in points:
        history = grouped.get(str(point['id'])) or []
        record = history[-1] if history else None
        findings = _water_findings(record)
        rows.append({
            'name': point['name'],
            'kind': point['type'],
            'analyses': len(history),
            'date': (record or {}).get('date') or '—',
            'ph': _fmt((record or {}).get('ph'), '%.1f'),
            'ec': _fmt((record or {}).get('ec'), '%.2f'),
            'tds': _fmt((record or {}).get('tds')),
            'hardness': _fmt((record or {}).get('hardness')),
            'nitrate': _fmt((record or {}).get('nitrate')),
            'notes': (record or {}).get('notes') or '—',
            'findings': findings,
            'status': _worst(findings),
        })

    known = {str(point['id']) for point in points}
    for key, history in grouped.items():
        if key and key not in known:
            record = history[-1]
            findings = _water_findings(record)
            rows.append({
                'name': record.get('source') or key,
                'kind': '—',
                'analyses': len(history),
                'date': record.get('date') or '—',
                'ph': _fmt(record.get('ph'), '%.1f'),
                'ec': _fmt(record.get('ec'), '%.2f'),
                'tds': _fmt(record.get('tds')),
                'hardness': _fmt(record.get('hardness')),
                'nitrate': _fmt(record.get('nitrate')),
                'notes': record.get('notes') or '—',
                'findings': findings,
                'status': _worst(findings),
            })
    return rows


def _water_history(records, limit=HISTORY_LIMIT):
    rows = []
    for record in sorted(records['water'],
                         key=lambda item: (item.get('date') or '',
                                           item.get('id') or 0), reverse=True):
        rows.append({
            'date': record.get('date') or '—',
            'name': record.get('source') or '—',
            'ph': _fmt(record.get('ph'), '%.1f'),
            'ec': _fmt(record.get('ec'), '%.2f'),
            'tds': _fmt(record.get('tds')),
            'hardness': _fmt(record.get('hardness')),
            'nitrate': _fmt(record.get('nitrate')),
            'status': _worst(_water_findings(record)),
        })
    return rows[:limit], len(rows)


# ---------------------------------------------------------------------------
# 2. Soil: the index and the score of every analysis, zone, sector and land
# ---------------------------------------------------------------------------
def _soil_findings(record):
    """The verdicts of one analysis, used beside its score."""
    if not record:
        return [('secondary', 'No analysis yet / لا يوجد تحليل بعد')]

    findings = []
    ph = record.get('ph')
    if ph is not None:
        if ph < 6.0:
            findings.append(('warning', 'pH %.1f: acidic, apply lime / '
                                        'حموضة مرتفعة، أضف الكلس' % ph))
        elif ph > 8.0:
            findings.append(('warning', 'pH %.1f: alkaline, add organic matter or '
                                        'sulfur / قلوية مرتفعة' % ph))
    ec = record.get('ec')
    if ec is not None:
        if ec > 4.0:
            findings.append(('danger', 'EC %.2f dS/m: strongly saline soil, leach '
                                       'it / التربة شديدة الملوحة' % ec))
        elif ec > 2.0:
            findings.append(('warning', 'EC %.2f dS/m: saline, leach it / '
                                        'التربة مالحة' % ec))
    organic = record.get('om')
    if organic is not None and organic < 1.5:
        findings.append(('warning', 'Organic matter %.1f%%: low, add compost or '
                                    'manure / المادة العضوية منخفضة' % organic))
    phosphorus = record.get('p')
    if phosphorus is not None and phosphorus < 20:
        findings.append(('warning', 'Phosphorus %g ppm: low, add TSP at planting / '
                                    'الفوسفور منخفض' % phosphorus))
    potassium = record.get('k')
    if potassium is not None and potassium < 150:
        findings.append(('warning', 'Potassium %g ppm: low, add potassium sulfate / '
                                    'البوتاسيوم منخفض' % potassium))
    return findings or [('success', 'Within range / ضمن المدى')]


def _zone_score_rows(project, records):
    """One row per zone: its last analysis, its SQI and its trend."""
    entries = _zone_entries(project, records)
    grouped = _group_by_key(records['soil'], _zone_key)
    rows = []
    for entry in entries:
        history = grouped.get(entry['label']) or []
        latest = history[-1] if history else None
        previous = history[-2] if len(history) > 1 else None
        index = scoring.score_record(latest)
        before = scoring.score_record(previous)
        delta = None
        if index and before:
            delta = round(index['percent'] - before['percent'], 1)
        rows.append({
            'label': entry['label'],
            'sector': entry['sector'],
            'zone': entry['zone'],
            'analyses': len(history),
            'date': (latest or {}).get('date') or '—',
            'ph': _fmt((latest or {}).get('ph'), '%.1f'),
            'ec': _fmt((latest or {}).get('ec'), '%.2f'),
            'om': _fmt((latest or {}).get('om'), '%.1f'),
            'n': _fmt((latest or {}).get('n')),
            'p': _fmt((latest or {}).get('p')),
            'k': _fmt((latest or {}).get('k')),
            'index': index,
            'delta': delta,
            'findings': _soil_findings(latest),
        })
    return rows


def _sector_score_rows(zone_rows):
    grouped = {}
    for row in zone_rows:
        entry = grouped.setdefault(row['sector'] or '—',
                                   {'zones': 0, 'scored': 0, 'scores': []})
        entry['zones'] += 1
        if row['index']:
            entry['scored'] += 1
            entry['scores'].append(row['index']['score'])
    rows = []
    for sector, entry in grouped.items():
        average = scoring.average(entry['scores'])
        rows.append({
            'sector': sector,
            'zones': entry['zones'],
            'scored': entry['scored'],
            'index': scoring.classify(average),
        })
    rows.sort(key=lambda row: (row['index'] is None,
                               row['index']['score'] if row['index'] else 0))
    return rows


def _land_summary(zone_rows, records):
    scored = [row for row in zone_rows if row['index']]
    average = scoring.average([row['index']['score'] for row in scored])
    weakest = min(scored, key=lambda row: row['index']['score']) if scored else None
    return {
        'analyses': len(records['soil']),
        'zones': len(zone_rows),
        'scored': len(scored),
        'index': scoring.classify(average),
        'weakest': weakest,
    }


def _soil_history(records, limit=HISTORY_LIMIT):
    rows = []
    for record in sorted(records['soil'],
                         key=lambda item: (item.get('date') or '',
                                           item.get('id') or 0), reverse=True):
        rows.append({
            'date': record.get('date') or '—',
            'label': _zone_key(record) or '—',
            'ph': _fmt(record.get('ph'), '%.1f'),
            'ec': _fmt(record.get('ec'), '%.2f'),
            'om': _fmt(record.get('om'), '%.1f'),
            'n': _fmt(record.get('n')),
            'p': _fmt(record.get('p')),
            'k': _fmt(record.get('k')),
            'index': scoring.score_record(record),
            'notes': record.get('notes') or '—',
        })
    return rows[:limit], len(rows)


# ---------------------------------------------------------------------------
# 3. Synthes: soil and water together, zone by zone
# ---------------------------------------------------------------------------
def _synthesis_actions(soil, water):
    """What to do on a zone, from its soil and from the water that feeds it."""
    actions = []
    soil_ec = (soil or {}).get('ec')
    water_ec = (water or {}).get('ec')
    soil_ph = (soil or {}).get('ph')
    water_ph = (water or {}).get('ph')
    organic = (soil or {}).get('om')

    if (water_ec or 0) > 2.0 or (soil_ec or 0) > 2.0:
        actions.append('Salt is present: leach the zone with 15–20% extra water '
                       'and keep the fertiliser salts down / اغسل المنطقة بكمية ماء إضافية')
    if (water_ph or 0) > 8.0 and (soil_ph or 0) > 8.0:
        actions.append('Alkaline water on an alkaline soil: add organic matter or '
                       'sulfur and prefer acidifying fertilisers / أضف المادة العضوية أو الكبريت')
    if (organic or 0) and organic < 1.5:
        actions.append('Add compost or manure before the next planting / '
                       'أضف السماد العضوي قبل الغرس القادم')
    if (soil.get('p') if soil else None) is not None and soil['p'] < 20:
        actions.append('Phosphorus is low: 150 kg/ha of TSP at planting / '
                       'أضف الفوسفات عند الغرس')
    if (soil.get('k') if soil else None) is not None and soil['k'] < 150:
        actions.append('Potassium is low: potassium sulfate split over the season / '
                       'أضف كبريتات البوتاسيوم')
    if not soil:
        actions.append('Record a soil analysis for this zone in Analyses / '
                       'سجل تحليل تربة لهذه المنطقة في التحاليل')
    if not water:
        actions.append('Record a water analysis for the water point in Analyses / '
                       'سجل تحليل ماء لنقطة الماء في التحاليل')
    if not actions:
        actions.append('Water and soil are both within range: keep the current '
                       'programme / الماء والتربة ضمن المدى، حافظ على البرنامج الحالي')
    return actions


def _synthesis_rows(project, records):
    entries = _zone_entries(project, records)
    latest_soil = _latest_by(records['soil'], lambda record: _zone_key(record))
    latest_water = _latest_by(records['water'], _point_key)
    points = {str(point['id']): point['name'] for point in _water_points(project)}
    plants = _plants(project)

    # No zone-to-water-point map exists yet, so the whole project is judged
    # against the water reading that needs the most care.
    worst_water = None
    for record in latest_water.values():
        if worst_water is None or _LEVEL_ORDER[_worst(_water_findings(record))] > \
                _LEVEL_ORDER[_worst(_water_findings(worst_water))]:
            worst_water = record
    water_name = ''
    if worst_water is not None:
        water_name = (worst_water.get('source')
                      or points.get(str(worst_water.get('source_id')))
                      or '—')

    rows = []
    for entry in entries:
        soil = latest_soil.get(entry['label'])
        zone_plants = [name for name, plant in plants.items()
                       if entry['label'] in plant['zones']]
        actions = _synthesis_actions(soil, worst_water)
        levels = [kind for kind, _text in
                  _soil_findings(soil) + _water_findings(worst_water)]
        status = max(levels, key=lambda kind: _LEVEL_ORDER[kind]) if levels else 'secondary'
        rows.append({
            'label': entry['label'],
            'plants': ', '.join(sorted(zone_plants)) or '—',
            'soil_date': (soil or {}).get('date') or '—',
            'soil_ph': _fmt((soil or {}).get('ph'), '%.1f'),
            'soil_ec': _fmt((soil or {}).get('ec'), '%.2f'),
            'water_name': water_name or '—',
            'water_ph': _fmt((worst_water or {}).get('ph'), '%.1f'),
            'water_ec': _fmt((worst_water or {}).get('ec'), '%.2f'),
            'index': scoring.score_record(soil),
            'actions': actions,
            'status': status,
        })

    summary = {
        'zones': len(entries),
        'analysed': sum(1 for entry in entries if latest_soil.get(entry['label'])),
        'water_points': len(latest_water),
        'water_status': _worst(_water_findings(worst_water)) if worst_water else 'secondary',
        'water_name': water_name or '—',
        'index': scoring.classify(scoring.average(
            [row['index']['score'] for row in rows if row['index']])),
    }
    return rows, summary


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
def _section_view(project_id, section):
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))
    if section not in SECTIONS:
        section = 'water'

    if section == 'lab':
        return render_template(
            'analyses/lab.html',
            project=project,
            section=section,
            reports=[lab_data.decorate(report)
                     for report in lab_data.records(project)],
            groups=lab_data.GROUPS,
            depths=lab_data.DEPTHS,
            today=datetime.date.today().isoformat(),
        )

    records = _records(project)

    water_rows, water_history, water_total = [], [], 0
    zone_rows, sector_rows, land, soil_history, soil_total = [], [], {}, [], 0
    synthesis_rows, summary = [], {}

    if section == 'water':
        water_rows = _water_rows(project, records)
        water_history, water_total = _water_history(records)
    elif section == 'soil':
        zone_rows = _zone_score_rows(project, records)
        sector_rows = _sector_score_rows(zone_rows)
        land = _land_summary(zone_rows, records)
        soil_history, soil_total = _soil_history(records)
    else:
        synthesis_rows, summary = _synthesis_rows(project, records)

    return render_template(
        'analyses/index.html',
        project=project,
        section=section,
        water_rows=water_rows,
        water_history=water_history,
        water_total=water_total,
        zone_rows=zone_rows,
        sector_rows=sector_rows,
        land=land,
        soil_rows=soil_history,
        soil_total=soil_total,
        synthesis_rows=synthesis_rows,
        summary=summary,
        zones=_zones(project),
        water_points=_water_points(project),
        indicators=scoring.SOIL_INDICATORS,
        history_limit=HISTORY_LIMIT,
        today=datetime.date.today().isoformat(),
    )


@analyses_bp.route('/<int:project_id>')
@analyses_bp.route('/<int:project_id>/index')
@login_required
def index(project_id):
    return _section_view(project_id, 'water')


# The canonical route is registered last: url_for() builds the first rule
# registered for an endpoint, so the tab keeps the clean /water, /soil, /synthes
# URLs while the spelled-out aliases still answer.
@analyses_bp.route('/<int:project_id>/water-analysis')
@analyses_bp.route('/<int:project_id>/water_analysis')
@analyses_bp.route('/<int:project_id>/water')
@login_required
def water(project_id):
    return _section_view(project_id, 'water')


@analyses_bp.route('/<int:project_id>/soil-analysis')
@analyses_bp.route('/<int:project_id>/soil_analysis')
@analyses_bp.route('/<int:project_id>/soil')
@login_required
def soil(project_id):
    return _section_view(project_id, 'soil')


@analyses_bp.route('/<int:project_id>/synthesis')
@analyses_bp.route('/<int:project_id>/synthese')
@analyses_bp.route('/<int:project_id>/synthes')
@login_required
def synthes(project_id):
    return _section_view(project_id, 'synthes')


# ---------------------------------------------------------------------------
# 4. Lab: the laboratory reports of the project, as delivered
# ---------------------------------------------------------------------------
@analyses_bp.route('/<int:project_id>/lab-report')
@analyses_bp.route('/<int:project_id>/lab_reports')
@analyses_bp.route('/<int:project_id>/lab-reports')
@analyses_bp.route('/<int:project_id>/lab')
@login_required
def lab(project_id):
    return _section_view(project_id, 'lab')


@analyses_bp.route('/<int:project_id>/lab/add', methods=['POST'])
@login_required
def lab_add(project_id):
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))

    reports = lab_data.records(project)
    created_by = str(getattr(current_user, 'full_name', '') or '')
    report = lab_data.build_report(request.form, lab_data.next_id(reports),
                                   created_by=created_by)
    if report is None:
        flash('Enter at least one value of the analysis / '
              'أدخل قيمة واحدة على الأقل من التحليل', 'warning')
        return redirect(url_for('analyses.lab', project_id=project_id))

    reports.append(report)
    lab_data.save(project_id, project, reports)
    flash('Laboratory report saved / تم حفظ تقرير المخبر', 'success')
    return redirect(url_for('analyses.lab', project_id=project_id))


@analyses_bp.route('/<int:project_id>/lab/remove', methods=['POST'])
@login_required
def lab_remove(project_id):
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))

    try:
        record_id = int((request.form.get('record_id') or '').strip())
    except ValueError:
        record_id = None

    reports = lab_data.records(project)
    kept = [report for report in reports if report.get('id') != record_id]
    if len(kept) == len(reports):
        flash('Report not found / التقرير غير موجود', 'warning')
        return redirect(url_for('analyses.lab', project_id=project_id))

    lab_data.save(project_id, project, kept)
    flash('Laboratory report removed / تمت إزالة تقرير المخبر', 'success')
    return redirect(url_for('analyses.lab', project_id=project_id))
