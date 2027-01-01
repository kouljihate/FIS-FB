# OPENCODE.md - Web App Rebuild Prompt

## Project Overview
Irrigation Planning System - A Flask-based web application for irrigation planning and management.

## Current Version
- **Version**: 0.5.24
- **Last Updated**: 2027-01-01

## Architecture Overview

### Main Tab Navigation Structure
The main navigation tabs follow this order (an Admin gets Users first; a Project
Owner sees only Map Overview, Estimation, Report, Follow Up and Analyses):
```
Users - Project - Water Resource - Geometry - Pipes - Trees - Components - Map Overview - Validation - Estimation - Report - Follow Up - Analyses
```
Every tab and sub-tab is implemented: a tab without a project selected is drawn
disabled ("Open a project first") rather than pointing at a missing page.

### Sub-Tab Structure

#### 1. Project
- **New**: Create a new project
- **Load**: Load an existing project
- **Link**: Open the project workspace (land documents, water sources, KML link/upload) and its map: sector outlines, water sources and the elevation heatmap only

#### 2. Water Resource
Built with the Sectors layout (header, table card with a circle-button toolbar, per-row modals, map editor); `irrigation/templates/water/sources.html` serves all three tabs and `irrigation/water/routes.py` filters the project's water sources by kind.
- **Well**: Wells (add, edit, rename, remove, validate)
- **Basin**: Basins and reservoirs (add, edit, rename, remove, validate)
- **Other**: Pumps, canals and other sources (add, edit, rename, remove, validate)
- Water sources live in `project.spec.water_sources` (mirrored in `project.water`) with a stable `id`, `name_ar` and `validated`; the legacy `water_source` Point follows the first positioned source

#### 3. Geometry
- **Sectors**: Sector management (add, edit, rename, remove, split, merge, swap)
- **Zones**: Zone management (add, edit, rename, remove, split, merge, swap)

#### 4. Pipes
- **Main Pipe (MP)**: Main pipe management (add, edit, rename, remove, Auto generation); ONE main pipe per land (MP-5) — the generator stores the whole trunk, covering every sector, as a single element — and the pipe never leaves the land (MP-6): any stretch that would cross outside is routed along the land border, both for AI generation and for a hand-drawn pipe
- **Second Pipe (SP)**: Secondary pipe management
- **Zone Pipe (ZP)**: Zone pipe management

#### 5. Trees
- **Rows**: Row management (add, edit, rename, remove, generate)
- **Trees**: Tree management (add, edit, rename, remove, generate)

#### 6. Components
- **Valves**: Master, sector and zone valves
- **Connectors**: Connectors to dripline (add, edit, rename, validate, remove)
- **Reductors**: Diameter reductions (add, edit, rename, validate, remove)
- **Air Removal**: Air release points (add, edit, rename, validate, remove)
- **Reduce Pressure**: Pressure reducers (add, edit, rename, validate, remove)
- **Terminators**: Line terminators (add, edit, rename, validate, remove)
- All six tabs share `irrigation/components/routes.py` (`COMPONENT_TABS`) and
  `templates/components/component_tab.html`; everything lands in
  `network_elements` and feeds the piping report and the quote.

#### 7. Estimation
- **Pricing**: Estimation pricing configuration (prices, items, notes, discount, tax)
- **ROI**: Return on investment after 5 years of exploitation (investment from the priced quote, yearly revenue and costs, yearly cash flow, ROI %, payback; assumptions saved per project)
- **Result**: The estimation result on one page (`/estimation/<id>/result`):
  the priced quote line by line (with the quantities still unpriced), subtotal,
  discount, tax and total investment, then the 5-year return (revenue, cost, net,
  cumulative, net profit, ROI %, payback) and the project figures.

#### 8. Report
- **DPA** sub-tab (`/report/<id>/dpa`): lists the 22 printed chapters with the entry
  that feeds each one and its state (Prêt / À compléter), and holds the circle
  **Générer le rapport** button that opens the printable report in a new tab.
- The printable **DPA technical report** (`irrigation/report/`,
  `templates/report/dpa.html`, `/report/<id>/dpa/print`): company header and legal
  footer on every sheet, cover, client documents, exploitation, water needs,
  irrigation posts, drippers, pipes, pressures, pumps, basin, monthly water
  balance, quote, plans, test bulletin and catalogue.
- Every incomplete entry on the sub-tab links to the section that fills it.
- **En-tête & documents** (Report → DPA, Project Admin/Admin only) stores the header,
  footer, cover, climate and document scans in `project.spec.dpa`.
