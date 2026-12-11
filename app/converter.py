import pandas as pd
import os, json, re
import math
import numbers

ORTHO_TEMPLATE_COLS = [
  'Client Name','Therapy Area','Device Series','Country','Region','Taxonomy',
  'T1_Type','T1','T2_Type','T2','T3_Type','T3','T4_Type','T4','T5_Type','T5',
  'T6_Type','T6','T7_Type','T7','T8_Type','T8','T9_Type','T9','T10_Type','T10',
  'Count','Group','Logic','Type','CodeType','Code','Co.de','Modifier',
  'Description','Comments','Last Updated','Analyst'
]

# Load country→region map from CSV or JSON (CSV preferred for quick edits)

 #---------- Country/Region mapping & normalization ----------
MAP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'registry'))

def _slug(s: str) -> str:
    """Uppercase, remove spaces and punctuation for robust matching."""
    if not isinstance(s, str):
        s = '' if s is None else str(s)
    s = s.strip()
    s = re.sub(r'[^A-Za-z0-9]', '', s)  # remove all non-alphanumerics
    return s.upper()

def _read_region_map() -> pd.DataFrame:
    """
    Read region_map.csv (optionally with columns: ISO3/ Country, Region, ISO2, Name, Aliases).
    Backwards-compatible with 2 columns: Country,Region (where Country=ISO3).
    """
    csv_path = os.path.join(MAP_DIR, 'region_map.csv')
    if not os.path.exists(csv_path):
        # Fallback: try JSON (rare)
        json_path = os.path.join(MAP_DIR, 'region_map.json')
        if os.path.exists(json_path):
            with open(json_path, 'r', encoding='utf-8') as f:
                obj = json.load(f)
            # Expect {ISO3: Region}
            df = pd.DataFrame([(k, v) for k, v in obj.items()], columns=['ISO3', 'Region'])
            return df
        # Empty
        return pd.DataFrame(columns=['ISO3', 'Region', 'ISO2', 'Name', 'Aliases'])

    df = pd.read_csv(csv_path, dtype=str).fillna('')
    cols = {c.lower(): c for c in df.columns}

    # Normalize columns to a standard set (don’t fail if some are missing)
    def col(name, fallback=None):
        return cols.get(name.lower(), fallback)

    # Handle legacy: 'Country' column actually stores ISO3 codes
    if col('ISO3') is None and col('Country') is not None:
        df = df.rename(columns={col('Country'): 'ISO3'})
    elif col('ISO3') is None:
        df['ISO3'] = ''  # ensure column exists

    if col('Region') is None:
        df['Region'] = ''

    if col('ISO2') is None:
        df['ISO2'] = ''
    if col('Name') is None:
        df['Name'] = ''
    if col('Aliases') is None:
        df['Aliases'] = ''

    # Standardize final column names
    rename_map = {}
    for wanted in ['ISO3','Region','ISO2','Name','Aliases']:
        if col(wanted) is not None and col(wanted) != wanted:
            rename_map[col(wanted)] = wanted
    if rename_map:
        df = df.rename(columns=rename_map)

    return df[['ISO3','Region','ISO2','Name','Aliases']]

_REGION_DF = _read_region_map()

# ISO3 -> Region (primary mapping)
COUNTRY_TO_REGION = {
    str(row['ISO3']).strip().upper(): str(row['Region']).strip()
    for _, row in _REGION_DF.iterrows() if str(row['ISO3']).strip()
}

# Build alias map → ISO3
COUNTRY_ALIASES = {}  # slug(value) -> ISO3

for _, row in _REGION_DF.iterrows():
    iso3 = str(row['ISO3']).strip().upper()
    if not iso3:
        continue

    # Always map ISO3 itself
    COUNTRY_ALIASES[_slug(iso3)] = iso3

    # ISO2
    iso2 = str(row['ISO2']).strip()
    if iso2:
        COUNTRY_ALIASES[_slug(iso2)] = iso3

    # Name
    name = str(row['Name']).strip()
    if name:
        COUNTRY_ALIASES[_slug(name)] = iso3

    # Aliases (pipe-separated)
    aliases = str(row['Aliases']).strip()
    if aliases:
        for token in [x.strip() for x in aliases.split('|') if x.strip()]:
            COUNTRY_ALIASES[_slug(token)] = iso3

def to_iso3(raw_country: str) -> str:
    """
    Convert any reasonable country input (name, ISO2, ISO3, mixed case with punctuation)
    into canonical ISO3 based on region_map.csv (+ optional columns).
    Returns '' if we can't determine it.
    """
    if raw_country is None:
        return ''
    s = str(raw_country).strip()
    if not s:
        return ''
    # Try direct ISO3 if already ISO3 and known
    if len(s) == 3 and s.upper() in COUNTRY_TO_REGION:
        return s.upper()

    # Slug lookup (handles names, ISO2, punctuation & case)
    iso3 = COUNTRY_ALIASES.get(_slug(s), '')
    return iso3

