from datetime import datetime, timezone
from collections import Counter

def parse_iso(ts):
    for fmt in ("%Y-%m-%dT%H:%M:%SZ","%Y-%m-%d"):
        try:
            return datetime.strptime(ts, fmt).replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return None

def not_refreshed_over_2y(last_released_iso: str) -> bool:
    if not last_released_iso:
        return True
    dt = parse_iso(last_released_iso)
    if not dt:
        return True
    delta = datetime.now(timezone.utc) - dt
    return delta.days > 730

def counts_by_country(entries):
    return Counter([e.get("Country","") for e in entries if e.get("Country")])

def counts_by_codetype(entries):
    return Counter([e.get("CodeType","") for e in entries if e.get("CodeType")])
