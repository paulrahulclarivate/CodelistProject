# Procedure Code Repository — Streamlit (Free) + SharePoint (storage) + Power Automate (optional)

This app lets analysts **review, search, download, and release** procedure code lists
using a **JSON + Excel** canonical model, with **versioned snapshots** and an optional
**Power Automate HTTP** flow to write back to SharePoint and send notifications.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app/app_streamlit.py
```

## Configure storage
- Sync your SharePoint library to a local path using **OneDrive**.
- Edit `app/config.yml` → set `DATA_ROOT` to that synced `Repository` folder.
- (Optional) Set `POST_RELEASE_FLOW_URL` to your **Power Automate** HTTP-triggered flow to handle write-back & notifications.

## Structure
- `app/app_streamlit.py` — the Streamlit UI
- `app/*.py` — helpers for validation, diffs, search index, etc.
- `schema/code_list.schema.json` — JSON Schema (Orthopedics template superset)
- `registry/devices.json` — Therapy Area → Device Series registry
- `scripts/bootstrap_from_workbooks.py` — optional seeding from your Excel

## Notes
- The app enforces:
  - **Single normalized Excel sheet** per Device Series with a **Country** column.
  - **Taxonomy** recomputed from T1–T10 if empty.
  - **Code** derived by removing "." from **Co.de** when needed.
- On **Release**, the app updates `manifest.json`, writes **snapshots**, builds a **search-index.json**, and (optionally) posts to a **Power Automate** flow.

# Procedure Code Repository — Streamlit + SharePoint (via Flow) + Regions

- Single normalized sheet with **Region** column auto-derived from **`registry/region_map.csv`**.
- On release, writes **cadence_by_country** and **cadence_by_region** to `manifest.json`, and stamps per-country cadence in each slice JSON.

See `app/config.yml` for configuration.
