"""Actuality tab: the day-to-day running of the project.

Sub-sections (after Follow Up):

  1. Activities  - what is done on the site, by date and zone
  2. Live Camera - the camera feeds watching the land
  3. Quotes      - the quotations received from a supplier, with its PDF
  4. Suppliers   - who the project buys from
  5. Workers     - who works on the site
  6. Payments    - what was paid, to whom and how

Every section is a list of records kept on the project document, under
``project.actuality``::

    actuality.activities[] {id, date, activity, zone, responsible, status, cost, notes}
    actuality.camera[]     {id, name, location, stream_url, notes}
    actuality.quotes[]     {id, date, reference, supplier, scope, amount, status,
                            document, document_name, notes}
    actuality.suppliers[]  {id, name, category, contact, phone, address, notes}
    actuality.workers[]    {id, name, role, phone, daily_rate, start_date, notes}
    actuality.payments[]   {id, date, payee, category, amount, method, reference, notes}

The six pages share one template (``actuality/section.html``), so a section is
described once here: its labels, its form fields and the columns it lists.
"""

from __future__ import annotations

import datetime
import os

from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, url_for)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from irrigation.access import require_project
from irrigation.extensions import mongo

actuality_bp = Blueprint('actuality', __name__, url_prefix='/actuality')


def _field(name, label_en, label_ar, kind='text', col=3, required=False,
           options=None):
    return {'name': name, 'label_en': label_en, 'label_ar': label_ar,
            'type': kind, 'col': col, 'required': required,
            'options': options or []}


#: The tab order is the order of this mapping.
SECTIONS = {
    'activities': {
        'key': 'activities',
        'title_en': 'Activities', 'title_ar': 'الأنشطة',
        'icon': 'bi-calendar-check',
        'intro_en': 'The work carried out on the site, by date and zone',
        'intro_ar': 'الأعمال المنفذة في الأرض حسب التاريخ والمنطقة',
        'fields': [
            _field('date', 'Date', 'التاريخ', 'date', 2),
            _field('activity', 'Activity', 'النشاط', 'text', 4, True),
            _field('zone', 'Sector / Zone', 'القطاع / المنطقة', 'zone', 3),
            _field('responsible', 'Responsible', 'المسؤول', 'text', 3),
            _field('status', 'Status', 'الحالة', 'select', 2,
                   options=('Planned', 'In progress', 'Done', 'Cancelled')),
            _field('cost', 'Cost', 'التكلفة', 'number', 2),
            _field('notes', 'Notes', 'ملاحظات', 'text', 8),
        ],
        'columns': ('date', 'activity', 'zone', 'responsible', 'status', 'cost',
                    'notes'),
        'total': 'cost',
    },
    'camera': {
        'key': 'camera',
        'title_en': 'Live Camera', 'title_ar': 'الكاميرا المباشرة',
        'icon': 'bi-camera-video',
        'intro_en': 'The cameras watching the land, live',
        'intro_ar': 'الكاميرات التي تراقب الأرض مباشرة',
        'fields': [
            _field('name', 'Camera', 'الكاميرا', 'text', 4, True),
            _field('location', 'Location', 'الموقع', 'text', 4),
            _field('stream_url', 'Stream URL', 'رابط البث', 'url', 4, True),
            _field('notes', 'Notes', 'ملاحظات', 'text', 12),
        ],
        'columns': ('name', 'location', 'stream_url', 'notes'),
    },
    'quotes': {
        'key': 'quotes',
        'title_en': 'Quotes', 'title_ar': 'عروض الأسعار',
        'icon': 'bi-file-earmark-text',
        'intro_en': 'The quotations received from the suppliers, for purchase '
                    'and for work / installation, with their PDF document',
        'intro_ar': 'عروض الأسعار الواردة من المزودين، للشراء وللأشغال والتركيب، '
                    'مع وثيقة PDF',
        'fields': [
            _field('date', 'Date', 'التاريخ', 'date', 2),
            _field('reference', 'Reference', 'المرجع', 'text', 3),
            _field('supplier', 'Supplier', 'المزود', 'supplier', 3, True),
            _field('scope', 'For', 'الغرض', 'select', 4,
                   options=('Purchase', 'Work / installation',
                            'Purchase + work / installation')),
            _field('amount', 'Amount', 'المبلغ', 'number', 2),
            _field('status', 'Status', 'الحالة', 'select', 2,
                   options=('Received', 'Under review', 'Selected',
                            'Rejected')),
            _field('document', 'Quote PDF', 'عرض السعر (PDF)', 'file', 4),
            _field('notes', 'Notes', 'ملاحظات', 'text', 8),
        ],
        'columns': ('date', 'reference', 'supplier', 'scope', 'amount',
                    'status', 'document', 'notes'),
        'total': 'amount',
    },
    'suppliers': {
        'key': 'suppliers',
        'title_en': 'Supplier', 'title_ar': 'المزود',
        'icon': 'bi-truck',
        'intro_en': 'Who the project buys plants, pipes and fertiliser from',
        'intro_ar': 'من يشتري منه المشروع النباتات والأنابيب والأسمدة',
        'fields': [
            _field('name', 'Supplier', 'المزود', 'text', 4, True),
            _field('category', 'Category', 'الصنف', 'select', 3,
                   options=('Plants', 'Fertilizer', 'Pipes & Fittings',
                            'Equipment', 'Services', 'Other')),
            _field('contact', 'Contact', 'جهة الاتصال', 'text', 3),
            _field('phone', 'Phone', 'الهاتف', 'text', 2),
            _field('address', 'Address', 'العنوان', 'text', 6),
            _field('notes', 'Notes', 'ملاحظات', 'text', 6),
        ],
        'columns': ('name', 'category', 'contact', 'phone', 'address', 'notes'),
    },
    'workers': {
        'key': 'workers',
        'title_en': 'Worker', 'title_ar': 'العامل',
        'icon': 'bi-person-badge',
        'intro_en': 'Who works on the site and at what daily rate',
        'intro_ar': 'من يعمل في الأرض وبأي أجر يومي',
        'fields': [
            _field('name', 'Worker', 'العامل', 'text', 4, True),
            _field('role', 'Role', 'الوظيفة', 'select', 3,
                   options=('Manager', 'Technician', 'Irrigator', 'Driver',
                            'Guard', 'Seasonal')),
            _field('phone', 'Phone', 'الهاتف', 'text', 2),
            _field('daily_rate', 'Daily rate', 'الأجر اليومي', 'number', 2),
            _field('start_date', 'Start date', 'تاريخ البدء', 'date', 2),
            _field('notes', 'Notes', 'ملاحظات', 'text', 6),
        ],
        'columns': ('name', 'role', 'phone', 'daily_rate', 'start_date', 'notes'),
        'total': 'daily_rate',
    },
    'payments': {
        'key': 'payments',
        'title_en': 'Payment', 'title_ar': 'الدفع',
        'icon': 'bi-cash-coin',
        'intro_en': 'What was paid, to whom and how',
        'intro_ar': 'ما دُفع ولمن وبأي طريقة',
        'fields': [
            _field('date', 'Date', 'التاريخ', 'date', 2),
            _field('payee', 'Paid to', 'المدفوع له', 'text', 4, True),
            _field('category', 'Category', 'الصنف', 'select', 3,
                   options=('Supplier', 'Worker', 'Equipment', 'Services',
                            'Other')),
            _field('amount', 'Amount', 'المبلغ', 'number', 2),
            _field('method', 'Method', 'الطريقة', 'select', 2,
                   options=('Cash', 'Bank transfer', 'Cheque', 'Card')),
            _field('reference', 'Reference', 'المرجع', 'text', 3),
            _field('notes', 'Notes', 'ملاحظات', 'text', 6),
        ],
        'columns': ('date', 'payee', 'category', 'amount', 'method', 'reference',
                    'notes'),
        'total': 'amount',
    },
}

