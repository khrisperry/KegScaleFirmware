#!/usr/bin/env python3
"""Plain-words release notes (docs/changelog.json).

KegScale Cloud serves this file at /changelog and /v1/changelog; the app and
the scale's web page link to it. Every version published to Dev needs an
entry, and promote_dev_to_production.py fills in its "production" date.

  python tools/changelog.py check          # validate the file
  python tools/changelog.py show scale V2.2.8
"""

from datetime import date
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG_PATH = ROOT / "docs" / "changelog.json"

DEVICES = ("scale", "display", "touchscreen")
# Release-tool device names that share another device's notes.
DEVICE_ALIASES = {"scale-c3": "scale"}
VERSION = re.compile(r"^V\d+\.\d+\.\d+$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LISTS = ("fixed", "changed", "added")
MAX_TEXT = 600


def notes_device(device):
    return DEVICE_ALIASES.get(device, device)


def version_key(version):
    return tuple(int(p) for p in version[1:].split("."))


def load(path=CHANGELOG_PATH):
    return json.loads(path.read_text(encoding="utf-8"))


def save(data, path=CHANGELOG_PATH):
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8"
    )


def validate(data):
    """Return a list of problems (empty when the file is good)."""
    errors = []
    if data.get("schema") != 1:
        errors.append("schema must be 1")
    names = data.get("devices")
    if not isinstance(names, dict) or set(names) != set(DEVICES):
        errors.append(f"devices must name exactly {', '.join(DEVICES)}")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["entries must be a list"]
    seen = set()
    for i, e in enumerate(entries):
        where = f"entry {i} ({e.get('device')} {e.get('version')})"
        if e.get("device") not in DEVICES:
            errors.append(f"{where}: unknown device")
        if not isinstance(e.get("version"), str) or not VERSION.match(e["version"]):
            errors.append(f"{where}: version must look like V1.2.3")
            continue
        key = (e.get("device"), e["version"])
        if key in seen:
            errors.append(f"{where}: duplicate")
        seen.add(key)
        if not isinstance(e.get("dev"), str) or not DATE.match(e["dev"]):
            errors.append(f"{where}: dev date must be YYYY-MM-DD")
        prod = e.get("production")
        if prod is not None and (not isinstance(prod, str) or not DATE.match(prod)):
            errors.append(f"{where}: production must be null or YYYY-MM-DD")
        if prod and e.get("dev") and prod < e["dev"]:
            errors.append(f"{where}: production date is before the dev date")
        summary = e.get("summary")
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 200:
            errors.append(f"{where}: summary must be 1-200 characters")
        total = 0
        for name in LISTS:
            items = e.get(name)
            if not isinstance(items, list) or not all(
                isinstance(s, str) and s.strip() and len(s) <= MAX_TEXT for s in items
            ):
                errors.append(f"{where}: {name} must be a list of short strings")
                continue
            total += len(items)
        if total == 0:
            errors.append(f"{where}: needs at least one fixed, changed or added item")
    return errors


def find(data, device, version):
    device = notes_device(device)
    for e in data.get("entries", []):
        if e.get("device") == device and e.get("version") == version:
            return e
    return None


def mark_production(device, version, when=None, path=CHANGELOG_PATH):
    """Set the entry's production date (kept if already set). Raises
    SystemExit when there is no entry: promotion needs release notes."""
    data = load(path)
    entry = find(data, device, version)
    if entry is None:
        raise SystemExit(
            f"docs/changelog.json has no entry for {notes_device(device)} {version}: "
            "add release notes before promoting"
        )
    if not entry.get("production"):
        entry["production"] = (when or date.today()).isoformat()
        save(data, path)
    return entry


def main(argv):
    if len(argv) >= 1 and argv[0] == "check":
        errors = validate(load())
        for err in errors:
            print(f"FAIL: changelog {err}")
        if not errors:
            print("PASS: docs/changelog.json is valid")
        return 1 if errors else 0
    if len(argv) == 3 and argv[0] == "show":
        entry = find(load(), argv[1], argv[2])
        if entry is None:
            print("no entry")
            return 1
        print(json.dumps(entry, indent=2))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