def get_region_by_country(country: str) -> str:
    iso3 = to_iso3(country)
    return COUNTRY_TO_REGION.get(iso3, '')


def normalize_code(value) -> str:
    """Preserve code text exactly (apart from surrounding whitespace).

    Convert numeric integral cells without decimal suffixes; never strip digits
    from an original string. Excel numeric cells cannot restore leading zeros.
    """
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ''
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, numbers.Integral) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, numbers.Real):
        if not math.isfinite(value):
            return ''
        return str(int(value)) if float(value).is_integer() else str(value)
    return str(value).strip()


def normalize_excel_to_df(xlsx_path: str, sheet: str) -> pd.DataFrame:
    df = pd.read_excel(xlsx_path, sheet_name=sheet, engine='openpyxl',
                       dtype={'Code': object, 'Co.de': object, 'Modifier': object})
    df = df.dropna(how='all')
    for c in ORTHO_TEMPLATE_COLS:
        if c not in df.columns:
            df[c] = pd.NA
    df = df[ORTHO_TEMPLATE_COLS].copy()
    # Normalize Country → ISO3
    if 'Country' in df.columns:
        df['Country'] = df['Country'].apply(to_iso3)

    # Ensure Region is set (from Country mapping) when missing/blank
    if 'Region' not in df.columns:
        df['Region'] = ''
    else:
        df['Region'] = df['Region'].fillna('')

    if 'Country' in df.columns:
        df['Region'] = df.apply(
            lambda r: r['Region'] or get_region_by_country(r.get('Country', '')),
            axis=1
        )
    df['Last Updated'] = pd.to_datetime(df['Last Updated'], errors='coerce').dt.strftime('%Y-%m-%d')

    for c in ('Code', 'Co.de', 'Modifier'):
        df[c] = df[c].map(normalize_code)

    def derive(row):
        code = normalize_code(row.get('Code'))
        co_de = normalize_code(row.get('Co.de'))
        return co_de.replace('.', '') if co_de and (not code or code.replace('.','') != co_de.replace('.','')) else code
    df['Code'] = df.apply(derive, axis=1)

    def build_tax(row):
        if pd.notna(row.get('Taxonomy')) and str(row['Taxonomy']).strip():
            return row['Taxonomy']
        parts = []
        for i in range(1,11):
            ttype = row.get(f"T{i}_Type")
            tval  = row.get(f"T{i}")
            if pd.notna(ttype) and str(ttype).strip():
                parts.append(str(ttype).strip())
            if pd.notna(tval) and str(tval).strip():
                parts.append(str(tval).strip())
        return "|".join(parts) if parts else ''
    df['Taxonomy'] = df.apply(build_tax, axis=1)

    # Derive Region from mapping if missing/blank
    if 'Region' in df.columns:
        df['Region'] = df['Region'].fillna('')
    else:
        df['Region'] = ''
    if 'Country' in df.columns:
        df['Region'] = df.apply(lambda r: r['Region'] or COUNTRY_TO_REGION.get(str(r.get('Country','')).upper(), ''), axis=1)

    return df


def df_to_canonical_json(df: pd.DataFrame, meta: dict) -> dict:
    # Normalize row-level 'Last Updated' to string date
    if 'Last Updated' in df.columns:
        df['Last Updated'] = pd.to_datetime(df['Last Updated'], errors='coerce').dt.strftime('%Y-%m-%d').fillna('')

    # Defensive: force critical text fields to strings
    cols_text = ['Co.de','Code','Modifier','Country','Region','CodeType',
                 'Therapy Area','Device Series','Description','Taxonomy']
    for col in cols_text:
        if col in df.columns:
            df[col] = df[col].map(normalize_code)

    last_updated = df['Last Updated'].dropna().max() if not df.empty else None
    meta = {**meta}
    meta.setdefault('country_mode', 'multi')
    meta.setdefault('lifecycle', 'Draft')
    meta['last_updated'] = str(last_updated) if last_updated else meta.get('last_updated')

    # Normalize Country → ISO3 and ensure Region
    if 'Country' in df.columns:
        df['Country'] = df['Country'].apply(to_iso3)

    if 'Region' in df.columns:
        df['Region'] = df['Region'].fillna('')
    else:
        df['Region'] = ''

    if 'Country' in df.columns:
        df['Region'] = df.apply(
            lambda r: r['Region'] or get_region_by_country(r.get('Country', '')),
            axis=1
        )

    return {
        'metadata': meta,
        'columns': ORTHO_TEMPLATE_COLS,
        'entries': df.fillna('').to_dict(orient='records')
    }
