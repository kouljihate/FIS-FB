"""Automatic domain events for every state-changing request.

Only a few routes call :func:`irrigation.events.emit` themselves.  The rest of
the app writes data with no event, so a consumer would see a partial history.
This module closes that gap the microservice way: **every** successful
``POST`` / ``PUT`` / ``PATCH`` / ``DELETE`` request that commits a write
publishes one event, with no change to the route.

How it works:

* ``after_request`` remembers the request's endpoint (the request context is
  gone by teardown time).
* The storage layer marks the request when it commits a write
  (``irrigation.storage``), so a form that only re-renders an error page
  publishes nothing.
* A teardown handler registered *before* ``install_storage`` runs *after* the
  embedded-project flush, so the event describes data that is really stored.

The event type is derived from the Flask endpoint: ``<family>.<past tense>``.
``trees.trees_generate`` becomes ``trees.generated``; ``water.valves_remove``
becomes ``valves.removed``.  Routes that publish a richer, hand-written event
(see :data:`EXPLICIT_ENDPOINTS`) are skipped, so no change is published twice.
"""

from __future__ import annotations

import logging

from flask import g, has_app_context, request

log = logging.getLogger(__name__)

#: ``g`` keys this module shares with the storage layer and the publisher.
SUMMARY_ATTR = "_fis_auto_event"
WRITTEN_ATTR = "_fis_data_written"
PENDING_ATTR = "_fis_pending_events"

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Session and probe traffic is security-audited, not a domain change.
SKIP_BLUEPRINTS = frozenset({"auth", "ops", "static"})

#: Routes that already emit a richer event of their own.
EXPLICIT_ENDPOINTS = frozenset({
    "project.create",
    "project.settings",
    "project.delete",
    "geometry.sector_add",
    "geometry.sector_remove",
    "geometry.zone_add",
    "hydrology.piping_generate",
    "engineering.run_validation",
})

#: Route action -> past-tense verb.  An event says what already happened.
PAST_TENSE = {
    "add": "created",
    "create": "created",
    "insert": "created",
    "register": "created",
    "edit": "updated",
    "rename": "updated",
    "save": "updated",
    "settings": "updated",
    "update": "updated",
    "orientation": "updated",
    "change_orientation": "updated",
    "adjust_boundaries": "updated",
    "arrange": "updated",
    "apply_diameters": "updated",
    "boundary": "updated",
    "role": "updated",
    "active": "updated",
    "set_password": "updated",
    "fix": "fixed",
    "swap": "swapped",
    "merge": "merged",
    "split": "split",
    "split_selected": "split",
    "generate": "generated",
    "ai_regenerate": "generated",
    "regenerate_sectors": "generated",
    "regenerate_zones": "generated",
    "validate": "validated",
    "remove": "removed",
    "delete": "removed",
    "fetch": "fetched",
    "clear": "cleared",
    "upload_kml": "imported",
    "whatsapp": "sent",
}


def past_tense(action: str) -> str:
    """``trees_generate`` -> ``generated``; the longest matching verb wins."""
    if action in PAST_TENSE:
        return PAST_TENSE[action]
    for verb in sorted(PAST_TENSE, key=len, reverse=True):
        if action.endswith("_" + verb):
            return PAST_TENSE[verb]
    return "updated"


def derive_event_type(endpoint: str | None) -> str | None:
    """``trees.trees_generate`` -> ``trees.generated`` (``None`` when unusable)."""
    family, _, action = (endpoint or "").partition(".")
    if not family or not action:
        return None
    return "%s.%s" % (family, past_tense(action.rsplit(".", 1)[-1]))


def _project_id():
    args = request.view_args or {}
    value = args.get("project_id")
    if value is None:
        try:
            value = request.form.get("project_id")
        except Exception:  # malformed body: the write gate decides later
            value = None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def install_auto_events(app):
    """Register the write guard and the teardown publisher on ``app``."""

    @app.after_request
    def _remember_write(response):
        if request.method not in WRITE_METHODS:
            return response
        endpoint = request.endpoint or ""
        family = endpoint.partition(".")[0]
        if (not family or family in SKIP_BLUEPRINTS
                or endpoint in EXPLICIT_ENDPOINTS
                or response.status_code >= 400):
            return response
        event_type = derive_event_type(endpoint)
        if event_type is None:
            return response
        setattr(g, SUMMARY_ATTR, {
            "type": event_type,
            "endpoint": endpoint,
            "action": endpoint.partition(".")[2],
            "method": request.method,
            "status": response.status_code,
            "project_id": _project_id(),
        })
        return response

    @app.teardown_appcontext
    def _emit_write_event(_exc):
        # Runs after the embedded-project flush: the data is committed here.
        if not has_app_context():
            return
        summary = getattr(g, SUMMARY_ATTR, None)
        if not summary:
            return
        setattr(g, SUMMARY_ATTR, None)
        if not getattr(g, WRITTEN_ATTR, 0):
            return
        if getattr(g, PENDING_ATTR, None):
            return  # the route published its own, richer event
        from irrigation.events import emit

        try:
            emit(summary["type"], {
                "endpoint": summary["endpoint"],
                "action": summary["action"],
                "method": summary["method"],
            }, project_id=summary["project_id"])
        except Exception:  # an event must never break a finished request
            log.exception("Could not publish %s event", summary["type"])

    return app
