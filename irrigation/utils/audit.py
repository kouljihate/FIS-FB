"""Audit trail for authentication and page access.

Each event is one JSON object on a single log line, prefixed with
``auth.event`` (sign-in, sign-out, password, refused request) or
``access.event`` (a signed-in user opening a page), so the trail can be read
with plain grep or shipped to a log collector:

    docker compose logs web | grep auth.event
    docker compose exec web grep auth.event /app/logs/irrigation.log

A line carries the time, the event and its outcome, the account the request
was aimed at (``username``) and the account that exists (``account``,
``user_id``, ``role`` when known), the client address (``ip``, plus the raw
``forwarded_for`` header), the user agent and the method and path.

Credentials are never written here: no password, temporary password, password
hash, session cookie or CSRF token reaches the log.
"""

import json
import logging
from datetime import datetime, timezone

from flask import current_app, request
from flask_login import current_user

#: Longest text kept for a free-form field (username typed by a bot, header...).
MAX_TEXT = 200
#: User agents are long; keep enough to recognise the browser.
MAX_AGENT = 300


def _text(value, limit=MAX_TEXT):
    """One-line, bounded copy of a value supplied by the client."""
    if value is None:
        return None
    text = ' '.join(str(value).split())
    return text[:limit]


def _account_fields(user):
    """Identify the account, from a user document or a ``User`` instance."""
    if not user:
        return {}
    if isinstance(user, dict):
        user_id = user.get('id')
        username = user.get('username')
        role = user.get('profile') or user.get('role')
    else:
        user_id = getattr(user, 'id', None)
        username = getattr(user, 'username', None)
        role = getattr(user, 'profile', None)
    fields = {}
    if user_id is not None:
        # The ``User`` model holds the id as a string, user documents as int:
        # write it the same way in both cases so the log can be filtered.
        try:
            user_id = int(user_id)
        except (TypeError, ValueError):
            pass
        fields['user_id'] = user_id
    if username:
        fields['account'] = _text(username)
    if role:
        fields['role'] = _text(role)
    return fields


def _request_fields():
    """Where the request came from, as the app sees it behind nginx."""
    agent = request.user_agent.string if request.user_agent else ''
    return {
        'ip': request.remote_addr,
        'forwarded_for': _text(request.headers.get('X-Forwarded-For')),
        'method': request.method,
        'path': _text(request.full_path if request.query_string else request.path,
                      limit=300),
        'ua': _text(agent, MAX_AGENT),
    }


def _emit(prefix, record, level):
    line = json.dumps(record, ensure_ascii=False, default=str)
    try:
        current_app.logger.log(level, '%s %s', prefix, line)
    except Exception:  # never break a request because the log failed
        pass


def log_auth(event, outcome='success', *, user=None, username=None, reason=None,
             **extra):
    """Write one authentication event.

    ``event`` is a short name (``login``, ``logout``, ``password_reset``...),
    ``outcome`` one of ``success``/``failure``/``blocked``, ``reason`` the
    machine-readable why, ``username`` what the client sent (it may not exist),
    ``user`` the account behind it when there is one.
    """
    record = {
        'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'event': event,
        'outcome': outcome,
    }
    if reason:
        record['reason'] = _text(reason, 80)
    record.update(_account_fields(user))
    if username is not None:
        record['username'] = _text(username)
    record.update(_request_fields())
    for key, value in extra.items():
        if value is None:
            continue
        # Never let an extra key overwrite the base fields (ip, method, path...).
        record.setdefault(key, value if isinstance(value, (int, float, bool, list, dict))
                          else _text(value))
    _emit('auth.event', record,
          logging.INFO if outcome == 'success' else logging.WARNING)


def log_access(endpoint=None, user=None, **extra):
    """Write one page-access event for a signed-in user."""
    if not current_app.config.get('AUDIT_REQUESTS', True):
        return
    record = {
        'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'event': 'page_access',
    }
    account = user
    if account is None:
        account = current_user if getattr(current_user, 'is_authenticated', False) \
            else None
    record.update(_account_fields(account))
    record.update(_request_fields())
    if endpoint:
        record['endpoint'] = _text(endpoint)
    for key, value in extra.items():
        if value is not None:
            record[key] = value if isinstance(value, (int, float, bool)) \
                else _text(value)
    _emit('access.event', record, logging.INFO)
