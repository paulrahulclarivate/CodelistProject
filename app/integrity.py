"""Safety checks for single-region imports; used by both Excel and JSON routes."""
from collections import Counter
import json
import pandas as pd

KEY_FIELDS = ('CodeType', 'Code', 'Modifier', 'Country')


def _text(value):
    if value is None or (not isinstance(value, (list, dict)) and pd.isna(value)):
        return ''
    return str(value).strip()


def _rows(df):
    return df.where(pd.notna(df), '').to_dict(orient='records')


def _fingerprints(records):
    """Compare row multisets: ordering is irrelevant but duplicate counts matter."""
    return Counter(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)
                   for row in records)


def _reject_ambiguous_keys(records, label):
    keys = [tuple(_text(r.get(k)) for k in KEY_FIELDS) for r in records]
    repeats = [key for key, count in Counter(keys).items() if count > 1]
    if repeats:
        raise ValueError(
            f'{label} has {len(repeats)} ambiguous (CodeType, Code, Modifier, Country) '
            'key(s). Upsert cannot safely identify rows with duplicate keys; '
            'use Replace region or resolve the ambiguity first. '
            f'Example: {repeats[0]!r}'
        )


def validate_unchanged_regions(before, after, target_region):
    """Protect only regions already present outside the chosen upload scope."""
    protected = {_text(row.get('Region')) for row in before} - {target_region}
    for region in protected:
        old = [row for row in before if _text(row.get('Region')) == region]
        new = [row for row in after if _text(row.get('Region')) == region]
        if _fingerprints(old) != _fingerprints(new):
            raise ValueError(f'Upload would modify existing, unaffected region {region!r}. Release blocked.')
    extra = {_text(row.get('Region')) for row in after} - ({target_region} | protected)
    if extra:
        raise ValueError(f'Unexpected regions introduced: {sorted(extra)}')


def merge_region(existing_df: pd.DataFrame, incoming_df: pd.DataFrame,
                 target_region: str, mode: str = 'replace-region') -> pd.DataFrame:
    """Replace an ENTIRE region or upsert its unique keys; other regions are immutable.

    Regions never uploaded are not required. A first-region upload is valid.
    Blank or mixed upload regions are rejected, even if UI selected a target.
    """
    if mode not in ('replace-region', 'upsert'):
        raise ValueError(f'Unsupported merge mode: {mode}')
    target_region = _text(target_region)
    if not target_region:
        raise ValueError('Choose or detect a target region before releasing.')
    if incoming_df.empty:
        raise ValueError('An empty-region replacement requires a separate explicit deletion workflow.')
    for label, frame in (('Incoming', incoming_df), ('Existing', existing_df)):
        if 'Region' not in frame.columns:
            if not frame.empty:
                raise ValueError(f'{label} records have no Region field.')
    upload_regions = {_text(r) for r in incoming_df['Region']}
    if upload_regions != {target_region}:
        raise ValueError(f'Upload region(s) {sorted(upload_regions)} do not match target {target_region!r}.')

    before = _rows(existing_df)
    incoming = _rows(incoming_df)
    other = [r for r in before if _text(r.get('Region')) != target_region]
    current = [r for r in before if _text(r.get('Region')) == target_region]
    if mode == 'replace-region':
        result = other + incoming
    else:
        _reject_ambiguous_keys(current, 'Existing target region')
        _reject_ambiguous_keys(incoming, 'Incoming target region')
        new_keys = {tuple(_text(r.get(k)) for k in KEY_FIELDS) for r in incoming}
        remaining = [r for r in current
                     if tuple(_text(r.get(k)) for k in KEY_FIELDS) not in new_keys]
        result = other + remaining + incoming
    validate_unchanged_regions(before, result, target_region)
    # Preserve original columns and append any genuinely new fields.
    columns = list(dict.fromkeys([*existing_df.columns, *incoming_df.columns]))
    return pd.DataFrame(result, columns=columns).fillna('')
