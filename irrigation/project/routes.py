import os
import re
from datetime import datetime
from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, current_app, send_file
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from irrigation.access import (ROLE_PROJECT_ADMIN, ROLE_PROJECT_OWNER,
                               editor_required, find_project, project_query,
                               require_project)
from irrigation.extensions import mongo
from irrigation.models import get_next_id, serialize_doc
from irrigation.events import catalog, emit
from irrigation.utils.kml import parse_kml_content, parse_kmz_file, export_project_to_kml
from irrigation.utils.kml_elevation import KML_SUFFIXES, KmlElevation
from irrigation.utils.whatsapp import send_whatsapp, whatsapp_configured
from bson import ObjectId

project_bp = Blueprint('project', __name__)


def _empty_components():
    return {
        'valves': [],
        'connectors': [],
        'reductions': [],
        'air_removal': [],
        'pressure_reduction': [],
        'terminators': [],
    }


def _land(project):
    """Land section of the two-collection model (kept in sync with the app)."""
    spec = _get_spec(project)
    return {
        'map': project.get('boundary'),
        'kml_file': project.get('kml_file'),
        'kml_features': project.get('kml_features') or [],
        'documents': spec.get('land_documents') or [],
    }


def _boundary_metrics(boundary):
    """Area (m²) and perimeter (m) of the land boundary, measured in UTM meters."""
    metrics = {'area_m2': None, 'perimeter_m': None}
    if not boundary:
        return metrics
    try:
        from shapely.geometry import shape as shp_shape
        from irrigation.engineering.projection import projected_shape

        geo = shp_shape(boundary)
        center = geo.centroid
        projected = projected_shape(boundary, center.x, center.y)
        metrics['area_m2'] = round(projected.area, 2)
        metrics['perimeter_m'] = round(projected.length, 1)
    except Exception:
        pass
    return metrics


def _default_spec():
    """Default project specification (owner, configuration, rules, tree plan)."""
    return {
        'owner': {'name': '', 'email': '', 'phone': ''},
        'config': {
            'zones_per_sector': 2,
            'row_spacing_m': 3.0,
            'emitter_flow_lph': 2.0,
            'emitters_per_tree': 2,
        },
        'rules': {
            'area_per_sector_m2': 10000,
            'min_sector_area_m2': 5000,
            'max_sector_area_m2': 50000,
            'min_zones_per_sector': 1,
            'max_zones_per_sector': 8,
        },
        'tree_plan': [
            {'variety_en': 'Olive', 'variety_ar': 'زيتون', 'percentage': 60, 'scope': 'per_sector', 'tree_spacing_m': 5.0},
            {'variety_en': 'Almond', 'variety_ar': 'لوز', 'percentage': 40, 'scope': 'per_sector', 'tree_spacing_m': 6.0},
        ],
        'land_documents': [],
        'water_sources': [],
    }


def _deep_merge(defaults, override):
    """Merge override dict into defaults recursively (keeps default keys)."""
    result = dict(defaults)
    if not isinstance(override, dict):
        return result
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _get_spec(project):
    spec = _default_spec()
    if project and project.get('spec'):
        spec = _deep_merge(spec, project['spec'])
    return spec


#: Water-source keys this settings form edits; everything else a source
#: carries (id, footprint, depth, diameter ...) is kept as it is.
_WS_FORM_KEYS = {'type', 'name', 'lat', 'lng', 'flow_lpm', 'notes', 'validated'}


def _source_signature(source):
    """Fields whose change makes a validated water source unvalidated again."""
    return (
        str(source.get('type') or ''),
        str(source.get('name') or ''),
        source.get('lat'),
        source.get('lng'),
        source.get('flow_lpm'),
        str(source.get('notes') or ''),
    )


