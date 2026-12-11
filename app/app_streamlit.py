import os, json, io, base64, pathlib
import pandas as pd
import streamlit as st
import yaml
import requests
from datetime import datetime, timedelta

from validator import validate_json
from converter import (ORTHO_TEMPLATE_COLS,
                       normalize_excel_to_df,
                       df_to_canonical_json,
                       COUNTRY_TO_REGION,
                       to_iso3,
                       get_region_by_country)

from repo_manager import new_release, read_json, write_json, ensure_dirs, diff_entries
from search_index import build_index
from analytics import not_refreshed_over_2y, counts_by_country, counts_by_codetype


# ---------- Global index utilities ----------
from typing import List, Dict
from rapidfuzz import process, fuzz

@st.cache_data(show_spinner=False)
def discover_series_search_indexes(data_root: str) -> List[Dict]:
    """
    Find every per-series `search-index.json` under DATA_ROOT.
    """
    rows = []
    try:
        for ta in sorted(os.listdir(data_root)):
            ta_dir = os.path.join(data_root, ta)
            if not os.path.isdir(ta_dir):
                continue
            for ds in sorted(os.listdir(ta_dir)):
                ds_dir = os.path.join(ta_dir, ds)
                if not os.path.isdir(ds_dir):
                    continue
                si = os.path.join(ds_dir, "search-index.json")
                if os.path.exists(si):
                    rows.append({
                        "therapy_area": ta,
                        "device_series": ds,
                        "repo_path": ds_dir,
                        "search_index_path": si
                    })
    except Exception:
        pass
    return rows

@st.cache_data(show_spinner=False)
def load_global_index(data_root: str) -> pd.DataFrame:
    """
    Concatenate all per-series search indexes into one DF with series context.
    """
    records = []
    catalog = discover_series_search_indexes(data_root)
    for entry in catalog:
        try:
            si = read_json(entry["search_index_path"])
            recs = si.get("records", [])
            for r in recs:
                records.append({
                    "Therapy Area": entry["therapy_area"],
                    "Device Series": entry["device_series"],
                    "Region": r.get("Region", ""),
                    "Country": r.get("Country", ""),
                    "CodeType": r.get("CodeType", ""),
                    "Code": r.get("Code", ""),
                    "Co.de": r.get("Co.de", ""),
                    "Description": r.get("Description", ""),
                    "Taxonomy": r.get("Taxonomy", "")
                })
        except Exception:
            continue
    if not records:
        return pd.DataFrame(columns=["Therapy Area","Device Series","Region","Country","CodeType","Code","Co.de","Description","Taxonomy"])
    return pd.DataFrame.from_records(records)

def global_search_df(df: pd.DataFrame, query: str,
                     ta_filter: List[str]=None, ds_filter: List[str]=None,
                     region_filter: List[str]=None, country_filter: List[str]=None,
                     codetype_filter: List[str]=None, top_n: int=500) -> pd.DataFrame:
    """
    Global search via 'contains' across key text fields with optional filters.
    """
    if df.empty:
        return df
    m = pd.Series([True]*len(df))
    if ta_filter:
        m &= df["Therapy Area"].isin(ta_filter)
    if ds_filter:
        m &= df["Device Series"].isin(ds_filter)
    if region_filter:
        m &= df["Region"].isin(region_filter)
    if country_filter:
        m &= df["Country"].isin(country_filter)
    if codetype_filter:
        m &= df["CodeType"].isin(codetype_filter)
    sub = df[m].copy()

    if query and query.strip():
        q = query.strip().lower()
        hay = (sub["Code"].astype(str).str.lower().fillna("") + " " +
               sub["Co.de"].astype(str).str.lower().fillna("") + " " +
               sub["Description"].astype(str).str.lower().fillna("") + " " +
               sub["Taxonomy"].astype(str).str.lower().fillna("") + " " +
               sub["Country"].astype(str).str.lower().fillna("") + " " +
               sub["Region"].astype(str).str.lower().fillna("") + " " +
               sub["CodeType"].astype(str).str.lower().fillna(""))
        sub = sub.loc[hay.str.contains(q, na=False)]
    return sub.head(top_n)

# --- Config ---
CONFIG = {}
CONFIG_PATH = os.path.join(os.path.dirname(__file__), 'config.yml')
if os.path.exists(CONFIG_PATH):
    with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
        CONFIG = yaml.safe_load(f)
DATA_ROOT = CONFIG.get('DATA_ROOT') or os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'data'))
POST_RELEASE_FLOW_URL = (CONFIG.get('POST_RELEASE_FLOW_URL') or '').strip()
AUTH_MODE = CONFIG.get('AUTH_MODE', 'none')
BEARER_TOKEN = (CONFIG.get('BEARER_TOKEN') or '').strip()
FLOW_SHARED_SECRET = (CONFIG.get('FLOW_SHARED_SECRET') or '').strip()
TIMEOUT_SECONDS = CONFIG.get('TIMEOUT_SECONDS', 45)

# --- UI config ---
st.set_page_config(page_title="Procedure Code Repository", layout="wide")

# --- Registry ---
registry_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'registry', 'devices.json'))
if os.path.exists(registry_path):
    registry = read_json(registry_path)
