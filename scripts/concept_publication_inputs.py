"""Production-only integrity and business-field checks for concept publication."""
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
from backfill_kpl_concept_cons_dry_run import SOURCE_FIELDS

def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()

def verify_manifest(folder):
    folder = Path(folder).resolve()
    checks = json.loads((folder / "checksums.json").read_text())
    if not isinstance(checks, dict) or not checks:
        raise ValueError("nonempty source manifest required")
    for name, expected in checks.items():
        path = (folder / name).resolve()
        if (not isinstance(expected, str)
                or not re.fullmatch("[0-9a-f]{64}", expected)
                or not path.is_relative_to(folder) or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
            raise ValueError("source manifest integrity mismatch")

def validated(rows, day):
    result, names = {}, {}
    for source in rows:
        if not set(SOURCE_FIELDS).issubset(source):
            raise ValueError("missing concept business field")
        row = {}
        for field in SOURCE_FIELDS:
            value = source[field]
            if field != "hot_num":
                if value is None:
                    value = ""
                if not isinstance(value, str):
                    raise ValueError("non-string textual business value")
                row[field] = value
            else:
                if value is None or value == "" or isinstance(value, bool):
                    raise ValueError("missing or invalid member popularity")
                try:
                    number = Decimal(str(value))
                except InvalidOperation as exc:
                    raise ValueError("invalid member popularity") from exc
                if (not number.is_finite() or number < 0
                        or number != number.to_integral_value()):
                    raise ValueError("invalid member popularity")
                row[field] = str(int(number))
        if (row["trade_date"] != day
                or not re.fullmatch(r"\d{6}\.KP", row["ts_code"])
                or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", row["con_code"])
                or not row["name"]):
            raise ValueError("invalid concept business key or name")
        key = (row["trade_date"], row["ts_code"], row["con_code"])
        if key in result:
            raise ValueError("duplicate concept membership")
        if row["ts_code"] in names and names[row["ts_code"]] != row["name"]:
            raise ValueError("conflicting concept names")
        names[row["ts_code"]] = row["name"]
        result[key] = row
    return result