def _spec_from_form(request, existing_sources=None):
    """Build a spec dict from the project settings form.

    ``existing_sources`` carries the id, the Arabic name and the validation of
    the sources already stored, so saving this form keeps the Water Resource
    tabs pointing at the same rows (a row removed in the browser shifts every
    ``ws_*`` list, hence the hidden ``ws_id``).
    """
    def f(name, cast=str, default=None):
        value = request.form.get(name, '').strip()
        if not value:
            return default
        try:
            return cast(value)
        except (TypeError, ValueError):
            return default

    varieties_en = request.form.getlist('tree_variety_en')
    varieties_ar = request.form.getlist('tree_variety_ar')
    percentages = request.form.getlist('tree_percentage')
    scopes = request.form.getlist('tree_scope')
    tree_spacings = request.form.getlist('tree_spacing')

    tree_plan = []
    for i, en in enumerate(varieties_en):
        en = en.strip()
        if not en:
            continue
        spacing = tree_spacings[i].strip() if i < len(tree_spacings) else ''
        try:
            spacing = float(spacing) if spacing else 0
        except ValueError:
            spacing = 0
        tree_plan.append({
            'variety_en': en,
            'variety_ar': varieties_ar[i].strip() if i < len(varieties_ar) else '',
            'percentage': percentages[i].strip() if i < len(percentages) else '',
            'scope': scopes[i].strip() if i < len(scopes) else 'per_sector',
            'tree_spacing_m': spacing,
        })

    # Water sources (wells, basins, other)
    ws_types = request.form.getlist('ws_type')
    ws_names = request.form.getlist('ws_name')
    ws_lats = request.form.getlist('ws_lat')
    ws_lngs = request.form.getlist('ws_lng')
    ws_flows = request.form.getlist('ws_flow_lpm')
    ws_notes = request.form.getlist('ws_notes')
    ws_ids = request.form.getlist('ws_id')
    known = {source['id']: source for source in (existing_sources or [])
             if isinstance(source.get('id'), int)}
    water_sources = []
    for i, wtype in enumerate(ws_types):
        wtype = wtype.strip().lower()
        name = ws_names[i].strip() if i < len(ws_names) else ''
        lat_s = ws_lats[i].strip() if i < len(ws_lats) else ''
        lng_s = ws_lngs[i].strip() if i < len(ws_lngs) else ''
        if not wtype and not name and not lat_s:
            continue
        try:
            lat = float(lat_s) if lat_s else None
        except ValueError:
            lat = None
        try:
            lng = float(lng_s) if lng_s else None
        except ValueError:
            lng = None
        flow_s = ws_flows[i].strip() if i < len(ws_flows) else ''
        try:
            flow = float(flow_s) if flow_s else None
        except ValueError:
            flow = None
        raw_id = ws_ids[i].strip() if i < len(ws_ids) else ''
        previous = known.get(int(raw_id)) if raw_id.isdigit() else None
        previous = previous or {}
        # The Water Resource tabs own the attributes (depth, footprint, ...),
        # so they are carried over untouched by a settings save.
        entry = {key: value for key, value in previous.items()
                 if key not in _WS_FORM_KEYS}
        entry.update({
            'type': wtype or 'other',
            'name': name,
            'name_ar': previous.get('name_ar') or '',
            'lat': lat,
            'lng': lng,
            'flow_lpm': flow,
            'notes': ws_notes[i].strip() if i < len(ws_notes) else '',
        })
        # Editing the source resets its validation; an untouched row keeps it.
        entry['validated'] = bool(previous.get('validated')) and (
            _source_signature(previous) == _source_signature(entry))
        water_sources.append(entry)

    # New rows (added with the table's + button) get the next free id.
    used = {source['id'] for source in water_sources
            if isinstance(source.get('id'), int)}
    nxt = (max(used) + 1) if used else 1
    for source in water_sources:
        if 'id' in source:
            continue
        while nxt in used:
            nxt += 1
        source['id'] = nxt
        used.add(nxt)

    return {
        'owner': {
            'name': f('owner_name'),
            'email': f('owner_email'),
            'phone': f('owner_phone'),
        },
        'config': {
            'zones_per_sector': f('zones_per_sector', int, 2),
            'row_spacing_m': f('row_spacing_m', float, 3.0),
            'emitter_flow_lph': f('emitter_flow_lph', float, 2.0),
            'emitters_per_tree': f('emitters_per_tree', int, 2),
        },
        'rules': {
            'area_per_sector_m2': f('area_per_sector_m2', int, 10000),
            'min_sector_area_m2': f('min_sector_area_m2', int, 5000),
            'max_sector_area_m2': f('max_sector_area_m2', int, 50000),
            'min_zones_per_sector': f('min_zones_per_sector', int, 1),
            'max_zones_per_sector': f('max_zones_per_sector', int, 8),
        },
        'tree_plan': tree_plan or _default_spec()['tree_plan'],
        'water_sources': water_sources,
    }


def _project_admins():
    """Active users with the Project Admin profile, sorted by name."""
    return list(mongo.db.users.find({
        'profile': ROLE_PROJECT_ADMIN,
        'is_active': True,
    }).sort('full_name', 1))


def _project_owners():
    """Active users with the Project Owner profile, sorted by name."""
    return list(mongo.db.users.find({
        'profile': ROLE_PROJECT_OWNER,
        'is_active': True,
    }).sort('full_name', 1))


def _owner_from_form():
    """Project Owner selected in the request, or ``None`` if not valid."""
    raw = request.form.get('owner_user_id', '').strip()
    if not raw.isdigit():
        return None
    return mongo.db.users.find_one({
        'id': int(raw),
        'profile': ROLE_PROJECT_OWNER,
        'is_active': True,
    })


def _owner_username(full_name):
    """Login generated for an owner account created with the project.

    Two words: the initial of the first word plus the first three letters of
    the family name — "Karim Ouljihate" → ``koul``.  Three words or more: the
    initial of the first two words plus the first two letters of the last one
    — "Mohamed Ali Trabelsi" → ``matr``.  A single word is cut to four
    letters.  The result is lower-cased and keeps letters and digits only, so
    an Arabic name still makes a usable login.
    """
    words = [w for w in re.split(r'\s+', (full_name or '').strip()) if w]
    if not words:
        return ''
    if len(words) == 2:
        raw = words[0][:1] + words[1][:3]
    elif len(words) > 2:
        raw = words[0][:1] + words[1][:1] + words[-1][:2]
    else:
        raw = words[0][:4]
    return ''.join(ch for ch in raw if ch.isalnum()).lower()


def _free_username(base):
    """``base``, or base + counter when that login is already taken."""
    if not base:
        return None
    candidate, n = base, 2
    while mongo.db.users.find_one({'username': candidate}):
        candidate = '%s%d' % (base, n)
        n += 1
    return candidate