else:
    registry = {"Orthopedics": ["Large-Joint Reconstructive Implants"]}

# --- Sidebar: browse + global filters ---
st.sidebar.title("Browse")
ta_list = sorted(registry.keys())

# Honor navigation from global results
ta_default = st.session_state.pop('_nav_ta') if '_nav_ta' in st.session_state and st.session_state['_nav_ta'] in registry else None
ta_index = ta_list.index(ta_default) if ta_default in ta_list else 0
therapy = st.sidebar.selectbox("Therapy Area", ta_list, index=ta_index)

ds_list = sorted(registry.get(therapy, []))
ds_default = st.session_state.pop('_nav_ds') if '_nav_ds' in st.session_state and st.session_state['_nav_ds'] in ds_list else None
ds_index = ds_list.index(ds_default) if ds_default in ds_list else 0
device_series = st.sidebar.selectbox("Device Series", ds_list, index=ds_index)

st.sidebar.markdown("### Global Quick Search")
global_query = st.sidebar.text_input("Search all series (Code, Co.de, Description, Taxonomy, Country, Region, CodeType)")

global_df = load_global_index(DATA_ROOT)

ta_options = sorted(global_df["Therapy Area"].dropna().unique().tolist()) if not global_df.empty else []
ds_options = sorted(global_df["Device Series"].dropna().unique().tolist()) if not global_df.empty else []
region_options_g = sorted(global_df["Region"].dropna().unique().tolist()) if not global_df.empty else []
country_options_g = sorted(global_df["Country"].dropna().unique().tolist()) if not global_df.empty else []
codetype_options_g = sorted(global_df["CodeType"].dropna().unique().tolist()) if not global_df.empty else []

ta_sel = st.sidebar.multiselect("Therapy Area filter (global)", ta_options)
ds_sel = st.sidebar.multiselect("Device Series filter (global)", ds_options)
region_sel_global = st.sidebar.multiselect("Region filter (global)", region_options_g)
country_sel_global = st.sidebar.multiselect("Country filter (global)", country_options_g)
codetype_sel_global = st.sidebar.multiselect("CodeType filter (global)", codetype_options_g)

view_mode = st.sidebar.radio("View", ["Current series", "Global results"], index=0)

# --- Sidebar: current series filters ---
st.sidebar.markdown("---")
st.sidebar.markdown("### Current Series Filters")
q_series = st.sidebar.text_input("Quick search (current series only)")

# Compute folder paths for current series
base_folder = os.path.join(DATA_ROOT, therapy, device_series)
ensure_dirs(base_folder)
latest_json_path = os.path.join(base_folder, 'code-list.latest.json')
manifest_path = os.path.join(base_folder, 'manifest.json')
canon = read_json(latest_json_path) if os.path.exists(latest_json_path) else None
entries = canon.get('entries', []) if canon else []

country_filter = st.sidebar.multiselect(
    "Country (series)", sorted({e.get('Country','') for e in entries if e.get('Country')})
)
region_filter = st.sidebar.multiselect(
    "Region (series)", sorted({e.get('Region','') for e in entries if e.get('Region')})
)
codetype_filter = st.sidebar.multiselect(
    "CodeType (series)", sorted({e.get('CodeType','') for e in entries if e.get('CodeType')})
)

# --- Main header ---
st.title(f"{therapy} → {device_series}")

# --- Analytics / status ---
col_a, col_b, col_c, col_d = st.columns(4)
last_rel = canon['metadata'].get('last_released') if canon else None
overdue = not_refreshed_over_2y(last_rel) if last_rel else True
col_a.metric("Last Released", last_rel or "—")
col_d.metric("Rows", f"{len(entries):,}")



# ---------- MAIN: Global results ----------
if view_mode == "Global results" or (global_query and global_query.strip()):
    st.subheader("Global Results")
    if global_df.empty:
        st.info("No indexed series found yet. Release at least one series to build per-series search indexes.")
    else:
        hits = global_search_df(
            global_df, global_query,
            ta_filter=ta_sel, ds_filter=ds_sel,
            region_filter=region_sel_global, country_filter=country_sel_global,
            codetype_filter=codetype_sel_global, top_n=1000
        )
        if hits.empty:
            st.write("No results.")
        else:
            show_cols = ["Therapy Area","Device Series","Region","Country","CodeType","Code","Co.de","Description"]
            st.dataframe(hits[show_cols], use_container_width=True)
            st.markdown("**Navigate to a series**")
            nav_ta_options = sorted(hits["Therapy Area"].unique().tolist())
            nav_ta = st.selectbox("Therapy Area", nav_ta_options)
            ds_in_ta = sorted(hits.loc[hits["Therapy Area"]==nav_ta, "Device Series"].unique().tolist())
            nav_ds = st.selectbox("Device Series", ds_in_ta)
            if st.button("Open selected series"):
                st.session_state["_nav_ta"] = nav_ta
                st.session_state["_nav_ds"] = nav_ds
                st.experimental_rerun()
    st.markdown("---")

