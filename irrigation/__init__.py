import os
import time
from flask import Flask, current_app, g, render_template, request
from flask_wtf.csrf import CSRFError
from pymongo import MongoClient
from irrigation.extensions import mongo, login_manager, csrf, limiter
from irrigation.utils.audit import log_access, log_auth
from irrigation.utils.logger import setup_logging

__version__ = '0.5.10'

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _repo_name_from_url(url):
    """``git@github.com:owner/repo.git`` / ``https://host/owner/repo`` -> ``repo``."""
    if not url:
        return None
    tail = url.strip().rstrip('/').replace('\\', '/').rsplit('/', 1)[-1]
    tail = tail.rsplit(':', 1)[-1]
    if tail.endswith('.git'):
        tail = tail[:-4]
    return tail or None


def _git_origin_url(root):
    """Read ``remote.origin.url`` from .git/config (no subprocess, no network)."""
    git_path = os.path.join(root, '.git')
    if os.path.isfile(git_path):
        # Worktrees and submodules keep a pointer file instead of a directory.
        try:
            with open(git_path, encoding='utf-8', errors='replace') as handle:
                pointer = handle.readline().strip()
        except OSError:
            return None
        if not pointer.startswith('gitdir:'):
            return None
        git_path = os.path.normpath(os.path.join(root, pointer.split(':', 1)[1].strip()))
    try:
        with open(os.path.join(git_path, 'config'), encoding='utf-8', errors='replace') as handle:
            section = ''
            for raw in handle:
                line = raw.strip()
                if not line or line.startswith(('#', ';')):
                    continue
                if line.startswith('[') and line.endswith(']'):
                    section = line[1:-1].strip()
                    continue
                if section == 'remote "origin"' and line.lower().startswith('url'):
                    return line.split('=', 1)[1].strip()
    except OSError:
        return None
    return None


def repo_name():
    """Repository name for the footer badge: never a path, never the URL."""
    override = os.environ.get('APP_REPO', '').strip()
    if override:
        return _repo_name_from_url(override) or override
    detected = _repo_name_from_url(_git_origin_url(PROJECT_ROOT))
    return detected or os.path.basename(PROJECT_ROOT) or 'FIS'


#: The footer polls the database on every page render, and the app's own client
#: waits 30 s for an unreachable server, which would stall the page.  The
#: indicator therefore probes through a dedicated client with a 1 s budget and
#: caches its verdict for a few seconds.
_DB_PROBE = {'client': None, 'uri': None}
_DB_STATUS = {'ready': True, 'checked_at': 0.0}
_DB_STATUS_TTL = 5.0


def database_ready():
    """True when MongoDB answers a ping; the answer is cached briefly."""
    now = time.monotonic()
    if now - _DB_STATUS['checked_at'] < _DB_STATUS_TTL:
        return _DB_STATUS['ready']

    ready = False
    try:
        uri = current_app.config.get('MONGO_URI')
        if _DB_PROBE['client'] is None or _DB_PROBE['uri'] != uri:
            if _DB_PROBE['client'] is not None:
                _DB_PROBE['client'].close()
            _DB_PROBE['client'] = MongoClient(uri, serverSelectionTimeoutMS=1000)
            _DB_PROBE['uri'] = uri
        _DB_PROBE['client'].admin.command('ping')
        ready = True
    except Exception:
        # Unreachable cluster, bad credentials or no app context: show "Not".
        pass

    _DB_STATUS.update(ready=ready, checked_at=now)
    return ready