def _create_owner_account(owner_info):
    """New Project Owner account built from the Owner form fields.

    Returns ``(user_doc, one_time_password)``.  ``ValueError`` carries a
    bilingual message when the fields cannot make an account, so the caller
    can flash it and refuse the save.
    """
    from irrigation.auth.routes import _temporary_password
    from irrigation.auth.user import User

    name = (owner_info.get('name') or '').strip()
    email = (owner_info.get('email') or '').strip().lower()
    phone = (owner_info.get('phone') or '').strip()

    if not email:
        raise ValueError('The owner e-mail is required to create the account / '
                         'البريد الإلكتروني مطلوب لإنشاء حساب المالك')
    if mongo.db.users.find_one({'email': email}):
        raise ValueError('A user with this e-mail already exists / '
                         'يوجد مستخدم بهذا البريد الإلكتروني')

    username = _free_username(_owner_username(name))
    if not username:
        raise ValueError('The owner name is too short to make a username / '
                         'الاسم قصير جداً لتوليد اسم مستخدم')

    temporary = _temporary_password()
    created_at = datetime.utcnow()
    user_doc = {
        'id': get_next_id('users'),
        'full_name': name,
        'username': username,
        'email': email,
        'phone': phone,
        # No password has been chosen yet.  Login checks password_hash first,
        # so it holds an unusable hash: only the one-time password below opens
        # the account, and it forces a new password on the first sign-in.
        'password_hash': User.set_password(_temporary_password()),
        'temp_password_hash': User.set_password(temporary),
        'temp_password_created_at': created_at,
        'must_change_password': False,
        'profile': ROLE_PROJECT_OWNER,
        'cin': '',
        'photo': None,
        'is_active': True,
        'created_at': created_at,
    }
    mongo.db.users.insert_one(user_doc)
    return user_doc, temporary


def _deliver_temp_password(user_doc, password):
    """Send the one-time password by e-mail/WhatsApp; returns a flash tuple."""
    from irrigation.auth.routes import (_temporary_password_email,
                                        _temporary_password_whatsapp)
    from irrigation.utils.mailer import send_email

    status = send_email(user_doc['email'],
                        'Temporary password / كلمة مرور مؤقتة',
                        _temporary_password_email(user_doc, password))
    whatsapp_status = None
    if user_doc.get('phone'):
        whatsapp_status, _ = send_whatsapp(
            user_doc['phone'], _temporary_password_whatsapp(user_doc, password))

    delivered = []
    if status == 'sent':
        delivered.append(('e-mail', 'البريد الإلكتروني'))
    if whatsapp_status == 'sent':
        delivered.append(('WhatsApp', 'واتساب'))
    if delivered:
        return ('A one-time password was sent by %s / '
                'أُرسلت كلمة مرور مؤقتة عبر %s'
                % (', '.join(pair[0] for pair in delivered),
                   '، '.join(pair[1] for pair in delivered)), 'success')
    if status == 'logged' or whatsapp_status == 'logged':
        return ('Delivery is not configured, so the one-time password was '
                'written to the server log / لم تُضبط وسيلة الإرسال، لذا كُتبت '
                'كلمة المرور المؤقتة في سجل الخادم', 'info')
    return ('The one-time password could not be sent; it was written to the '
            'server log / تعذر إرسال كلمة المرور المؤقتة، وكُتبت في سجل '
            'الخادم', 'warning')


def _admin_from_form():
    """Project Admin selected in the request, or ``None`` if not valid."""
    raw = request.form.get('admin_user_id', '').strip()
    if not raw.isdigit():
        return None
    return mongo.db.users.find_one({
        'id': int(raw),
        'profile': ROLE_PROJECT_ADMIN,
        'is_active': True,
    })


def _default_admin_id(admins):
    """Admin to preselect: the one just created, else the current user, else
    the first available Project Admin."""
    ids = [admin['id'] for admin in admins]
    requested = request.args.get('admin_user_id', '').strip()
    if requested.isdigit() and int(requested) in ids:
        return int(requested)
    if getattr(current_user, 'profile', None) == ROLE_PROJECT_ADMIN and int(current_user.id) in ids:
        return int(current_user.id)
    return ids[0] if ids else None


def _land_documents_from_request(project_id, previous_docs=None):
    """Parse the Land Documents rows (category/name/reference/notes/file) from
    the settings form, save uploaded files, and return the new document list."""
    import datetime

    categories = request.form.getlist('doc_category')
    names = request.form.getlist('doc_name')
    references = request.form.getlist('doc_reference')
    notes = request.form.getlist('doc_notes')
    files = request.files.getlist('doc_file')

    upload_dir = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    docs = []
    for i, name in enumerate(names):
        name = name.strip()
        if not name:
            continue
        entry = {
            'category': (categories[i].strip().lower() if i < len(categories) else 'land') or 'land',
            'name': name,
            'reference': references[i].strip() if i < len(references) else '',
            'notes': notes[i].strip() if i < len(notes) else '',
            'file': None,
            'file_original': None,
        }
        if i < len(files) and files[i] and files[i].filename:
            original = secure_filename(files[i].filename)
            stored = f'project_{project_id}_{int(datetime.datetime.utcnow().timestamp())}_{original}'
            os.makedirs(upload_dir, exist_ok=True)
            files[i].save(os.path.join(upload_dir, stored))
            entry['file'] = stored
            entry['file_original'] = files[i].filename
        docs.append(entry)

    # Delete stored files that are no longer referenced by any kept document.
    kept_files = {d['file'] for d in docs if d.get('file')}
    for old in (previous_docs or []):
        old_file = old.get('file')
        if old_file and old_file not in kept_files:
            try:
                os.remove(os.path.join(upload_dir, old_file))
            except OSError:
                pass
    return docs