SECTION_KEYS = tuple(SECTIONS)


# ---------------------------------------------------------------------------
# Project, record and form helpers
# ---------------------------------------------------------------------------
def _project_or_redirect(project_id):
    project = require_project(project_id)
    if not project:
        return None
    project['_id'] = str(project['_id'])
    return project


def _records(project):
    """The project's actuality records, one list per section."""
    raw = project.get('actuality')
    if not isinstance(raw, dict):
        raw = {}
    data = {}
    for key in SECTION_KEYS:
        value = raw.get(key)
        data[key] = ([dict(record) for record in value if isinstance(record, dict)]
                     if isinstance(value, list) else [])
    return data


def _save(project_id, data):
    mongo.db.projects.update_one({'id': int(project_id)},
                                 {'$set': {'actuality': data}})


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
            zones.append({'label': '%s — %s' % (sector_name, zone_name)})
    return zones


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


def _value(field):
    kind = field['type']
    if kind == 'number':
        return _number(field['name'])
    if kind == 'date':
        return _date(field['name'])
    if kind == 'file':
        return None
    return _text(field['name'])


def _save_document(project_id, record_id, upload):
    """Store a supplier's quote PDF; returns ``(path, original name)``.

    ``(None, None)`` means no file was sent; ``(None, name)`` means the file
    sent was not a PDF.
    """
    if upload is None or not getattr(upload, 'filename', ''):
        return None, None
    name = secure_filename(upload.filename) or 'quote'
    extension = os.path.splitext(name)[1].lower()
    if extension not in QUOTE_DOCUMENT_EXTENSIONS:
        return None, name
    folder = os.path.join(current_app.config.get('UPLOAD_FOLDER', 'uploads'),
                          'actuality', str(project_id))
    os.makedirs(folder, exist_ok=True)
    stamp = int(datetime.datetime.now().timestamp())
    stored = 'quote_%s_%s%s' % (record_id, stamp, extension)
    upload.save(os.path.join(folder, stored))
    return 'actuality/%s/%s' % (project_id, stored), name