def create_app():
    app = Flask(__name__, instance_relative_config=False)
    app.config.from_object('config.Config')

    # Behind nginx (TRUSTED_PROXY_HOPS=1): honour X-Forwarded-Proto/Host/For so
    # redirects, url_for() and request.remote_addr see the client's https URL
    # instead of the internal http one.
    proxy_hops = int(app.config.get('TRUSTED_PROXY_HOPS') or 0)
    if proxy_hops > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_hops, x_proto=proxy_hops,
                                x_host=proxy_hops, x_port=proxy_hops)

    os.makedirs(app.config.get('UPLOAD_FOLDER', 'uploads'), exist_ok=True)

    # Extensions: one pool per worker process, with a short selection timeout
    # so an unreachable database fails fast instead of hanging the request.
    mongo.init_app(app,
                   maxPoolSize=app.config.get('MONGO_MAX_POOL_SIZE', 50),
                   serverSelectionTimeoutMS=app.config.get('MONGO_TIMEOUT_MS', 5000))
    login_manager.init_app(app)

    # CSRF protection covers every POST/PUT/PATCH/DELETE route.  The token is
    # rendered into forms (and sent as X-CSRFToken for AJAX) by the templates.
    csrf.init_app(app)

    # Rate limiting is applied per-route on /login and /forgot-password (see
    # irrigation/auth/routes.py).  Shared MongoDB storage keeps the counters
    # consistent across gunicorn workers.
    storage_uri = app.config.get('MONGO_URI')
    try:
        if storage_uri:
            app.config['RATELIMIT_STORAGE_URI'] = storage_uri
        limiter.init_app(app)
    except Exception:
        app.logger.exception('Rate limiter storage init failed; falling back to memory')
        app.config.pop('RATELIMIT_STORAGE_URI', None)
        limiter.init_app(app)

    # Domain events are published *after* the request's write is committed:
    # this teardown handler is registered before install_storage() below,
    # and Flask unwinds teardown handlers in reverse registration order, so
    # the embedded-project flush runs first.
    from irrigation.events import flush as flush_domain_events
    from irrigation.events import shutdown as shutdown_domain_events

    @app.teardown_appcontext
    def _publish_domain_events(_exc):
        flush_domain_events()

    # A domain event for *every* state-changing request: the routes that do not
    # call emit() themselves are covered here, after their write is flushed.
    from irrigation.events.autowire import install_auto_events
    install_auto_events(app)

    # The new model stores everything in two collections (user / project).
    # Wrap mongo.db so existing collection-style queries keep working.
    from irrigation.storage import install_storage
    install_storage(mongo, app)

    from irrigation.schema import ensure_schema, real_database
    try:
        ensure_schema(real_database(mongo))
    except Exception:
        app.logger.exception("Database schema setup failed")

    # Logging
    setup_logging(app)
    app.logger.info("Irrigation Planner starting up...")

    # Event bus (RabbitMQ).  The publisher connects lazily from its own
    # thread, so an absent broker never delays startup.
    import atexit

    from irrigation.events import init_events
    init_events(app)
    atexit.register(shutdown_domain_events)

    # User loader for Flask-Login
    from irrigation.models import serialize_doc

    @login_manager.user_loader
    def load_user(user_id):
        from irrigation.auth.user import User
        user_doc = mongo.db.users.find_one({'id': int(user_id)})
        if user_doc:
            return User(user_doc)
        return None

    # Register blueprints
    from irrigation.auth.routes import auth_bp
    from irrigation.project.routes import project_bp
    from irrigation.geometry.routes import geometry_bp
    from irrigation.hydrology.routes import hydrology_bp
    from irrigation.components.routes import components_bp
    from irrigation.overview.routes import overview_bp
    from irrigation.trees.routes import trees_bp
    from irrigation.api.routes import api_bp
    from irrigation.engineering.routes import engineering_bp
    from irrigation.estimation.routes import estimation_bp
    from irrigation.water.routes import water_bp
    from irrigation.report.routes import report_bp
    from irrigation.followup.routes import followup_bp
    from irrigation.analyses.routes import analyses_bp
    from irrigation.actuality.routes import actuality_bp
    from irrigation.ops.routes import ops_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(project_bp)
    app.register_blueprint(geometry_bp)
    app.register_blueprint(hydrology_bp)
    app.register_blueprint(components_bp)
    app.register_blueprint(overview_bp)
    app.register_blueprint(trees_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(engineering_bp, url_prefix='/engineering')
    app.register_blueprint(estimation_bp, url_prefix='/estimation')
    app.register_blueprint(water_bp, url_prefix='/water')
    app.register_blueprint(report_bp, url_prefix='/report')
    app.register_blueprint(followup_bp, url_prefix='/followup')
    app.register_blueprint(followup_bp, url_prefix='/follow-up', name='followup_dash')
    app.register_blueprint(followup_bp, url_prefix='/follow_up', name='followup_underscore')
    app.register_blueprint(followup_bp, url_prefix='/followUp', name='followup_camel')
    app.register_blueprint(analyses_bp, url_prefix='/analyses')
    app.register_blueprint(actuality_bp, url_prefix='/actuality')
    # /healthz, /readyz and /ops/events: no prefix, no login, no project data.
    app.register_blueprint(ops_bp)

    @app.after_request
    def _cache_static_assets(response):
        # Static files are versioned by the URL the templates build, so a
        # container deployment can cache them aggressively instead of
        # revalidating every CSS/JS/image on each page.
        if response.status_code == 200 and request.path.startswith('/static/'):
            response.headers.setdefault(
                'Cache-Control', 'public, max-age=%d' %
                int(app.config.get('STATIC_CACHE_SECONDS') or 3600))
        return response

    # A Project Owner reads their project through Map Overview, Estimation,
    # Report, Follow Up and Analyses only: the tabs that build it refuse a
    # typed URL too.  Registered after the blueprints so the
    # temporary-password redirect runs first.
    from irrigation.access import enforce_owner_scope
    app.before_request(enforce_owner_scope)

    # Audit trail: sign-in attempts, sign-outs, password changes and refused
    # requests write one JSON line each (see irrigation/utils/audit.py), and a
    # signed-in page view is recorded too, so a published install can tell who
    # opened which page and from where.
    @app.before_request
    def audit_page_access():
        from flask_login import current_user

        if request.endpoint in (None, 'static'):
            return None
        if not current_user.is_authenticated:
            return None
        log_access(request.endpoint)
        return None

    # Error handlers
    repo = repo_name()

    @app.context_processor
    def inject_version():
        # The Pipes sub-nav needs to know whether the drip line stage is open:
        # it is built row by row, so it waits for validated tree rows.
        from irrigation.access import rows_validated
        view_args = request.view_args or {}
        return {
            'app_version': __version__,
            'app_repo': repo,
            'db_ready': database_ready(),
            'workflow_rows_validated': rows_validated(view_args.get('project_id')),
            'ui_page': _current_page(),
        }

    def _current_page():
        """ui_registry entry of the page being rendered (footer badge)."""
        # The error handlers stamp the key they render; an URL that matched no
        # route has no endpoint and falls back to the 404 page.
        key = getattr(g, 'ui_registry_key', None) or request.endpoint or 'error:404'
        try:
            return page_document(real_database(mongo), key)
        except Exception:
            return None

    @app.errorhandler(404)
    def not_found(e):
        g.ui_registry_key = 'error:404'
        return render_template('errors/404.html'), 404

    @app.errorhandler(500)
    def server_error(e):
        g.ui_registry_key = 'error:500'
        return render_template('errors/500.html'), 500

    @app.errorhandler(CSRFError)
    def csrf_rejected(error):
        # A POST arrived without a token (or with a stale one): either a form
        # from another site or a tab left open too long.  Both are worth a log
        # line, including the address it came from.
        log_auth('csrf_rejected', 'blocked', reason=getattr(error, 'description', ''))
        g.ui_registry_key = 'error:400'
        return render_template('errors/400.html'), 400

    @app.errorhandler(429)
    def too_many_requests(e):
        # Rate limit hit on /login or /forgot-password: send the user back to
        # the login page with a flash instead of a bare 429 page.
        from flask import flash, redirect, url_for
        log_auth('rate_limited', 'blocked', reason=getattr(e, 'description', ''),
                 endpoint=request.endpoint)
        flash('Too many attempts, please try again later / '
              'محاولات كثيرة، يرجى المحاولة لاحقاً', 'danger')
        try:
            return redirect(url_for('auth.login'))
        except Exception:
            return 'Too Many Requests', 429

    # The UI registry mirrors the code: every page (a GET view that renders a
    # template) and every modal form found in the templates it renders is
    # reconciled into the ui_registry collection here, so a page or modal added
    # or removed shows up on the next start without a manual step.
    from irrigation.ui_registry import page_document, sync_ui_registry
    try:
        registry_summary = sync_ui_registry(app, real_database(mongo))
        app.logger.info(
            "UI registry: %d pages, %d modal forms (%d added, %d removed)",
            registry_summary['pages'], registry_summary['modals'],
            len(registry_summary['added']), len(registry_summary['removed']))
    except Exception:
        app.logger.exception("UI registry sync failed")

    return app