@project_bp.route('/')
@login_required
def index():
    projects = list(mongo.db.projects.find(project_query()).sort('created_at', -1))
    owner_ids = {int(p['user_id']) for p in projects if p.get('user_id')}
    owner_ids |= {int(p['owner_user_id']) for p in projects if p.get('owner_user_id')}
    owners = {
        user['id']: user.get('full_name') or user.get('username') or ''
        for user in mongo.db.users.find({'id': {'$in': list(owner_ids)}})
    }
    for p in projects:
        spec_owner = (p.get('spec') or {}).get('owner') or {}
        # The owner is the linked Project Owner account, then the person
        # recorded in the project settings.  The account that created the
        # project is only a fallback: a Project Admin often creates the project
        # on behalf of the landowner.
        p['owner_name'] = (
            owners.get(int(p.get('owner_user_id') or 0))
            or spec_owner.get('name')
            or owners.get(int(p.get('user_id') or 0))
            or ''
        )
        p['_id'] = str(p['_id'])
    return render_template('project/index.html', projects=projects)


@project_bp.route('/create', methods=['GET', 'POST'])
@login_required
@editor_required
def create():
    if request.method == 'POST':
        project_admin = _admin_from_form()
        if not project_admin:
            flash('Select a Project Admin for the project / اختر مسؤولاً للمشروع', 'danger')
            return redirect(url_for('project.create'))

        name = request.form.get('name', '').strip()
        location = request.form.get('location', '').strip()
        description = request.form.get('description', '').strip()
        water_source_lat = request.form.get('water_source_lat', '').strip()
        water_source_lng = request.form.get('water_source_lng', '').strip()

        # Manual land boundary coordinates
        boundary_coords = request.form.get('boundary_coords', '').strip()

        spec = _spec_from_form(request)

        # The Project Owner account linked to the project: it is what lets the
        # landowner see the project when a Project Admin created it.  Filled
        # Owner fields win over the dropdown — they create that account on the
        # spot, with a generated username and a one-time password.
        owner_info = spec.setdefault('owner', {})
        project_owner = None
        if (owner_info.get('name') or '').strip():
            try:
                project_owner, temporary = _create_owner_account(owner_info)
            except ValueError as error:
                flash(str(error), 'danger')
                return redirect(url_for('project.create'))
            owner_info['username'] = project_owner['username']
            flash('Project Owner account created: %s / '
                  'تم إنشاء حساب مالك المشروع: %s'
                  % (project_owner['username'], project_owner['username']),
                  'success')
            flash(*_deliver_temp_password(project_owner, temporary))
        else:
            project_owner = _owner_from_form()
            if project_owner:
                for field, value in (('name', project_owner.get('full_name') or project_owner.get('username')),
                                     ('email', project_owner.get('email')),
                                     ('phone', project_owner.get('phone'))):
                    if not owner_info.get(field) and value:
                        owner_info[field] = value

        project_doc = {
            'id': get_next_id('projects'),
            'user_id': int(current_user.id),
            'admin_user_id': project_admin['id'],
            'owner_user_id': project_owner['id'] if project_owner else None,
            'name': name,
            'location': location,
            'description': description,
            'water_source': {},
            'boundary': None,
            'kml_file': None,
            'status': 'created',
            'spec': spec,
            'land': {'map': None, 'kml_file': None, 'kml_features': [], 'documents': []},
            'water': spec.get('water_sources') or [],
            'network': {'pipes': [], 'components': _empty_components()},
            'sectors': [],
            'reports': {},
            'elevation_models': [],
            'created_at': __import__('datetime').datetime.utcnow()
        }

        if water_source_lat and water_source_lng:
            lat, lng = float(water_source_lat), float(water_source_lng)
            project_doc['water_source'] = {
                'type': 'Point',
                'coordinates': [lng, lat]
            }
            spec['water_sources'] = [{
                'type': 'well',
                'name': 'Water source',
                'lat': lat,
                'lng': lng,
                'flow_lpm': None,
                'notes': 'Created with the project / أُنشئ مع المشروع',
            }]
            project_doc['spec'] = spec
            project_doc['water'] = spec['water_sources']

        if boundary_coords:
            try:
                import json
                coords = json.loads(boundary_coords)
                project_doc['boundary'] = {
                    'type': 'Polygon',
                    'coordinates': [coords]
                }
                project_doc['land']['map'] = project_doc['boundary']
            except Exception:
                flash('Invalid boundary coordinates / إحداثيات الحدود غير صالحة', 'danger')

        result = mongo.db.projects.insert_one(project_doc)
        project_id = project_doc['id']

        emit(catalog.PROJECT_CREATED, {
            'name': name,
            'location': location,
            'status': project_doc['status'],
            'admin_user_id': project_doc['admin_user_id'],
            'owner_user_id': project_doc['owner_user_id'],
            'sector_count': 0,
        }, project_id=project_id)

        flash('Project created successfully / تم إنشاء المشروع بنجاح', 'success')
        return redirect(url_for('project.detail', project_id=project_id))

    project_admins = _project_admins()
    return render_template('project/create.html',
                           project_admins=project_admins,
                           project_owners=_project_owners(),
                           selected_admin_id=_default_admin_id(project_admins))


