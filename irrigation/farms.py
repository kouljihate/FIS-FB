"""Farms layer of the FIS project document.

The stored project document keeps its working data inside a ``farms`` array::

    project
    ├── id, user_id, admin_user_id, owner_user_id, name, location
    └── farms[]
        ├── map, kml_file, kml_features, documents
        ├── waters[]
        ├── sectors[].zones[].rows[].trees[].visits[]
        ├── network.pipes[] / network.components.*[]
        ├── report.piping / report.validations[]
        ├── elevation_models[]
        └── spec

One farm exists per project today; its id is 1.  The rest of the application
still speaks the older flat names (``project['land']``, ``project['water']``,
``project['sectors']`` ...), so this module maps between the two shapes:
``flatten`` copies the first farm onto the project before the app reads it and
``rebuild`` puts the flat fields back into the farm before the document is
stored.  A document that still keeps its data at the top level is wrapped into
one farm by ``migrate``.
"""

DEFAULT_FARM_ID = 1

#: Legacy project key -> key inside the first farm.
FARM_FIELDS = {
    "water": "waters",
    "sectors": "sectors",
    "network": "network",
    "reports": "report",
    "elevation_models": "elevation_models",
    "spec": "spec",
    "kml_file": "kml_file",
    "kml_features": "kml_features",
}

#: Keys the ``land`` block carried before the farm layer.
LAND_FIELDS = ("map", "kml_file", "kml_features", "documents")

#: Every top-level key that belongs to the first farm now.
LEGACY_KEYS = (
    "land",
    "water",
    "sectors",
    "network",
    "reports",
    "elevation_models",
    "spec",
    "kml_file",
    "kml_features",
)

COMPONENT_SLOTS = (
    "valves",
    "connectors",
    "reductions",
    "air_removal",
    "pressure_reduction",
    "terminators",
)


def empty_network():
    return {"pipes": [], "components": {slot: [] for slot in COMPONENT_SLOTS}}


def new_farm(farm_id=DEFAULT_FARM_ID, name="Farm 1"):
    """A farm with every field the model defines, ready to fill in."""
    return {
        "id": farm_id,
        "name": name,
        "map": None,
        "kml_file": None,
        "kml_features": [],
        "documents": [],
        "waters": [],
        "sectors": [],
        "network": empty_network(),
        "report": {},
        "elevation_models": [],
        "spec": {},
    }


def is_legacy(doc):
    """True when the document keeps its data at the top level, not in a farm."""
    if not isinstance(doc, dict) or doc.get("farms"):
        return False
    return any(key in doc for key in LEGACY_KEYS)


def farm_from_document(doc):
    """A farm built from the flat top-level fields of ``doc``."""
    land = doc.get("land") if isinstance(doc.get("land"), dict) else {}
    farm = new_farm()

    farm["map"] = land.get("map", doc.get("boundary"))
    farm["kml_file"] = land.get("kml_file") or doc.get("kml_file")
    features = land.get("kml_features")
    if features is None:
        features = doc.get("kml_features")
    farm["kml_features"] = list(features or [])
    farm["documents"] = list(land.get("documents") or [])

    farm["waters"] = list(doc.get("water") or [])
    farm["sectors"] = list(doc.get("sectors") or [])

    network = doc.get("network")
    farm["network"] = dict(network) if isinstance(network, dict) else empty_network()
    farm["network"].setdefault("pipes", [])
    components = farm["network"].get("components")
    farm["network"]["components"] = dict(components) if isinstance(components, dict) else {}
    for slot in COMPONENT_SLOTS:
        farm["network"]["components"].setdefault(slot, [])

    farm["report"] = dict(doc.get("reports") or {})
    farm["elevation_models"] = list(doc.get("elevation_models") or [])
    farm["spec"] = dict(doc.get("spec") or {})
    return farm


def migrate(doc):
    """Wrap a legacy flat document into its first farm; True when it changed."""
    if not is_legacy(doc):
        return False
    doc["farms"] = [farm_from_document(doc)]
    return True


def first_farm(doc):
    """The project's first farm, created when the document has none."""
    farms = doc.get("farms")
    if not isinstance(farms, list) or not farms:
        doc["farms"] = [farm_from_document(doc)]
        farms = doc["farms"]
    return farms[0]


def flatten(doc):
    """Copy the first farm's fields onto the document for the application."""
    farm = first_farm(doc)
    doc["land"] = {
        "map": farm.get("map"),
        "kml_file": farm.get("kml_file"),
        "kml_features": farm.get("kml_features") or [],
        "documents": farm.get("documents") or [],
    }
    doc["water"] = farm.get("waters") or []
    doc["sectors"] = farm.get("sectors") or []
    doc["network"] = farm.get("network") or empty_network()
    doc["reports"] = farm.get("report") or {}
    doc["elevation_models"] = farm.get("elevation_models") or []
    doc["spec"] = farm.get("spec") or {}
    doc["kml_file"] = farm.get("kml_file")
    doc["kml_features"] = farm.get("kml_features") or []
    return doc


def rebuild(doc):
    """The first farm rebuilt from the flat fields the application wrote."""
    farm = first_farm(doc)
    land = doc.get("land") if isinstance(doc.get("land"), dict) else {}

    farm["map"] = land.get("map", doc.get("boundary"))
    farm["kml_file"] = land.get("kml_file") or doc.get("kml_file")
    features = land.get("kml_features")
    if features is None:
        features = doc.get("kml_features")
    farm["kml_features"] = list(features or [])
    farm["documents"] = list(land.get("documents") or [])

    farm["waters"] = list(doc.get("water") or [])
    farm["sectors"] = list(doc.get("sectors") or [])
    network = doc.get("network")
    farm["network"] = network if isinstance(network, dict) else empty_network()
    farm["report"] = doc.get("reports") if isinstance(doc.get("reports"), dict) else {}
    farm["elevation_models"] = list(doc.get("elevation_models") or [])
    farm["spec"] = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}

    farm.setdefault("id", DEFAULT_FARM_ID)
    farm.setdefault("name", "Farm 1")
    return farm


def stored_path(path):
    """Dotted path as it is stored: ``spec.owner`` -> ``farms.0.spec.owner``.

    Returns ``None`` when the path cannot be mapped (``land`` as a whole block
    is expanded by the caller); other paths (``status``, ``followup`` ...) stay
    on the project document and are returned unchanged.
    """
    head, _, rest = path.partition(".")
    if head == "land":
        return "farms.0." + rest if rest in LAND_FIELDS else None
    key = FARM_FIELDS.get(head)
    if key:
        return "farms.0." + key + ("." + rest if rest else "")
    return path
