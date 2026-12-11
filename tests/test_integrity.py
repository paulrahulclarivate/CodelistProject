"""Run: python -m unittest discover -s tests -v (from repository root)."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from converter import df_to_canonical_json, normalize_code, to_iso3
from integrity import merge_region, validate_unchanged_regions
from repo_manager import new_release, read_json, diff_entries


def row(region, country, code, description='Procedure', **extra):
    return {'Region': region, 'Country': country, 'CodeType': 'CPT',
            'Code': code, 'Modifier': '', 'Description': description,
            'Therapy Area': 'Orthopedics', 'Device Series': 'Demo',
            'Last Updated': '2026-11-10', 'Analyst': 'Analyst', **extra}


class ConversionTests(unittest.TestCase):
    def test_text_codes_preserve_trailing_and_leading_zeroes(self):
        for code in ('1200', 'A0', '0010', '0JH632Z', '1200.0'):
            self.assertEqual(normalize_code(code), code)
        self.assertEqual(normalize_code(123.0), '123')
        self.assertEqual(normalize_code(1200), '1200')
        self.assertEqual(normalize_code(None), '')
        self.assertEqual(normalize_code(float('nan')), '')

    def test_canonical_does_not_strip_digits(self):
        data = pd.DataFrame([row('USA', 'USA', '0010', **{'Co.de': 'A0'})])
        result = df_to_canonical_json(data, {'therapy_area': 'Orthopedics', 'device_series': 'Demo'})
        self.assertEqual(result['entries'][0]['Code'], '0010')
        self.assertEqual(result['entries'][0]['Co.de'], 'A0')

    def test_country_alias(self):
        self.assertEqual(to_iso3('Fr.Ance'), 'FRA')
        self.assertEqual(to_iso3('unknown-country'), '')


class RegionTests(unittest.TestCase):
    def test_first_region_no_other_region_required(self):
        uploaded = pd.DataFrame([row('EU', 'FRA', '1200')])
        merged = merge_region(pd.DataFrame(), uploaded, 'EU')
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged.iloc[0]['Region'], 'EU')

    def test_existing_regions_retained_on_new_region(self):
        old = pd.DataFrame([row('EU', 'FRA', 'A0')])
        merged = merge_region(old, pd.DataFrame([row('USA', 'USA', 'B0')]), 'USA')
        self.assertCountEqual(merged['Code'].tolist(), ['A0', 'B0'])

    def test_replace_entire_region_not_only_uploaded_countries(self):
        old = pd.DataFrame([row('EU', 'FRA', 'OLD1'), row('EU', 'DEU', 'OLD2'),
                            row('USA', 'USA', 'KEEP')])
        uploaded = pd.DataFrame([row('EU', 'FRA', 'NEW')])
        merged = merge_region(old, uploaded, 'EU', 'replace-region')
        self.assertCountEqual(merged['Code'].tolist(), ['NEW', 'KEEP'])

    def test_upsert_preserves_other_region_and_unmatched_target(self):
        old = pd.DataFrame([row('EU', 'FRA', '0010', 'Old'),
                            row('EU', 'FRA', 'MORE'), row('USA', 'USA', 'KEEP')])
        uploaded = pd.DataFrame([row('EU', 'FRA', '0010', 'New')])
        merged = merge_region(old, uploaded, 'EU', 'upsert')
        self.assertCountEqual(merged['Code'].tolist(), ['0010', 'MORE', 'KEEP'])
        self.assertEqual(merged.loc[merged.Code == '0010', 'Description'].iloc[0], 'New')

    def test_excel_json_exports_match_merged_rows(self):
        existing = pd.DataFrame([row('EU', 'FRA', 'A0'), row('USA', 'USA', '1200')])
        incoming = pd.DataFrame([row('EU', 'FRA', '0010')])
        merged = merge_region(existing, incoming, 'EU')
        canonical = df_to_canonical_json(merged.copy(), {'therapy_area': 'Orthopedics',
                                                          'device_series': 'Demo'})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'latest.xlsx')
            with pd.ExcelWriter(path, engine='openpyxl') as writer:
                merged.to_excel(writer, sheet_name='Code List (All Countries)', index=False)
            restored = pd.read_excel(path, sheet_name='Code List (All Countries)',
                                     dtype={'Code': str}).fillna('')
        self.assertCountEqual(restored['Code'].tolist(),
                              [r['Code'] for r in canonical['entries']])
        self.assertCountEqual(restored['Region'].tolist(),
                              [r['Region'] for r in canonical['entries']])

    def test_mixed_or_wrong_regions_rejected(self):
        with self.assertRaisesRegex(ValueError, 'do not match'):
            merge_region(pd.DataFrame(), pd.DataFrame([row('EU', 'FRA', '1'),
                                                      row('USA', 'USA', '2')]), 'EU')
        with self.assertRaisesRegex(ValueError, 'do not match'):
            merge_region(pd.DataFrame(), pd.DataFrame([row('USA', 'USA', '2')]), 'EU')

    def test_empty_replacement_rejected(self):
        with self.assertRaisesRegex(ValueError, 'empty-region'):
            merge_region(pd.DataFrame(), pd.DataFrame(), 'EU')

    def test_ambiguous_upsert_key_rejected(self):
        old = pd.DataFrame([row('EU', 'FRA', 'X', group='A'),
                            row('EU', 'FRA', 'X', group='B')])
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            merge_region(old, pd.DataFrame([row('EU', 'FRA', 'X')]), 'EU', 'upsert')

    def test_protected_region_record_and_multiplicity(self):
        before = [row('EU', 'FRA', 'ONE'), row('USA', 'USA', 'KEEP'),
                  row('USA', 'USA', 'KEEP')]
        after = copy.deepcopy(before)
        after.pop()
        with self.assertRaisesRegex(ValueError, 'unaffected region'):
            validate_unchanged_regions(before, after, 'EU')


class HistoryTests(unittest.TestCase):
    def test_same_day_distinct_versions_and_immutable_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'Demo - Code List.latest.xlsx')
            Path(path).write_bytes(b'fake excel payload for snapshot test')
            payload = {'metadata': {'therapy_area': 'Orthopedics', 'device_series': 'Demo'},
                       'columns': [], 'entries': [row('EU', 'FRA', '0010')]}
            first_json, first_excel = new_release(tmp, copy.deepcopy(payload), path, 'initial')
            first_content = Path(first_json).read_bytes()
            first_excel_content = Path(first_excel).read_bytes()
            payload['entries'][0]['Code'] = '1200'
            second_json, second_excel = new_release(tmp, copy.deepcopy(payload), path, 'updated')
            manifest = read_json(os.path.join(tmp, 'manifest.json'))
            self.assertEqual(len(manifest['versions']), 2)
            self.assertEqual(len({v['version'] for v in manifest['versions']}), 2)
            self.assertNotEqual(first_json, second_json)
            self.assertEqual(Path(first_json).read_bytes(), first_content)
            self.assertEqual(Path(first_excel).read_bytes(), first_excel_content)
            self.assertEqual(read_json(os.path.join(tmp, 'code-list.latest.json'))['entries'][0]['Code'], '1200')

    def test_duplicate_aware_diff(self):
        same = row('EU', 'FRA', 'X', group='A')
        other = row('EU', 'FRA', 'X', group='B')
        result = diff_entries([same, same, other], [same, other])
        self.assertEqual(len(result['removed']), 1)
        self.assertEqual(len(result['added']), 0)
        self.assertEqual(len(result['changed']), 0)

    def test_orphan_snapshot_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = {'metadata': {}, 'columns': [], 'entries': []}
            excel = os.path.join(tmp, 'Demo.latest.xlsx')
            Path(excel).write_bytes(b'demo')
            first, _ = new_release(tmp, payload, excel, 'initial')
            os.unlink(os.path.join(tmp, 'manifest.json'))
            second, _ = new_release(tmp, payload, excel, 'after missing manifest')
            self.assertNotEqual(first, second)
            self.assertTrue(os.path.exists(first))


if __name__ == '__main__':
    unittest.main()