@project_bp.route('/<int:project_id>')
@login_required
def detail(project_id):
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))

    _ensure_kml_water_sources(project)
    project['_id'] = str(project['_id'])
    spec = _get_spec(project)

    # Get geometry elements for the map
    sectors = list(mongo.db.sectors.find({'project_id': project_id}))
    zones = list(mongo.db.zones.find({'project_id': project_id}))
    network = list(mongo.db.network_elements.find({'project_id': project_id}))
    tree_rows = list(mongo.db.tree_rows.find({'project_id': project_id}))
    trees = list(mongo.db.trees.find({'project_id': project_id}))

    for s in sectors + zones + network + tree_rows + trees:
        s['_id'] = str(s['_id'])

    project_admin = None
    if project.get('admin_user_id'):
        project_admin = mongo.db.users.find_one({'id': int(project['admin_user_id'])})

    # The linked Project Owner account carries the details the owner signs in
    # with; the spec's owner block is what the settings form edits.
    project_owner = None
    if project.get('owner_user_id'):
        try:
            project_owner = mongo.db.users.find_one({'id': int(project['owner_user_id'])})
        except (TypeError, ValueError):
            project_owner = None

    return render_template('project/detail.html',
                           project=project,
                           project_admin=project_admin,
                           project_owner=project_owner,
                           land_info=_boundary_metrics(project.get('boundary')),
                           project_admins=_project_admins(),
                           project_owners=_project_owners(),
                           whatsapp_ready=whatsapp_configured(),
                           spec=spec,
                           sectors=sectors,
                           zones=zones,
                           network=network,
                           tree_rows=tree_rows,
                           trees=trees)


@project_bp.route('/<int:project_id>/settings', methods=['POST'])
@login_required
@editor_required
def settings(project_id):
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))

    spec = _spec_from_form(
        request,
        (project.get('spec') or {}).get('water_sources') or project.get('water') or [],
    )
    spec['land_documents'] = _land_documents_from_request(
        project_id, (project.get('spec') or {}).get('land_documents') or []
    )

    # The Project Owner account is the link that lets that owner open the
    # project.  Linking a different account makes its own details the owner of
    # record, so the settings and the WhatsApp target stay in step with it.
    owner_link = {}
    if 'owner_user_id' in request.form:
        project_owner = _owner_from_form()
        new_owner_id = project_owner['id'] if project_owner else None
        owner_link['owner_user_id'] = new_owner_id
        if project_owner and new_owner_id != project.get('owner_user_id'):
            spec['owner'] = {
                'name': project_owner.get('full_name') or project_owner.get('username') or '',
                'email': project_owner.get('email') or '',
                'phone': project_owner.get('phone') or '',
            }

    # Keep the legacy single Point (used by regeneration/hydrology/elevation
    # and KML export) in sync with the first water source that has a position.
    update_fields = {
        'spec': spec,
        'land': _land({**project, 'spec': spec}),
        'water': spec.get('water_sources') or [],
        **owner_link,
    }
    for w in spec['water_sources']:
        if w.get('lat') is not None and w.get('lng') is not None:
            update_fields['water_source'] = {
                'type': 'Point',
                'coordinates': [w['lng'], w['lat']]
            }
            break
    if 'location' in request.form:
        update_fields['location'] = request.form.get('location', '').strip()
    if 'admin_user_id' in request.form:
        project_admin = _admin_from_form()
        if project_admin:
            update_fields['admin_user_id'] = project_admin['id']
        else:
            flash('Project Admin not updated / لم يتم تحديث مسؤول المشروع', 'warning')

    mongo.db.projects.update_one(
        {'id': project_id},
        {'$set': update_fields}
    )
    emit(catalog.PROJECT_UPDATED, {
        'fields': sorted(k for k in update_fields
                         if k not in ('spec', 'land', 'water')),
        'water_sources': len(update_fields.get('water') or []),
        'spec_keys': sorted((update_fields.get('spec') or {}).keys()),
    }, project_id=project_id)
    flash('Project settings saved / تم حفظ إعدادات المشروع', 'success')
    return redirect(url_for('project.detail', project_id=project_id))


def _whatsapp_recipient(project, target):
    """Phone and display name of the project admin or of the owner."""
    if target == 'admin':
        admin = mongo.db.users.find_one({'id': int(project.get('admin_user_id') or 0)})
        if not admin:
            return None, ''
        return admin.get('phone'), admin.get('full_name') or admin.get('username') or ''
    owner = (project.get('spec') or {}).get('owner') or {}
    return owner.get('phone'), owner.get('name') or ''


@project_bp.route('/<int:project_id>/whatsapp', methods=['POST'])
@login_required
def whatsapp_message(project_id):
    """Send a direct WhatsApp message to the project admin or the owner."""
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))

    target = request.form.get('target', '').strip().lower()
    message = request.form.get('message', '').strip()
    if target not in ('admin', 'owner'):
        flash('Choose who receives the message / اختر مستلم الرسالة', 'danger')
        return redirect(url_for('project.detail', project_id=project_id))
    if not message:
        flash('Write the message first / اكتب الرسالة أولاً', 'warning')
        return redirect(url_for('project.detail', project_id=project_id))
    if len(message) > 1000:
        flash('The message is limited to 1000 characters / الرسالة محدودة '
              'بـ 1000 حرف', 'warning')
        return redirect(url_for('project.detail', project_id=project_id))

    phone, name = _whatsapp_recipient(project, target)
    if not phone:
        role_en = 'Project Admin' if target == 'admin' else 'Owner'
        role_ar = 'مسؤول المشروع' if target == 'admin' else 'المالك'
        flash('No phone number is saved for the %s / لا يوجد رقم هاتف محفوظ '
              'لـ%s' % (role_en, role_ar), 'warning')
        return redirect(url_for('project.detail', project_id=project_id))

    status, detail = send_whatsapp(phone, message)
    role_en = 'Project Admin' if target == 'admin' else 'Owner'
    role_ar = 'مسؤول المشروع' if target == 'admin' else 'المالك'
    if status == 'sent':
        flash('WhatsApp message sent to the %s (%s) / تم إرسال رسالة واتساب '
              'إلى %s' % (role_en, name or phone, role_ar), 'success')
    elif status == 'logged':
        flash('WhatsApp is not configured, so the message was written to the '
              'server log / لم يُضبط واتساب، لذا كُتبت الرسالة في سجل الخادم',
              'info')
    elif status == 'invalid':
        flash('The %s phone number is not usable for WhatsApp (%s) / رقم %s '
              'غير صالح لواتساب' % (role_en, detail, role_ar), 'danger')
    else:
        flash('The WhatsApp message to the %s could not be sent: %s / تعذر '
              'إرسال رسالة واتساب إلى %s: %s'
              % (role_en, detail, role_ar, detail), 'danger')
    return redirect(url_for('project.detail', project_id=project_id))


