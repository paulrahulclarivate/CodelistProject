import json
from jsonschema import Draft202012Validator

def validate_json(obj: dict, schema_path: str) -> list:
    with open(schema_path, 'r', encoding='utf-8') as f:
        schema = json.load(f)
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(obj), key=lambda e: e.path)
    return [f"{'/'.join([str(p) for p in e.path])}: {e.message}" for e in errors]