# --- Per-series filtering & table ---
def filter_rows(rows):
    out = []
    ql = (q_series or "").lower().strip()
    for r in rows:
        if country_filter and r.get("Country") not in country_filter:
            continue
        if region_filter and r.get("Region") not in region_filter:
            continue
        if codetype_filter and r.get("CodeType") not in codetype_filter:
            continue
        if ql:
            hay = " ".join([str(r.get(k,"")) for k in ["Code","Co.de","Description","Taxonomy","Modifier","Country","Region","CodeType"]]).lower()
            if ql not in hay:
                continue
        out.append(r)
    return out

filtered = filter_rows(entries) if entries else []
st.write(f"Showing {len(filtered):,} of {len(entries):,} rows")
if filtered:
    df_show = pd.DataFrame(filtered)[["Region","Country","CodeType","Code","Co.de","Modifier","Description","Taxonomy","Analyst","Last Updated"]]
    st.dataframe(df_show, use_container_width=True)

# --- Upload & Release ---

# --- Upload & Release ---
st.subheader("Upload an updated list")
uploaded = st.file_uploader("Upload Excel (.xlsx) or JSON (.json)", type=["xlsx","json"])
change_summary = st.text_input("Change summary (required for release)")

# Upload scope controls
st.markdown('**Upload scope**')
upload_scope = st.radio('Select upload scope', ['Full series (all regions)', 'Region subset'], index=1)
merge_mode = 'replace-region'
target_region_ui = ''
if upload_scope == 'Region subset':
    # - Guardrail 1 - visual banner warning
    st.info(
        "This upload will ONLY modify codes for the selected region. "
        "Codes for other regions will remain unchanged."
    )
    existing_regions = sorted({e.get('Region','') for e in entries if e.get('Region')}) if entries else []
    target_region_ui = st.selectbox('Region to update (leave blank to auto-detect from upload)', [''] + existing_regions, index=0)
    merge_mode = st.radio('Merge mode for selected region', ['Replace region (drop & replace)', 'Upsert within region'], index=0)
    merge_mode = 'replace-region' if merge_mode.startswith('Replace') else 'upsert'



def file_to_base64(path):
    with open(path, 'rb') as f:
        return base64.b64encode(f.read()).decode('utf-8')

def post_release_to_flow(flow_url: str, payload: dict, auth_mode='none', bearer_token='', shared_secret='', timeout=45):
    if not flow_url:
        return {"status": "skipped", "reason": "no_flow_url"}
    headers = {"Content-Type": "application/json"}
    if auth_mode.lower() == 'bearer' and bearer_token:
        headers['Authorization'] = f"Bearer {bearer_token}"
    if shared_secret:
        headers['X-Flow-Secret'] = shared_secret
    r = requests.post(flow_url, headers=headers, json=payload, timeout=timeout)
    try:
        r.raise_for_status()
    except Exception as ex:
        return {"status": "error", "code": r.status_code, "text": r.text[:1000]}
    if r.headers.get('content-type','').lower().startswith('application/json'):
        return r.json()
    return {"status": "ok", "text": r.text[:500]}

def compute_cadence_structures(df: pd.DataFrame):
    dfx = df[["Country","Region","Last Updated"]].copy()
    dfx = dfx[dfx['Country'].astype(str) != '']
    country_last = dfx.groupby('Country')['Last Updated'].max()
    def plus_one_year(date_str: str) -> str:
        if not date_str:
            return ''
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return (dt + timedelta(days=365)).strftime('%Y-%m-%d')
    cadence_by_country = {c: {"last_updated": lu, "next_review_due": plus_one_year(lu)} for c, lu in country_last.items()}
    dfx['Region'] = dfx['Region'].fillna('').astype(str)
    region_last_map = {}
    for region, group in dfx.groupby('Region'):
        if not region:
            continue
        lu = group['Last Updated'].max()
        region_last_map[region] = lu
    cadence_by_region = {r: {"last_updated": lu, "next_review_due": plus_one_year(lu)} for r, lu in region_last_map.items()}
    return cadence_by_country, cadence_by_region

def enforce_region_retention(manifest: dict, min_versions_per_region: int = 3) -> dict:
    """
    Keep at least N versions for each region touched by releases.
    Assumes manifest['versions'] is newest-first.
    """
    versions = manifest.get("versions", [])
    if not versions:
        return manifest

    # Build region -> versions list (newest-first)
    region_versions = {}
    for v in versions:
        for r in v.get("regions_affected", []):
            if not r:
                continue
            region_versions.setdefault(r, []).append(v["version"])

    # Determine versions to keep
    keep_versions = set()

    # Always keep the series latest
    latest = manifest.get("latest")
    if latest:
        keep_versions.add(latest)

    # Ensure minimum per-region
    for region, vlist in region_versions.items():
        keep_versions.update(vlist[:min_versions_per_region])

    # Prune manifest['versions'] accordingly (no file deletions here)
    pruned = [v for v in versions if v.get("version") in keep_versions]
    manifest["versions"] = pruned
    return manifest

SCHEMA_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'schema', 'code_list.schema.json'))