@project_bp.route('/<int:project_id>/land_documents/<int:doc_index>/download')
@login_required
def download_land_document(project_id, doc_index):
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))

    docs = (project.get('spec') or {}).get('land_documents') or []
    if doc_index < 0 or doc_index >= len(docs):
        flash('Document not found / الوثيقة غير موجودة', 'danger')
        return redirect(url_for('project.detail', project_id=project_id))

    doc = docs[doc_index]
    stored = doc.get('file')
    if not stored:
        flash('No file attached to this document / لا يوجد ملف مرتبط بهذه الوثيقة', 'warning')
        return redirect(url_for('project.detail', project_id=project_id))

    upload_dir = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    filepath = os.path.join(upload_dir, stored)
    if not os.path.isfile(filepath):
        flash('File missing on server / الملف مفقود على الخادم', 'danger')
        return redirect(url_for('project.detail', project_id=project_id))

    return send_file(filepath, as_attachment=True, download_name=doc.get('file_original') or stored)


def _classify_kml_water_source(name):
    """Classify a KML feature name into a water source type, else ``None``.

    English, French and Arabic names are understood: a basin can be a KML
    *polygon* called "Basin" or "Bassin", not only a Point.
    """
    n = (name or '').strip().lower()
    if not n:
        return None
    if re.search(r'\b(wells?|bores?|borings?|puits?)\b|بئر|آبار|ابار', n):
        return 'well'
    if re.search(r'\b(basins?|bassins?)\b|حوض|أحواض|احواض', n):
        return 'basin'
    if re.search(r'\b(reservoirs?|tanks?|retenues?|r[ée]servoirs?|b[âa]ches?)\b|خزان|خزانات', n):
        return 'reservoir'
    if re.search(r'\b(pumps?|pompes?)\b|مضخة|مضخه|مضخات', n):
        return 'pump'
    if re.search(r'\b(canals?|channels?)\b|قناة|ترعة|قنال|قنوات', n):
        return 'canal'
    if re.search(r'water|source|spring|fountain|مياه|مصدر|عين|لاين|طريق|رواد|نهر|بركة', n):
        return 'other'
    return None


def _kml_feature_kind(feature):
    """Water-source kind of a KML placemark, or ``None``.

    The exporting tool puts the kind in the ``<description>`` ("Well",
    "Basin") while the ``<name>`` is usually only an identifier ("W1").
    Reading the description first is what tells a well from a water source;
    the name stays the fallback for files that label the feature itself
    (a polygon called "Basin 1").
    """
    for text in (feature.get('description'), feature.get('name')):
        kind = _classify_kml_water_source(text)
        if kind:
            return kind
    return None


def _kml_water_latlng(feature):
    """Representative ``(lat, lng)`` of a KML water feature.

    Points use their own position; basins, reservoirs and other water bodies
    arrive as polygons, so their centroid is the point the app stores.
    """
    geometry = feature.get('geometry') or {}
    geom_type = geometry.get('type')
    try:
        if geom_type == 'Point':
            lng, lat = geometry['coordinates'][:2]
            return float(lat), float(lng)
        if geom_type == 'MultiPoint':
            for pt in geometry.get('coordinates') or []:
                if pt:
                    lng, lat = pt[:2]
                    return float(lat), float(lng)
        if geom_type in ('Polygon', 'MultiPolygon'):
            from shapely.geometry import shape as shp_shape

            centroid = shp_shape(geometry).centroid
            return float(centroid.y), float(centroid.x)
    except (TypeError, ValueError, IndexError, AttributeError):
        pass
    return None, None


def _kml_water_entry(feature, filename):
    """Water source entry for a KML point or named water polygon."""
    lat, lng = _kml_water_latlng(feature)
    if lat is None:
        return None
    geometry = feature.get('geometry') or {}
    kind = _kml_feature_kind(feature) or 'other'
    notes = f'Imported from {filename}'
    if geometry.get('type') in ('Polygon', 'MultiPolygon'):
        notes += ' (water body outline)'
    return {
        'type': kind,
        'name': feature.get('name') or '',
        'lat': lat,
        'lng': lng,
        'flow_lpm': None,
        'notes': notes,
    }


def _water_source_key(source):
    return (
        str(source.get('name') or '').strip().lower(),
        round(float(source.get('lat') or 0), 6),
        round(float(source.get('lng') or 0), 6),
    )


def _kml_water_entries(project):
    """Water sources implied by the KML features stored on a project."""
    filename = project.get('kml_file') or 'KML'
    entries = []
    for feature in project.get('kml_features') or []:
        geometry = feature.get('geometry') or {}
        geom_type = geometry.get('type')
        if geom_type not in ('Point', 'MultiPoint', 'Polygon', 'MultiPolygon'):
            continue
        if feature.get('category') in ('boundary', 'sector'):
            continue
        if (geom_type in ('Polygon', 'MultiPolygon')
                and not _kml_feature_kind(feature)):
            continue
        entry = _kml_water_entry(feature, filename)
        if entry:
            entries.append(entry)
    return entries