- Every figure is read from the project entries (water sources, sectors/zones/
  rows/trees, pipes, components, estimation); missing entries print a labelled
  placeholder instead of a blank page.

#### 9. Validation
- **Charts** (`/engineering/<id>/charts`): the last validation read graphically —
  status and pass/warning/fail counts, a bar per area of the project (project,
  network, pipes & fittings, sectors, zones, trees), a stacked bar per run over
  the last ten runs, and the run history table. Empty until the Standard tab has
  run at least once.
- **Standard** (`/engineering/<id>`): runs the engineering validation
  (geometry, hydraulics, connectivity, valves, dripline, water source, trees),
  lists every check with its recommendation and the automatic fix button, and
  keeps the regeneration report.

#### 10. Follow Up
- **History of Visit**: every recorded reading, newest first
- **Visit**: field visit with photos/videos and observations (reachable by URL;
  the Visit sub-tab is no longer shown in the Follow Up sub-nav)
- **Suggest**: suggestions derived from the readings
- **Yearly Planning**: the activities planned for the year (date, tree/crop,
  sector/zone, activity, notes) with add and remove; one 12-month yearly
  calendar per tree type and, at the end, a global calendar that mixes every
  crop; the AI Calendar suggestion adds the monthly work for each tree type
- **Lab Analyses**: the saved soil laboratory reports (one row per sampling
  depth) and the water analyses, each in its own table
- **Lab Result Trend**: two line graphs (Chart.js) of the recorded analyses over
  time, one for soil and one for water; a select picks the reading to plot
- Records live in `project.followup` (`soil[]`, `water[]`, `visits[]`,
  `yearly[]`).

#### 11. Analyses
- **Water**: every water analysis of the project and the verdict of the latest
  reading per water point
- **Soil**: the analysis log scored with the Soil Quality Index — land, sector
  and zone score (0–100 with class), trend against the previous analysis, the
  limiting indicator, the score breakdown of the weakest zone and the constants
- **Synthes**: soil score and water verdict side by side per zone with the
  actions to take
- **Lab Reports**: the laboratory reports as delivered, one card per report with
  the client/parcel header, the values of every sampling depth (acido-basic
  status, major elements, salinity, humus, texture, dissolved salts, trace
  elements), the laboratory interpretation and the fertilisation plan. They live
  in `project.analyses[]` (shape and parameter groups in
  `irrigation/analyses/lab.py`) and are served at `/analyses/<id>/lab`.
- SQI constants live in `irrigation/analyses/scoring.py`; the tab reads the same
  records as Follow Up, and its forms post to the Follow Up endpoints with
  `next=analyses` so a save returns here.

## Technical Details

### Framework
- **Flask**: Python web framework
- **Flask-Login**: Authentication management
- **Flask-WTF**: CSRF protection on every POST/PUT/PATCH/DELETE route (token in
  the page `<meta name="csrf-token">`, copied into forms and AJAX by `base.html`)
- **Flask-Limiter**: rate limiting on `/login` (30/min) and `/forgot-password`
  (10/min) per client IP; counters stored in MongoDB
- **Audit trail** (`irrigation/utils/audit.py`): sign-in attempts, sign-outs,
  password changes, refused requests and page views of signed-in users are one
  JSON line each (`auth.event` / `access.event`) with the client IP, the user
  agent and the account; secrets are never logged