# --- Partial update helper ---
def apply_partial_update(existing_df: pd.DataFrame, new_df: pd.DataFrame, target_countries: list, mode: str = 'replace-region') -> pd.DataFrame:
    """
    Merge new_df into existing_df limited to target_countries.
    mode='replace-region': drop all existing rows for target_countries, then append all new rows for those countries.
    mode='upsert': drop existing rows whose (CodeType,Code,Modifier,Country) key appear in new_df (limited to target_countries), then append new rows.
    """
    key_cols = ['CodeType','Code','Modifier','Country']
    existing = existing_df.copy().fillna('')
    new_part = new_df[new_df['Country'].isin(target_countries)].copy().fillna('')

    if mode == 'replace-region':
        remaining = existing[~existing['Country'].isin(target_countries)]
        merged = pd.concat([remaining, new_part], ignore_index=True)
        return merged

    # upsert
    def rowkey(s):
        return tuple(str(s.get(k, '')) for k in key_cols)
    new_keys = set(new_part.apply(rowkey, axis=1))
    mask_match = existing.apply(lambda r: rowkey(r) in new_keys, axis=1)
    remaining = existing[~mask_match]
    merged = pd.concat([remaining, new_part], ignore_index=True)
    return merged

do_release = st.button("Validate & Release")
if do_release:
    if not uploaded:
        st.warning("Please upload an Excel or JSON file.")
    elif not change_summary.strip():
        st.warning("Please provide a change summary.")
    else:
        ext = os.path.splitext(uploaded.name)[1].lower()
        if ext == '.xlsx':
            content = uploaded.read()
            excel_buf = io.BytesIO(content)
            sheet = 'Code List (All Countries)'
            try:
                df_new = pd.read_excel(excel_buf, sheet_name=sheet, engine='openpyxl')
            except Exception:
                excel_buf.seek(0)
                df_new = pd.read_excel(excel_buf, engine='openpyxl')
            for c in ORTHO_TEMPLATE_COLS:
                if c not in df_new.columns:
                    df_new[c] = pd.NA
            df_new = df_new[ORTHO_TEMPLATE_COLS].dropna(how='all')

            # Normalize / coerce types for schema compliance
            df_new['Last Updated'] = pd.to_datetime(df_new['Last Updated'], errors='coerce').dt.strftime('%Y-%m-%d').fillna('')
            def to_str(v):
                import pandas as pd
                if pd.isna(v):
                    return ''
                s = str(v)
                return s[:-2] if s.endswith('.0') else s
            for col in ['Co.de','Code','Modifier','Country','Region','CodeType','Therapy Area','Device Series','Description','Taxonomy']:
                if col in df_new.columns:
                    df_new[col] = df_new[col].map(to_str)

            # --- Normalize Country to ISO3 and auto-fill Region ---
            # Capture raw country values to report unmapped items later
            raw_country_series = df_new['Country'].astype(str).fillna('') if 'Country' in df_new.columns else pd.Series(
                [], dtype=str)

            # Normalize Country → ISO3
            if 'Country' in df_new.columns:
                df_new['Country'] = df_new['Country'].apply(to_iso3)

            # Ensure Region exists and is filled from mapping if blank
            if 'Region' not in df_new.columns:
                df_new['Region'] = ''
            else:
                df_new['Region'] = df_new['Region'].fillna('')

            if 'Country' in df_new.columns:
                df_new['Region'] = df_new.apply(
                    lambda r: r['Region'] or get_region_by_country(r.get('Country', '')),
                    axis=1
                )

            # --- Warn with a list of unmapped country inputs (pre-normalization values) ---
            # If Country normalized to '' (unknown), show which inputs failed
            if 'Country' in df_new.columns and len(raw_country_series) > 0:
                # Build a mask where normalized ISO3 == '' (unmapped)
                unmapped_mask = df_new['Country'].astype(str).fillna('') == ''
                if unmapped_mask.any():
                    # Collect the original "raw" inputs that produced '' after mapping
                    failed_inputs = (
                        raw_country_series[unmapped_mask]
                        .astype(str)
                        .str.strip()
                        .replace('', pd.NA)
                        .dropna()
                        .unique()
                        .tolist()
                    )
                    if failed_inputs:
                        failed_inputs = sorted(set(failed_inputs))
                        st.error(
                            "Some uploaded Country values could **not** be mapped to ISO‑3 via `region_map.csv`:\n\n"
                            + "- " + "\n- ".join(failed_inputs) + "\n\n"
                            + "Please update `registry/region_map.csv` (add ISO2/Name/Aliases), then retry."
                        ) + st.stop()

            # Validate mapping coverage
            if 'Country' in df_new.columns:
                uploaded_countries = sorted({str(c).strip().upper() for c in df_new['Country'] if str(c).strip()})
                unmapped = [c for c in uploaded_countries if COUNTRY_TO_REGION.get(c, '') == '']
                if unmapped:
                    st.error(
                        "Some countries are not mapped to a Region in `registry/region_map.csv`: "
                        + ", ".join(unmapped)
                        + ". Please update the mapping before uploading new countries and regions."
                    ) + st.stop()

            # Partial region logic
            target_region = (target_region_ui or '').strip() if upload_scope == 'Region subset' else ''
            if upload_scope == 'Region subset':
                regions_in_upload = sorted({r for r in df_new['Region'].unique().tolist() if r})
                if len(regions_in_upload) > 1:
                    st.error(
                        f"Upload contains multiple regions after auto-fill {regions_in_upload}. "
                        "Region Subset uploads must contain exactly one region."
                    )
                    st.stop()
            if upload_scope == 'Region subset' and not target_region:
                detected_regions = sorted(
                    [r for r in (df_new['Region'].dropna().unique().tolist() if 'Region' in df_new.columns else []) if
                     r])
                if len(detected_regions) == 1:
                    target_region = detected_regions[0]
                elif len(detected_regions) > 1:
                    st.error(
                        f"Upload includes multiple regions: {detected_regions}. Please restrict to one region or pick one in the sidebar.")
                    st.stop()

            if upload_scope == 'Region subset':
                if not target_region:
                    st.error(
                        'Region subset selected but region not determined. Choose a Region or include it in the upload rows.')
                    st.stop()
                target_countries = sorted({c for _, (c, rgn) in df_new[['Country', 'Region']].dropna().iterrows() if
                                           str(rgn) == target_region})
                if not target_countries:
                    st.error(f"No countries found in upload for region '{target_region}'.")
                    st.stop()

                regions_in_upload = sorted({r for r in df_new['Region'].unique() if r})
                if len(regions_in_upload) > 1:
                    st.error(
                        f"Upload contains multiple regions {regions_in_upload}. "
                        "Region Subset uploads must contain exactly one region."
                    )
                    st.stop()

                if entries:
                    existing_df = pd.DataFrame(entries)
                    work_df = apply_partial_update(existing_df, df_new, target_countries, merge_mode)
                else:
                    work_df = df_new.copy()
            else:
                work_df = df_new

            # Build canonical from merged (work_df) and proceed
            meta = {"therapy_area": therapy, "device_series": device_series, "source_workbook": uploaded.name,
                    "source_sheet": sheet}
            new_json = df_to_canonical_json(work_df, meta)
            errs = validate_json(new_json, SCHEMA_PATH)

            if errs:
                st.error("Schema validation failed:")
                st.code("\n".join(errs))
            else:
                old_entries = canon.get('entries', []) if canon else []
                diffs = diff_entries(old_entries, new_json['entries'])
                with st.expander("Diff preview"):
                    st.write("Added:", len(diffs['added']))
                    st.write("Removed:", len(diffs['removed']))
                    st.write("Changed:", len(diffs['changed']))

                excel_latest = os.path.join(base_folder, f"{device_series} - Code List.latest.xlsx")
                with pd.ExcelWriter(excel_latest, engine='openpyxl') as w:
                    readme = pd.DataFrame({
                        'Field': ['Therapy Area','Device Series','Schema','Generated On','Source Workbook','Source Sheet','Notes'],
                        'Value': [therapy, device_series, 'Orthopedics Template (superset)', datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'), uploaded.name, sheet, 'All countries stored in one normalized sheet.']
                    })
                    readme.to_excel(w, sheet_name='README', index=False)
                    work_df.to_excel(w, sheet_name='Code List (All Countries)', index=False)  # not df_new

                cadence_by_country, cadence_by_region = compute_cadence_structures(work_df)
                snap_json, snap_excel = new_release(base_folder, new_json, excel_latest, change_summary)

                # Index + country slices
                index = build_index(new_json)
                write_json(os.path.join(base_folder, 'search-index.json'), index)

                countries = sorted({e.get('Country','') for e in new_json['entries'] if e.get('Country','')})
                for ctry in countries:
                    slice_entries = [e for e in new_json['entries'] if e.get('Country','') == ctry]
                    slice_obj = {
                        'metadata': {**new_json['metadata'], 'country': ctry,
                                     'last_updated_country': cadence_by_country.get(ctry, {}).get('last_updated'),
                                     'next_review_due_country': cadence_by_country.get(ctry, {}).get('next_review_due')},
                        'columns': new_json['columns'],
                        'entries': slice_entries
                    }
                    write_json(os.path.join(base_folder, 'country-slices', f'{ctry}.json'), slice_obj)

                # Update manifest: tag regions_affected for this version, cadence, and enforce per-region retention
                manifest = read_json(manifest_path) if os.path.exists(manifest_path) else {}

                # 1) Which regions were affected by THIS release
                if upload_scope == 'Region subset':
                    regions_affected = [target_region]
                else:
                    regions_affected = sorted({e.get("Region", "") for e in new_json["entries"] if e.get("Region")})

                # 2) Stamp regions_affected into the newest version entry (versions[0])
                if manifest.get("versions"):
                    manifest["versions"][0]["regions_affected"] = regions_affected

                # 3) Cadence maps (as before)
                manifest['cadence_by_country'] = cadence_by_country
                manifest['cadence_by_region'] = cadence_by_region

                # 4) Enforce >= 3 versions per region
                manifest = enforce_region_retention(manifest, min_versions_per_region=3)

                write_json(manifest_path, manifest)

                # Power Automate HTTP
                payload = {
                    'therapy_area': therapy,
                    'device_series': device_series,
                    'change_summary': change_summary,
                    'owner': 'Rahul Paul',
                    'reviewer': 'Rahul Paul',
                    'last_released_utc': manifest.get('cadence', {}).get('last_released'),
                    'next_review_due_utc': manifest.get('cadence', {}).get('next_review_due'),
                    'version_tag': manifest.get('latest'),
                    'diff': {'added': len(diffs['added']), 'removed': len(diffs['removed']), 'changed': len(diffs['changed'])},
                    'files': [
                        {'filename': 'code-list.latest.json','content_type': 'application/json','base64': file_to_base64(os.path.join(base_folder, 'code-list.latest.json'))},
                        {'filename': f'{device_series} - Code List.latest.xlsx','content_type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','base64': file_to_base64(excel_latest)}
                    ],
                    'country_slices': [
                        {'filename': f, 'base64': file_to_base64(os.path.join(base_folder, 'country-slices', f))}
                        for f in sorted(os.listdir(os.path.join(base_folder, 'country-slices'))) if f.lower().endswith('.json')
                    ]
                }
                notify = post_release_to_flow(POST_RELEASE_FLOW_URL, payload, auth_mode=AUTH_MODE, bearer_token=BEARER_TOKEN, shared_secret=FLOW_SHARED_SECRET, timeout=TIMEOUT_SECONDS)

                st.success("Release completed.")
                st.info(f"Post-release flow response: {notify}")
                st.rerun()

        elif ext == '.json':
            obj = json.loads(uploaded.read().decode('utf-8'))
            df_new = pd.DataFrame(obj['entries'])
            errs = validate_json(obj, SCHEMA_PATH)
            if errs:
                st.error("Schema validation failed:")
                st.code("\n".join(errs))
            else:

                # --- Normalize Country to ISO3 and auto-fill Region ---
                raw_country_series = df_new['Country'].astype(str).fillna(
                    '') if 'Country' in df_new.columns else pd.Series([], dtype=str)

                # Normalize Country → ISO3
                if 'Country' in df_new.columns:
                    df_new['Country'] = df_new['Country'].apply(to_iso3)

                # Ensure Region exists and is filled from mapping if blank
                if 'Region' not in df_new.columns:
                    df_new['Region'] = ''
                else:
                    df_new['Region'] = df_new['Region'].fillna('')

                if 'Country' in df_new.columns:
                    df_new['Region'] = df_new.apply(
                        lambda r: r['Region'] or get_region_by_country(r.get('Country', '')),
                        axis=1
                    )

                # --- Warn with a list of unmapped country inputs (pre-normalization values) ---
                if 'Country' in df_new.columns and len(raw_country_series) > 0:
                    unmapped_mask = df_new['Country'].astype(str).fillna('') == ''
                    if unmapped_mask.any():
                        failed_inputs = (
                            raw_country_series[unmapped_mask]
                            .astype(str)
                            .str.strip()
                            .replace('', pd.NA)
                            .dropna()
                            .unique()
                            .tolist()
                        )
                        if failed_inputs:
                            failed_inputs = sorted(set(failed_inputs))
                            st.error(
                                "Some uploaded Country values could **not** be mapped to ISO‑3 via `region_map.csv`:\n\n"
                                + "- " + "\n- ".join(failed_inputs) + "\n\n"
                                + "Please update `registry/region_map.csv` (add ISO2/Name/Aliases), then retry."
                            ) + st.stop()

                # Validate region mapping coverage
                if 'Country' in df_new.columns:
                    uploaded_countries = sorted(
                            {str(c).strip().upper() for c in df_new['Country'] if str(c).strip()})
                    unmapped = [c for c in uploaded_countries if COUNTRY_TO_REGION.get(c, '') == '']
                    if unmapped:
                        st.error(
                                "Some countries are not mapped to a Region in `registry/region_map.csv`: "
                                    + ", ".join(unmapped)
                                    + ". Please update the mapping before uploading new countries and regions."
                                ) + st.stop()

                # - Handling region logic
                target_region = (target_region_ui or '').strip() if upload_scope == 'Region subset' else ''
                # - Enforce one region when auto-fill
                if upload_scope == 'Region subset':
                    regions_in_upload = sorted({r for r in df_new['Region'].unique().tolist() if r})
                    if len(regions_in_upload) > 1:
                        st.error(
                            f"Upload contains multiple regions after auto-fill {regions_in_upload}. "
                            "Region Subset uploads must contain exactly one region."
                        )
                        st.stop()
                if upload_scope == 'Region subset' and not target_region:
                    detected_regions = sorted(
                        [r for r in (df_new['Region'].dropna().unique().tolist() if 'Region' in df_new.columns else [])
                         if r])
                    if len(detected_regions) == 1:
                        target_region = detected_regions[0]
                    elif len(detected_regions) > 1:
                        st.error(
                            f"Upload includes multiple regions: {detected_regions}. Please restrict to one region or pick one in the sidebar.")
                        st.stop()

                if upload_scope == 'Region subset':
                    if not target_region:
                        st.error(
                            'Region subset selected but region not determined. Choose a Region or include it in the upload rows.')
                        st.stop()
                    target_countries = sorted({c for _, (c, rgn) in df_new[['Country', 'Region']].dropna().iterrows() if
                                               str(rgn) == target_region})
                    if not target_countries:
                        st.error(f"No countries found in upload for region '{target_region}'.")
                        st.stop()

                    if entries:
                        existing_df = pd.DataFrame(entries)
                        work_df = apply_partial_update(existing_df, df_new, target_countries, merge_mode)
                    else:
                        work_df = df_new.copy()

                    # Create canonical from merged
                    meta = {"therapy_area": therapy, "device_series": device_series}
                    new_json = df_to_canonical_json(work_df, meta)
                else:
                    # Full replace from provided JSON
                    new_json = obj
                old_entries = canon.get('entries', []) if canon else []
                diffs = diff_entries(old_entries, obj['entries'])
                with st.expander("Diff preview"):
                    st.write("Added:", len(diffs['added']))
                    st.write("Removed:", len(diffs['removed']))
                    st.write("Changed:", len(diffs['changed']))

                excel_latest = os.path.join(base_folder, f"{device_series} - Code List.latest.xlsx")
                with pd.ExcelWriter(excel_latest, engine='openpyxl') as w:
                    readme = pd.DataFrame({
                        'Field': ['Therapy Area','Device Series','Schema','Generated On','Notes'],
                        'Value': [therapy, device_series, 'Orthopedics Template (superset)', datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'), 'All countries stored in one normalized sheet.']
                    })
                    readme.to_excel(w, sheet_name='README', index=False)
                    work_df.to_excel(w, sheet_name='Code List (All Countries)', index=False)

                cadence_by_country, cadence_by_region = compute_cadence_structures(work_df)
                snap_json, snap_excel = new_release(base_folder, obj, excel_latest, change_summary)
                index = build_index(obj)
                write_json(os.path.join(base_folder, 'search-index.json'), index)

                countries = sorted({e.get('Country','') for e in obj['entries'] if e.get('Country','')})
                for ctry in countries:
                    slice_entries = [e for e in obj['entries'] if e.get('Country','') == ctry]
                    slice_obj = {
                        'metadata': {**obj['metadata'], 'country': ctry,
                                     'last_updated_country': cadence_by_country.get(ctry, {}).get('last_updated'),
                                     'next_review_due_country': cadence_by_country.get(ctry, {}).get('next_review_due')},
                        'columns': obj['columns'],
                        'entries': slice_entries
                    }
                    write_json(os.path.join(base_folder, 'country-slices', f'{ctry}.json'), slice_obj)

                # Update manifest: tag regions_affected for this version, cadence, and enforce per-region retention
                manifest = read_json(manifest_path) if os.path.exists(manifest_path) else {}

                if upload_scope == 'Region subset':
                    regions_affected = [target_region]
                else:
                    regions_affected = sorted({e.get("Region", "") for e in new_json["entries"] if e.get("Region")})

                if manifest.get("versions"):
                    manifest["versions"][0]["regions_affected"] = regions_affected

                manifest['cadence_by_country'] = cadence_by_country
                manifest['cadence_by_region'] = cadence_by_region

                manifest = enforce_region_retention(manifest, min_versions_per_region=3)

                write_json(manifest_path, manifest)

                payload = {
                    'therapy_area': therapy,
                    'device_series': device_series,
                    'change_summary': change_summary,
                    'owner': 'Rahul Paul',
                    'reviewer': 'Rahul Paul',
                    'last_released_utc': manifest.get('cadence', {}).get('last_released'),
                    'next_review_due_utc': manifest.get('cadence', {}).get('next_review_due'),
                    'version_tag': manifest.get('latest'),
                    'diff': {'added': len(diffs['added']), 'removed': len(diffs['removed']), 'changed': len(diffs['changed'])},
                    'files': [
                        {'filename': 'code-list.latest.json','content_type': 'application/json','base64': file_to_base64(os.path.join(base_folder, 'code-list.latest.json'))},
                        {'filename': f'{device_series} - Code List.latest.xlsx','content_type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','base64': file_to_base64(excel_latest)}
                    ],
                    'country_slices': [
                        {'filename': f, 'base64': file_to_base64(os.path.join(base_folder, 'country-slices', f))}
                        for f in sorted(os.listdir(os.path.join(base_folder, 'country-slices'))) if f.lower().endswith('.json')
                    ]
                }
                notify = post_release_to_flow(POST_RELEASE_FLOW_URL, payload, auth_mode=AUTH_MODE, bearer_token=BEARER_TOKEN, shared_secret=FLOW_SHARED_SECRET, timeout=TIMEOUT_SECONDS)

                st.success("Release completed.")
                st.info(f"Post-release flow response: {notify}")
                st.rerun()

# === Region-level "Next Review Due" display ===
st.subheader("Next review due — by Region")

# Prefer manifest cadence (released view); compute from entries if missing
cadence_by_region = {}
if os.path.exists(manifest_path):
    try:
        _manifest_tmp = read_json(manifest_path)
        cadence_by_region = _manifest_tmp.get("cadence_by_region", {}) or {}
    except Exception:
        cadence_by_region = {}

# Fallback: compute from in-memory entries (for first-run / pre-release)
if not cadence_by_region and entries:
    # If you already have compute_cadence_structures(df) imported, use it:
    try:
        df_ui = pd.DataFrame(entries)
        if "Last Updated" in df_ui.columns:
            df_ui["Last Updated"] = pd.to_datetime(
                df_ui["Last Updated"], errors="coerce"
            ).dt.strftime("%Y-%m-%d").fillna("")
        _, cadence_by_region = compute_cadence_structures(df_ui)
    except Exception:
        cadence_by_region = {}

# Build a small table to show in the UI
def _to_date(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except Exception:
        return None

rows = []
today = datetime.utcnow().date()
for region, vals in (cadence_by_region or {}).items():
    lu = vals.get("last_updated") or ""
    nd = vals.get("next_review_due") or ""
    due_d = _to_date(nd)
    if not due_d:
        continue
    days_left = (due_d - today).days
    if days_left < 0:
        status = "🔴 Overdue"
    elif days_left <= 30:
        status = "🟠 Due soon"
    else:
        status = "✅ On track"
    rows.append({
        "Region": region,
        "Last Updated": lu,
        "Next Review Due": nd,
        "Days Left": days_left,
        "Status": status
    })

if rows:
    region_kpi_df = pd.DataFrame(rows).sort_values(["Next Review Due", "Region"])
    # Optional single-region metric if user filtered to one Region
    try:
        if 'region_filter' in globals() and region_filter and len(region_filter) == 1:
            _r = region_filter[0]
            sel = region_kpi_df[region_kpi_df["Region"] == _r]
            if not sel.empty:
                mcol1, mcol2, mcol3 = st.columns(3)
                mcol1.metric("Region", _r)
                mcol2.metric("Next Review Due", sel.iloc[0]["Next Review Due"])
                mcol3.metric("Days Left", int(sel.iloc[0]["Days Left"]))
    except Exception:
        pass

    st.dataframe(region_kpi_df, use_container_width=True)
else:
    st.info("No region cadence available yet. Release once to populate manifest, or ensure 'Last Updated' is present.")

# --- Version history (table) ---
st.subheader("Version history")


def _fmt_dt(dt_str: str) -> str:
    return dt_str or ""

if os.path.exists(manifest_path):
    try:
        manifest = read_json(manifest_path)
        versions = manifest.get("versions", []) or []
        if not versions:
            st.info("No versions have been released yet.")
        else:
            rows = []
            region_counts = {}
            for v in versions:
                # - Display per-region counts
                for r in v.get("regions_affected", []):
                    region_counts[r] = region_counts.get(r, 0) + 1
                if region_counts:
                    st.caption(f"Region version counts: {region_counts}")
                rows.append({
                    "Version": v.get("version", ""),
                    "Created On (UTC)": _fmt_dt(v.get("created_at", "")),
                    "Region Affected": v.get("regions_affected", ""),
                    "Region Version Count": region_counts,
                    "Lifecycle": v.get("lifecycle", ""),
                    "Change Summary": v.get("change_summary", ""),
                    "JSON File": v.get("file_json", ""),
                    "Excel File": v.get("file_excel", ""),
                    "Owner": v.get("owner", ""),
                    "Reviewer": v.get("reviewer", ""),
                    "Checksum": v.get("checksum", "")
                })


            hist_df = pd.DataFrame(rows)
            if "Created On (UTC)" in hist_df.columns:
                hist_df = hist_df.sort_values(by=["Created On (UTC)", "Version"], ascending=[False, False], na_position="last")

            # Show only recent versions by default (latest 5)
            show_all = st.checkbox("Show all versions", value=False)
            display_df = hist_df.copy()
            if not show_all:
                display_df = display_df.head(5)
            st.dataframe(display_df, use_container_width=True)

            st.markdown("#### Download a prior snapshot")
            version_list = hist_df["Version"].tolist()
            sel_version = st.selectbox("Select version", version_list, index=0 if version_list else None)
            if sel_version:
                vrec = next((x for x in versions if x.get("version") == sel_version), None)
                if vrec:
                    json_snap = os.path.join(base_folder, "snapshots", vrec.get("file_json", ""))
                    xlsx_snap = os.path.join(base_folder, "snapshots", vrec.get("file_excel", ""))
                    dcol1, dcol2 = st.columns(2)
                    if os.path.exists(json_snap):
                        with open(json_snap, "rb") as f:
                            dcol1.download_button(
                                label=f"Download JSON ({sel_version})",
                                data=f.read(),
                                file_name=os.path.basename(json_snap),
                                mime="application/json"
                            )
                    if os.path.exists(xlsx_snap):
                        with open(xlsx_snap, "rb") as f:
                            dcol2.download_button(
                                label=f"Download Excel ({sel_version})",
                                data=f.read(),
                                file_name=os.path.basename(xlsx_snap),
                                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                            )
                else:
                    st.warning("Selected version metadata not found in manifest.")
    except Exception as ex:
        st.error(f"Could not read version history: {ex}")
else:
    st.info("No manifest found yet. Release once to create your first version.")

# --- Coverage ---
if entries:
    colx, coly = st.columns(2)
    cc = counts_by_country(entries)
    ct = counts_by_codetype(entries)
    if cc:
        colx.write("Rows per Country")
        colx.bar_chart(pd.DataFrame.from_dict(cc, orient='index', columns=['rows']))
    if ct:
        coly.write("Rows per CodeType")
        coly.bar_chart(pd.DataFrame.from_dict(ct, orient='index', columns=['rows']))
    cr = pd.Series([e.get('Region','') for e in entries if e.get('Region')]).value_counts().to_dict() if entries else {}
    if cr:
        st.write("Rows per Region")
        st.bar_chart(pd.DataFrame.from_dict(cr, orient='index', columns=['rows']))