def _ensure_kml_water_sources(project):
    """List every KML water body in the project's water source list.

    Older imports only turned KML Points into sources, so a basin drawn as a
    polygon stayed an anonymous overlay and never reached the Water Sources
    table (or the map's source markers).  This adds the missing entries once and
    is idempotent, so old projects repair themselves when their page is opened.
    Returns True when the project document changed.
    """
    project_id = project.get('id')
    if project_id is None or not project.get('kml_features'):
        return False

    spec = _get_spec(project)
    existing = list(spec.get('water_sources') or [])
    seen = {_water_source_key(source) for source in existing}
    added = []
    for entry in _kml_water_entries(project):
        key = _water_source_key(entry)
        if key in seen:
            continue
        existing.append(entry)
        seen.add(key)
        added.append(entry)
    if not added:
        return False

    spec['water_sources'] = existing
    update = {
        'spec': spec,
        'water': existing,
        'land': _land({**project, 'spec': spec}),
    }
    if not project.get('water_source'):
        first = added[0]
        update['water_source'] = {
            'type': 'Point',
            'coordinates': [first['lng'], first['lat']]
        }
    mongo.db.projects.update_one({'id': project_id}, {'$set': update})

    # Keep the document the page is rendered from in step with the write.
    project['spec'] = spec
    project['water'] = existing
    project.update({key: value for key, value in update.items()
                    if key not in ('spec', 'water')})
    return True


def _store_kml_features(project_id, project, filename, features):
    from shapely.geometry import shape as shp_shape

    polygon_features = [
        feature for feature in features
        if feature['geometry'].get('type') in ('Polygon', 'MultiPolygon')
    ]
    point_features = [
        feature for feature in features
        if feature['geometry'].get('type') in ('Point', 'MultiPoint')
    ]
    # A basin, reservoir or tank is often drawn as a polygon in the KML.  It is
    # still a water source, so it must not be mistaken for the land boundary and
    # it has to reach the project's water source list (not only the overlays).
    water_polygons = [
        feature for feature in polygon_features
        if _kml_feature_kind(feature)
    ]
    boundary_feature = max(
        [feature for feature in polygon_features if feature not in water_polygons],
        key=lambda feature: shp_shape(feature['geometry']).area,
        default=None
    )
    sector_features = [
        feature for feature in polygon_features
        if feature is not boundary_feature
        and feature not in water_polygons
        and re.match(r'^(?:s\s*\d+|sector\s*\d*)$', feature['name'].strip(), re.IGNORECASE)
    ]

    for feature in features:
        if feature is boundary_feature:
            feature['category'] = 'boundary'
        elif feature in sector_features:
            feature['category'] = 'sector'
        elif feature in point_features:
            feature['category'] = 'water_source'
        else:
            feature['category'] = 'overlay'

    mongo.db.sectors.delete_many({'project_id': project_id, 'source': 'kml'})
    for feature in sector_features:
        mongo.db.sectors.insert_one({
            'id': get_next_id('sectors'),
            'project_id': project_id,
            'name_en': feature['name'],
            'name_ar': '',
            'polygon': feature['geometry'],
            'validated': False,
            'source': 'kml'
        })

    # Every point, plus every named water polygon, becomes a water source in the
    # project spec (polygons are stored at their centroid).
    water_entries = []
    for feature in point_features + water_polygons:
        entry = _kml_water_entry(feature, filename)
        if entry:
            water_entries.append(entry)

    # Merge KML water sources into the spec, deduped by name + position.
    spec = _get_spec(project)
    existing = list(spec.get('water_sources') or [])

    by_key = {_water_source_key(w): w for w in existing}
    for entry in water_entries:
        key = _water_source_key(entry)
        stored = by_key.get(key)
        if stored is None:
            existing.append(entry)
            by_key[key] = entry
            continue
        # Re-importing the same point takes the type its description implies,
        # because older imports guessed from the name alone (the description
        # used to be dropped) and landed on "other".  A source somebody has
        # validated keeps whatever its reviewer chose; everything else that
        # was imported follows the file.
        if (entry.get('type') and not stored.get('validated')
                and 'imported from' in str(stored.get('notes') or '').lower()):
            stored['type'] = entry['type']
    spec['water_sources'] = existing

    update = {
        'kml_file': filename,
        'kml_features': features,
        'spec': spec,
        'water': spec.get('water_sources') or [],
    }
    if boundary_feature:
        update['boundary'] = boundary_feature['geometry']
    if water_entries:
        first = water_entries[0]
        update['water_source'] = {
            'type': 'Point',
            'coordinates': [first['lng'], first['lat']]
        }
    update['land'] = _land({**project, **update})
    mongo.db.projects.update_one(
        {'id': project_id, 'user_id': project['user_id']},
        {'$set': update}
    )
    return boundary_feature is not None


