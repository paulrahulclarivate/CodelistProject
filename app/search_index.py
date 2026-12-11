SEARCH_FIELDS = ["Code","Co.de","Description","Taxonomy","Modifier","Country","Region"]

def build_index(canonical_json: dict) -> dict:
    recs = []
    for row in canonical_json.get("entries", []):
        recs.append({k: row.get(k, "") for k in SEARCH_FIELDS})
    return {
        "generated_at": canonical_json["metadata"].get("last_released") or canonical_json["metadata"].get("last_updated"),
        "fields": SEARCH_FIELDS,
        "records": recs
    }
