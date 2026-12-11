import json, os, hashlib
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Tuple

ISO_UTC = "%Y-%m-%dT%H:%M:%SZ"

def sha256_json(obj: dict) -> str:
    payload = json.dumps(obj, ensure_ascii=False, separators=(',',':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()

def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime(ISO_UTC)

def ensure_dirs(base: str):
    os.makedirs(os.path.join(base, 'snapshots'), exist_ok=True)
    os.makedirs(os.path.join(base, 'country-slices'), exist_ok=True)

def write_json(path: str, obj: dict):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)

def read_json(path: str) -> dict:
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)

def version_tag(ts: datetime=None, revision: int=1) -> str:
    ts = ts or datetime.now(timezone.utc)
    return ts.strftime("%Y.%m.%d") + f"-r{revision}"


def _atomic_json(path: str, obj: dict):
    """Write metadata through a replace so readers never see partial JSON."""
    import tempfile
    folder = os.path.dirname(path)
    fd, temp = tempfile.mkstemp(prefix='.release-', suffix='.tmp', dir=folder)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(obj, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _reserve_snapshot(path: str, data: bytes):
    """O_EXCL protects old snapshots even if the manifest was lost."""
    with open(path, 'xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def _series_lock(path):
    """Cross-platform advisory lock for local Windows and POSIX installations."""
    import time
    with open(path, 'a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            if not lock.read(1):
                lock.seek(0)
                lock.write(b'\0')
                lock.flush()
            lock.seek(0)
            for attempt in range(100):
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if attempt == 99:
                        raise TimeoutError('Timed out waiting for release lock.')
                    time.sleep(0.1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def new_release(base: str, json_obj: dict, excel_file_latest: str, change_summary: str,
                owner="Rahul Paul", reviewer="Rahul Paul",
                cadence_days: int=365, regions_affected=None,
                countries_affected=None, cadence_by_country=None,
                cadence_by_region=None) -> Tuple[str, str]:
    """Create one unique immutable local release under a per-series file lock.

    Local concurrency is serialized. The calling app must verify SharePoint
    publication separately; this function does not attest to remote delivery.
    """
    import copy
    import re

    ensure_dirs(base)
    manifest_path = os.path.join(base, 'manifest.json')
    latest_json = os.path.join(base, 'code-list.latest.json')
    with _series_lock(os.path.join(base, '.release.lock')):
        manifest = (read_json(manifest_path) if os.path.exists(manifest_path)
                    else {'key': {}, 'latest': '', 'versions': [],
                          'retention_policy': {'min_past_versions': 3}})
        now = datetime.now(timezone.utc)
        stamp = now.strftime('%Y.%m.%d')
        matching = re.compile(r'^' + re.escape(stamp) + r'-r([0-9]+)$')
        existing_tags = [v.get('version', '') for v in manifest.get('versions', [])]
        snapshot_names = os.listdir(os.path.join(base, 'snapshots'))
        existing_tags.extend(name[len('code-list.'):-len('.json')]
                             for name in snapshot_names
                             if name.startswith('code-list.') and name.endswith('.json'))
        sequence = max((int(m.group(1)) for tag in existing_tags
                        if (m := matching.fullmatch(tag))), default=0) + 1
        vtag = version_tag(now, sequence)
        # Never overwrite an Excel or JSON snapshot, including one absent from the manifest.
        excel_basename = os.path.basename(excel_file_latest).replace('.latest', f'.{vtag}')
        snap_json = os.path.join(base, 'snapshots', f'code-list.{vtag}.json')
        snap_excel = os.path.join(base, 'snapshots', excel_basename)
        while os.path.exists(snap_json) or os.path.exists(snap_excel):
            sequence += 1
            vtag = version_tag(now, sequence)
            excel_basename = os.path.basename(excel_file_latest).replace('.latest', f'.{vtag}')
            snap_json = os.path.join(base, 'snapshots', f'code-list.{vtag}.json')
            snap_excel = os.path.join(base, 'snapshots', excel_basename)

        released = copy.deepcopy(json_obj)
        md = released.setdefault('metadata', {})
        md.update(lifecycle='Released', owner=owner, reviewer=reviewer,
                  change_summary=change_summary,
                  last_released=now.strftime(ISO_UTC),
                  next_review_due=(now + timedelta(days=cadence_days)).strftime(ISO_UTC))
        checksum = f'sha256:{sha256_json(released)}'
        version_entry = {
            'version': vtag, 'lifecycle': 'Released',
            'file_json': os.path.basename(snap_json), 'file_excel': excel_basename,
            'created_at': md['last_released'], 'change_summary': change_summary,
            'checksum': checksum, 'owner': owner, 'reviewer': reviewer,
            'regions_affected': list(regions_affected or []),
            'countries_affected': list(countries_affected or [])
        }
        updated_manifest = copy.deepcopy(manifest)
        updated_manifest['key'] = {'therapy_area': md.get('therapy_area'),
                                   'device_series': md.get('device_series')}
        updated_manifest['latest'] = vtag
        if cadence_by_country is not None:
            updated_manifest['cadence_by_country'] = cadence_by_country
        if cadence_by_region is not None:
            updated_manifest['cadence_by_region'] = cadence_by_region
        updated_manifest.setdefault('versions', []).insert(0, version_entry)
        updated_manifest['cadence'] = {
            'rule': 'last_released + 1 year', 'last_released': md['last_released'],
            'next_review_due': md['next_review_due'],
            'reminders': ['-30d', '-14d', '-7d']
        }

        # Snapshot data is reserved before latest pointers can change.
        data = json.dumps(released, ensure_ascii=False, indent=2).encode('utf-8')
        with open(excel_file_latest, 'rb') as excel_stream:
            excel_data = excel_stream.read()
        try:
            _reserve_snapshot(snap_json, data)
            _reserve_snapshot(snap_excel, excel_data)
            if sha256_json(read_json(snap_json)) != checksum.removeprefix('sha256:'):
                raise IOError('Snapshot checksum verification failed.')
            _atomic_json(latest_json, released)
            _atomic_json(manifest_path, updated_manifest)
        except Exception:
            # Do not silently replace immutable snapshots; incomplete release may
            # leave an unreferenced snapshot for manual recovery.
            raise
        json_obj.clear()
        json_obj.update(released)  # preserve previous caller's in-memory semantics
        return snap_json, snap_excel

def diff_entries(old: List[dict], new: List[dict],
                 key_fields=("CodeType", "Code", "Modifier", "Country")) -> Dict[str, List[dict]]:
    """Duplicate-aware diff: never collapse records sharing the same code key.

    Exact duplicates are matched first. Remaining records with the same key are
    paired as changes; unmatched leftovers are added or removed. Ordering of
    rows cannot affect the resulting counts.
    """
    from collections import Counter, defaultdict

    def grouped(rows):
        groups = defaultdict(Counter)
        content = {}
        for row in rows:
            key = tuple(str(row.get(k, '')) for k in key_fields)
            fingerprint = json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)
            groups[key][fingerprint] += 1
            content[fingerprint] = row
        return groups, content

    old_group, old_content = grouped(old)
    new_group, new_content = grouped(new)
    result = {'added': [], 'removed': [], 'changed': []}
    for key in sorted(set(old_group) | set(new_group)):
        old_remaining = old_group[key] - new_group[key]
        new_remaining = new_group[key] - old_group[key]
        old_rows = [old_content[value] for value in sorted(old_remaining)
                    for _ in range(old_remaining[value])]
        new_rows = [new_content[value] for value in sorted(new_remaining)
                    for _ in range(new_remaining[value])]
        pair_count = min(len(old_rows), len(new_rows))
        result['changed'].extend({'old': old_rows[i], 'new': new_rows[i]}
                                 for i in range(pair_count))
        result['removed'].extend(old_rows[pair_count:])
        result['added'].extend(new_rows[pair_count:])
    return result