@project_bp.route('/<int:project_id>/upload_kml', methods=['POST'])
@login_required
@editor_required
def upload_kml(project_id):
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))

    if 'kml_file' not in request.files:
        flash('No file uploaded / لم يتم رفع ملف', 'danger')
        return redirect(url_for('project.detail', project_id=project_id))

    file = request.files['kml_file']
    if file.filename == '':
        flash('No file selected / لم يتم اختيار ملف', 'danger')
        return redirect(url_for('project.detail', project_id=project_id))

    filename = secure_filename(file.filename)
    upload_dir = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    os.makedirs(upload_dir, exist_ok=True)
    filepath = os.path.join(upload_dir, f'project_{project_id}_{filename}')
    file.save(filepath)

    # An export without altitudes (lon,lat or ,0) leaves the terrain-aware
    # calculations with nothing to work with, so fill them in before parsing.
    # The layout and the placemark names are preserved; only the third
    # coordinate value changes.  A failed lookup must never block the upload.
    elevation_filled = 0
    if filename.lower().endswith(KML_SUFFIXES):
        try:
            elevation_filled = KmlElevation().process_file(filepath)
        except Exception as exc:
            current_app.logger.warning('Could not add elevation to %s: %s', filename, exc)

    features = []
    if filename.lower().endswith('.kmz'):
        features = parse_kmz_file(filepath)
    elif filename.lower().endswith('.kml'):
        with open(filepath, 'r', encoding='utf-8') as f:
            features = parse_kml_content(f.read())

    if features:
        has_boundary = _store_kml_features(project_id, project, filename, features)
        if has_boundary:
            flash(f'Loaded {len(features)} features from KML / تم تحميل {len(features)} عنصر', 'success')
        else:
            flash(f'Loaded {len(features)} KML features; no polygon boundary was found / تم تحميل {len(features)} عنصر دون حدود مضلع', 'warning')
        if elevation_filled:
            flash(f'Added elevation to {elevation_filled} points / تمت إضافة الارتفاع لـ {elevation_filled} نقطة', 'info')
    else:
        flash('Could not parse KML file / تعذر تحليل ملف KML', 'danger')

    return redirect(url_for('project.detail', project_id=project_id))


@project_bp.route('/<int:project_id>/export_kml')
@login_required
def export_kml(project_id):
    project = require_project(project_id)
    if not project:
        return redirect(url_for('project.index'))

    kml_content = export_project_to_kml(project_id)
    if not kml_content:
        flash('No geometry to export / لا توجد هندسة للتصدير', 'warning')
        return redirect(url_for('project.detail', project_id=project_id))

    import io
    return send_file(
        io.BytesIO(kml_content.encode('utf-8')),
        as_attachment=True,
        download_name=f'project_{project_id}.kml',
        mimetype='application/vnd.google-earth.kml+xml'
    )


@project_bp.route('/<int:project_id>/boundary', methods=['POST'])
@login_required
@editor_required
def update_boundary(project_id):
    """Save an edited land boundary polygon and return recomputed metrics."""
    project = require_project(project_id)
    if not project:
        return jsonify({'ok': False, 'error': 'Project not found'}), 404

    data = request.get_json(silent=True) or {}
    geometry = data.get('geometry')
    if not isinstance(geometry, dict) or geometry.get('type') != 'Polygon':
        return jsonify({'ok': False, 'error': 'Invalid geometry / هندسة غير صالحة'}), 400

    coords = geometry.get('coordinates')
    if not isinstance(coords, list) or not coords or not isinstance(coords[0], list):
        return jsonify({'ok': False, 'error': 'Invalid coordinates / إحداثيات غير صالحة'}), 400

    ring = coords[0]
    if not isinstance(ring, list) or len(ring) < 4:
        return jsonify({'ok': False, 'error': 'Boundary ring too short / حلقة الحدود قصيرة'}), 400

    normalized = []
    for point in ring:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            return jsonify({'ok': False, 'error': 'Invalid point / نقطة غير صالحة'}), 400
        try:
            lng = float(point[0])
            lat = float(point[1])
        except (TypeError, ValueError):
            return jsonify({'ok': False, 'error': 'Invalid coordinate / إحداثي غير صالح'}), 400
        normalized.append([lng, lat])
    if normalized[0] != normalized[-1]:
        normalized.append([normalized[0][0], normalized[0][1]])

    new_rings = [normalized]
    for hole in coords[1:]:
        if not isinstance(hole, list):
            continue
        hnorm = []
        for point in hole:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            try:
                hnorm.append([float(point[0]), float(point[1])])
            except (TypeError, ValueError):
                continue
        if len(hnorm) >= 4:
            if hnorm[0] != hnorm[-1]:
                hnorm.append([hnorm[0][0], hnorm[0][1]])
            new_rings.append(hnorm)

    geometry = {'type': 'Polygon', 'coordinates': new_rings}
    metrics = _boundary_metrics(geometry)
    area_ha = (metrics['area_m2'] / 10000.0) if metrics.get('area_m2') is not None else None

    mongo.db.projects.update_one(
        {'id': project_id},
        {'$set': {'boundary': geometry, 'land.map': geometry}}
    )
    return jsonify({
        'ok': True,
        'area_m2': metrics.get('area_m2'),
        'perimeter_m': metrics.get('perimeter_m'),
        'area_ha': area_ha,
    })


@project_bp.route('/<int:project_id>/delete', methods=['POST'])
@login_required
@editor_required
def delete(project_id):
    project = find_project(project_id)
    if not project:
        flash('Project not found / المشروع غير موجود', 'danger')
        return redirect(url_for('project.index'))
    emit(catalog.PROJECT_DELETED, {
        'name': project.get('name'),
        'sector_count': len(project.get('sectors') or []),
    }, project_id=project_id)
    mongo.db.projects.delete_one({'id': project_id})
    try:
        mongo.db.discard(project_id)
    except AttributeError:
        pass
    flash('Project deleted / تم حذف المشروع', 'info')
    return redirect(url_for('project.index'))
