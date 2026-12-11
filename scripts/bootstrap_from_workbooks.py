import os, json, pandas as pd
from app.converter import normalize_excel_to_df, df_to_canonical_json
from app.repo_manager import ensure_dirs, write_json

REPO_ROOT = os.path.dirname(os.path.dirname(__file__))
DATA_ROOT = os.path.join(REPO_ROOT, 'data')

def seed_from_workbook(xlsx_path, therapy, device_series, sheet='Code List (All Countries)'):
    base = os.path.join(DATA_ROOT, therapy, device_series)
    ensure_dirs(base)
    df = normalize_excel_to_df(xlsx_path, sheet)
    meta = {"therapy_area": therapy, "device_series": device_series, "source_workbook": os.path.basename(xlsx_path), "source_sheet": sheet}
    obj = df_to_canonical_json(df, meta)
    write_json(os.path.join(base, 'code-list.latest.json'), obj)
    manifest = {"key": {"therapy_area": therapy, "device_series": device_series}, "latest": "", "versions": [], "retention_policy": {"min_past_versions": 3}}
    write_json(os.path.join(base, 'manifest.json'), manifest)

if __name__ == '__main__':
    pass