### Key Components
- **irrigation/**: Main Python package
- **irrigation/templates/**: HTML templates
- **irrigation/static/**: Static files (CSS, JS, images)
- **irrigation/api/**: API routes
- **irrigation/engineering/**: Engineering calculations
- **irrigation/hydrology**: Hydrology functions
- **irrigation/geometry**: Geometry operations
- **irrigation/trees**: Tree management
- **irrigation/estimation**: Estimation calculations
- **irrigation/report**: DPA report context (`dpa.py`), its sub-tab, printable report and settings routes

### Database
- **MongoDB**: Document database `FIS`
- **Collections**: `user` and `project` only
- **Model**: land/water/sector/zone/row/tree/pipes/components/reports are embedded in each project document; see `DATABASE.md`
- **Roles**: Admin, Project Admin, Project Owner (enforced in `irrigation/access.py`)
  - Project Owner is read-only for their own project: they cannot create, edit or remove it, and only Map Overview, Estimation, Report, Follow Up and Analyses are available (the other tabs redirect to Map Overview)
  - Admin and Project Admin see every main tab and every sub-tab

### Key Features
- Bilingual interface (English/Arabic)
- KML/KMZ import/export
- AI-powered sector/zones generation
- Hydraulic calculations and validation
- Estimation, cost calculation and 5-year ROI
- Printable DPA technical report built from the project entries (Report → DPA → circle button; header and legal footer on every sheet)

## Rebuild Instructions

### Prerequisites
1. Python 3.9+
2. MongoDB running
3. pip install -r requirements.txt

### Setup
```bash
cd irrigation
pip install -e .
```

### Running the App
```bash
python -c "from irrigation import create_app; app = create_app(); app.run(host='0.0.0.0', port=5000, debug=True)"
```

### Template Structure
- **base.html**: Main layout with navigation
- **auth/**: Authentication templates
- **project/**: Project management templates
- **geometry/**: Geometry management templates
- **hydrology/**: Hydrology management templates
- **trees/**: Tree management templates
- **estimation/**: Estimation templates
- **engineering/**: Engineering templates

### Key Files to Modify
1. **irrigation/templates/base.html**: Main navigation structure
2. **irrigation/auth/routes.py**: Authentication routes
3. **irrigation/project/routes.py**: Project management routes
4. **irrigation/geometry/routes.py**: Geometry management routes
5. **irrigation/hydrology/routes.py**: Hydrology management routes
6. **irrigation/trees/routes.py**: Tree management routes
7. **irrigation/estimation/routes.py**: Estimation routes

### Navigation Structure
The main navigation should follow this order:
```
Project - Water Resource - Geometry - Pipes - Trees - Components - Estimation - Report
```

With sub-tabs:
- **Project**: New - Load - Link
- **Water Resource**: Well - Basin - Other
- **Geometry**: Sectors - Zones
- **Pipes**: Main Pipe (MP) - Second Pipe (SP) - Zone Pipe (ZP)
- **Trees**: Rows - Trees
- **Components**: Valves - Connectors - Reductors - Air Removal - Reduce Pressure - Terminators
- **Map Overview**: the project map (layers, edit, elevation heatmap)
- **Validation**: Charts - Standard
- **Estimation**: Pricing - ROI - Result
- **Report**: DPA (list of the printed chapters, entry states and the circle button that generates the report). The printable report keeps "En-tête & documents" (report settings) and "Imprimer / PDF" in its toolbar.
- **Follow Up**: History of Visit - Suggest - Yearly Planning - Lab Analyses - Lab Result Trend
- **Analyses**: Water - Soil - Synthes - Lab Reports

### API Endpoints
Key API endpoints for rebuild:
- `/api/project/<id>/geometry`: Get geometry data
- `/water_resource/...`: Water resource routes
- `/hydrology/...`: Hydrology routes
- `/trees/...`: Tree routes
- `/estimation/...`: Estimation routes

### Testing
- Run existing tests: `pytest`
- Check all routes are functional
- Verify navigation works correctly

### Deployment
- Set up MongoDB connection
- Configure environment variables
- Run: `python app.py`
- Access at: `http://localhost:5000`

### Version Control
- Git branches: `project-settings-v1`
- Version: 0.5.24
- Changelog: CHANGELOG.md
- **ALWAYS bump the version on every change (never forget).** Increment `__version__` in
  `irrigation/__init__.py` (patch `+1`, e.g. `0.3.44` -> `0.3.45`), add a dated `## <version> - YYYY-MM-DD`
  entry at the top of `CHANGELOG.md`, and sync the version in this file (Current Version + Version Control)
  and `README.md`.

### Release
- Run `python release.py --summary "..." --note "Added: ..." --yes` after **every** change prompt:
  it bumps the version, writes the dated `CHANGELOG.md` entry, syncs the version in this file and
  `README.md`, commits as `vX.Y.Z: <summary>`, and pushes the branch to the `fb` remote
  (`git@github.com:kouljihate/FIS-FB.git`), branch `main`.
- `python release.py --push-only` retries just the push (after fixing credentials); the script falls
  back to HTTPS when the SSH key is denied.
- `python release.py --list` prints every recorded version and the pending changes without touching
  anything; `--dry-run` prints the plan only; `--no-push` commits locally without pushing.
- Note format: `--note "Added|Changed|Fixed: text"`; notes without a section land under `Changed`.
### Contributing
- Follow existing code patterns
- Maintain bilingual (English/Arabic) support
- Ensure responsive design
- Maintain API consistency

---
*Generated for Irrigation Planning System rebuild*