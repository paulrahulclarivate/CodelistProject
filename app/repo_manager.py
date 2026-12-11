import json, os, hashlib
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

def version_tag(ts: datetime=None) -> str:
    ts = ts or datetime.now(timezone.utc)
    return ts.strftime("%Y.%m.%d") + "-r1"

def new_release(base: str, json_obj: dict, excel_file_latest: str, change_summary: str,
                owner="Rahul Paul", reviewer="Rahul Paul",
                cadence_days: int=365) -> Tuple[str, str]:
    ensure_dirs(base)
    json_obj.setdefault("metadata", {})
    json_obj["metadata"]["lifecycle"] = "Released"
    json_obj["metadata"]["owner"] = owner
    json_obj["metadata"]["reviewer"] = reviewer
    json_obj["metadata"]["change_summary"] = change_summary
    json_obj["metadata"]["last_released"] = now_utc_iso()
    next_due = datetime.now(timezone.utc) + timedelta(days=cadence_days)
    json_obj["metadata"]["next_review_due"] = next_due.strftime(ISO_UTC)

    latest_json = os.path.join(base, "code-list.latest.json")
    write_json(latest_json, json_obj)

    manifest_path = os.path.join(base, "manifest.json")
    manifest = {"key": {}, "latest": "", "versions": [], "retention_policy": {"min_past_versions": 3}}
    if os.path.exists(manifest_path):
        manifest = read_json(manifest_path)

    md = json_obj["metadata"]
    manifest["key"] = {"therapy_area": md.get("therapy_area"), "device_series": md.get("device_series")}

    vtag = version_tag()
    checksum = f"sha256:{sha256_json(json_obj)}"
    manifest["latest"] = vtag
    version_entry = {
        "version": vtag,
        "lifecycle": "Released",
        "file_json": f"code-list.{vtag}.json",
        "file_excel": os.path.basename(excel_file_latest).replace(".latest", f".{vtag}"),
        "created_at": md.get("last_released"),
        "change_summary": change_summary,
        "checksum": checksum,
        "owner": owner, "reviewer": reviewer
    }
    manifest.setdefault("versions", [])
    manifest["versions"].insert(0, version_entry)
    manifest["cadence"] = {
        "rule": "last_released + 1 year",
        "last_released": version_entry["created_at"],
        "next_review_due": json_obj["metadata"]["next_review_due"],
        "reminders": ["-30d","-14d","-7d"]
    }
    write_json(manifest_path, manifest)

    snap_json = os.path.join(base, "snapshots", version_entry["file_json"])
    write_json(snap_json, json_obj)
    snap_excel = os.path.join(base, "snapshots", version_entry["file_excel"])

    if os.path.exists(excel_file_latest):
        import shutil
        shutil.copy2(excel_file_latest, snap_excel)

    return snap_json, snap_excel

def diff_entries(old: List[dict], new: List[dict], key_fields=("CodeType","Code","Modifier","Country")) -> Dict[str, List[dict]]:
    def key_map(rows):
        return {tuple(str(r.get(k,"")) for k in key_fields): r for r in rows}
    o = key_map(old)
    n = key_map(new)
    added = [n[k] for k in n.keys() - o.keys()]
    removed = [o[k] for k in o.keys() - n.keys()]
    changed = []
    for k in n.keys() & o.keys():
        a, b = n[k], o[k]
        if json.dumps(a, sort_keys=True) != json.dumps(b, sort_keys=True):
            changed.append({"old": o[k], "new": n[k]})
    return {"added": added, "removed": removed, "changed": changed}