def _section_document(key):
    """A section as the template sees it: fields, listed columns, total."""
    section = dict(SECTIONS[key])
    by_name = {field['name']: field for field in section['fields']}
    section['columns'] = [by_name[name] for name in section['columns']]
    return section


def _total(rows, section):
    name = section.get('total')
    if not name:
        return None
    total = 0.0
    for record in rows:
        value = record.get(name)
        if isinstance(value, (int, float)):
            total += float(value)
    return total


def _back(key, project_id):
    return redirect(url_for('actuality.%s' % key, project_id=project_id))


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
@login_required
def _page(key, project_id):
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))
    section = _section_document(key)
    records = _records(project)
    rows = records[key]
    suppliers = [record.get('name') for record in records['suppliers']
                 if record.get('name')]
    return render_template('actuality/section.html', project=project,
                           section=section, rows=rows, zones=_zones(project),
                           suppliers=suppliers,
                           today=datetime.date.today().isoformat(),
                           total=_total(rows, section))


@login_required
def _add(section, project_id):
    if section not in SECTIONS:
        flash('Unknown section / قسم غير معروف', 'danger')
        return redirect(url_for('project.index'))
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))

    values = {}
    missing = []
    for field in SECTIONS[section]['fields']:
        value = _value(field)
        if field['required'] and value in (None, ''):
            missing.append(field['label_en'])
        values[field['name']] = value
    if missing:
        flash('Missing: %s / حقول ناقصة: %s' % (', '.join(missing),
                                               '، '.join(missing)), 'warning')
        return _back(section, project_id)

    data = _records(project)
    record = {'id': _next_id(data[section])}
    record.update(values)
    for field in SECTIONS[section]['fields']:
        if field['type'] != 'file':
            continue
        stored, original = _save_document(project_id, record['id'],
                                         request.files.get(field['name']))
        if stored:
            record['document'] = stored
            record['document_name'] = original
        elif original:
            flash('The quote document must be a PDF / '
                  'وثيقة عرض السعر يجب أن تكون PDF', 'warning')
    record['created_at'] = datetime.datetime.now().replace(
        microsecond=0).isoformat(sep=' ')
    record['created_by'] = getattr(current_user, 'username', '')
    data[section].append(record)
    _save(project_id, data)
    flash('%s saved / تم الحفظ' % SECTIONS[section]['title_en'], 'success')
    return _back(section, project_id)


@login_required
def _delete(section, project_id, record_id):
    if section not in SECTIONS:
        flash('Unknown section / قسم غير معروف', 'danger')
        return redirect(url_for('project.index'))
    project = _project_or_redirect(project_id)
    if not project:
        return redirect(url_for('project.index'))

    data = _records(project)
    remaining = [record for record in data[section]
                 if record.get('id') != record_id]
    if len(remaining) == len(data[section]):
        flash('Record not found / السجل غير موجود', 'warning')
        return _back(section, project_id)

    data[section] = remaining
    _save(project_id, data)
    flash('Record deleted / تم الحذف', 'success')
    return _back(section, project_id)


#: A supplier's quote is a PDF document.
QUOTE_DOCUMENT_EXTENSIONS = ('.pdf',)


#: One view per sub-tab.  They are written out instead of generated so the UI
#: registry - which reads the view function named after the endpoint - finds
#: each page and the template it renders.
@actuality_bp.route('/<int:project_id>/activities')
def activities(project_id):
    return _page('activities', project_id)


@actuality_bp.route('/<int:project_id>/camera')
def camera(project_id):
    return _page('camera', project_id)


@actuality_bp.route('/<int:project_id>/quotes')
def quotes(project_id):
    return _page('quotes', project_id)


@actuality_bp.route('/<int:project_id>/suppliers')
def suppliers(project_id):
    return _page('suppliers', project_id)


@actuality_bp.route('/<int:project_id>/workers')
def workers(project_id):
    return _page('workers', project_id)


@actuality_bp.route('/<int:project_id>/payments')
def payments(project_id):
    return _page('payments', project_id)


actuality_bp.add_url_rule('/<int:project_id>/<section>/add', endpoint='add',
                          view_func=_add, methods=['POST'])
actuality_bp.add_url_rule('/<int:project_id>/<section>/<int:record_id>/delete',
                          endpoint='delete', view_func=_delete, methods=['POST'])
