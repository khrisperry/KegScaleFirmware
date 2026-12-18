#!/usr/bin/env python3
"""Validate Keg Scale OTA artifacts, signatures, release metadata, and docs.

Examples:
  python tools/release_check.py
  python tools/release_check.py --channel dev --version V1.4.5 --device scale --source-check
  python tools/release_check.py --channel production --version V1.4.5 --device scale --require-promotion
"""

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from urllib.parse import urlparse

from ota_signing import load_public_metadata, verify_manifest
import changelog

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "release_contract.json"

ERRORS = []
WARNINGS = []
PASSES = []

_USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
_GREEN = "\033[32m" if _USE_COLOR else ""
_RED = "\033[31m" if _USE_COLOR else ""
_RESET = "\033[0m" if _USE_COLOR else ""


def _status_line(prefix, message, color):
    print(f"{color}{prefix}:{_RESET} {message}")


def fail(message):
    ERRORS.append(message)
    _status_line("FAIL", message, _RED)


def warn(message):
    WARNINGS.append(message)
    # Warnings are non-failing release-check results, but every result line keeps
    # the requested PASS:/FAIL: contract.
    _status_line("PASS", f"WARNING: {message}", _GREEN)


def passed(message):
    PASSES.append(message)
    _status_line("PASS", message, _GREEN)


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail(f"missing file: {path}")
    except json.JSONDecodeError as exc:
        fail(f"invalid JSON {path}: {exc}")
    return None


def image_identity(data):
    if len(data) < 112 or data[0] != 0xE9:
        raise ValueError("not an ESP-IDF application image")
    chip = struct.unpack_from("<H", data, 12)[0]
    if struct.unpack_from("<I", data, 32)[0] != 0xABCD5432:
        raise ValueError("missing ESP-IDF app descriptor")
    version = data[48:80].split(b"\0")[0].decode("utf-8")
    app = data[80:112].split(b"\0")[0].decode("utf-8")
    return chip, version, app


def expected_branch(channel):
    if channel == "production":
        return "main"
    if channel == "beta":
        return "beta"
    return "dev"


def expected_prefix(spec, channel):
    return (
        "https://raw.githubusercontent.com/"
        "khrisperry/KegScaleFirmware/main/"
        f"{spec['family']}/{channel}/{spec['target']}/"
    )


def verify_signature(manifest_path, signature_path, public_key_path):
    try:
        ok = verify_manifest(manifest_path, signature_path, public_key_path)
    except SystemExit as exc:
        fail(f"{manifest_path}: signature metadata invalid: {exc}")
        return False
    except Exception as exc:
        fail(f"{manifest_path}: signature verification raised {exc!r}")
        return False
    if not ok:
        fail(f"{manifest_path}: signature verification failed")
        return False
    return True


def validate_manifest(device, channel, spec, contract, expected_version=None):
    directory = ROOT / spec["family"] / channel / spec["target"]
    manifest_path = directory / "manifest.json"
    signature_path = directory / "manifest.sig"
    public_key_path = ROOT / "keys" / contract["channels"][channel]["signing_key"]

    manifest = load_json(manifest_path)
    signature = load_json(signature_path)
    public_key = load_json(public_key_path)
    if manifest is None or signature is None or public_key is None:
        return None

    if verify_signature(manifest_path, signature_path, public_key_path):
        passed(f"{device}/{channel}: manifest signature valid")

    if signature.get("channel") != channel:
        fail(
            f"{device}/{channel}: signature channel={signature.get('channel')!r}, "
            f"expected {channel!r}"
        )
    if signature.get("key_id") != public_key.get("key_id"):
        fail(
            f"{device}/{channel}: signature key_id={signature.get('key_id')!r}, "
            f"expected {public_key.get('key_id')!r}"
        )
    try:
        metadata, _ = load_public_metadata(public_key_path)
        if metadata["channel"] != channel:
            fail(
                f"{device}/{channel}: public-key channel={metadata['channel']!r}, "
                f"expected {channel!r}"
            )
    except SystemExit as exc:
        fail(f"{device}/{channel}: public-key metadata invalid: {exc}")

    required = {
        "version",
        "commit",
        "branch",
        "channel",
        "target",
        "url",
        "size",
        "sha256",
        "published_at",
    }
    missing = sorted(required.difference(manifest))
    if missing:
        fail(f"{device}/{channel}: manifest missing fields: {', '.join(missing)}")
        return manifest

    if manifest["channel"] != channel:
        fail(
            f"{device}/{channel}: manifest channel={manifest['channel']!r}, "
            f"expected {channel!r}"
        )
    if manifest["branch"] != expected_branch(channel):
        fail(
            f"{device}/{channel}: manifest branch={manifest['branch']!r}, "
            f"expected {expected_branch(channel)!r}"
        )
    if manifest["target"] != spec["target"]:
        fail(
            f"{device}/{channel}: target={manifest['target']!r}, "
            f"expected {spec['target']!r}"
        )
    if spec.get("hardware") and manifest.get("hardware") != spec["hardware"]:
        fail(
            f"{device}/{channel}: hardware={manifest.get('hardware')!r}, "
            f"expected {spec['hardware']!r}"
        )

    for key, value in spec["manifest_fields"].items():
        if manifest.get(key) != value:
            fail(
                f"{device}/{channel}: {key}={manifest.get(key)!r}, "
                f"expected {value!r}"
            )

    if expected_version and manifest["version"] != expected_version:
        fail(
            f"{device}/{channel}: version={manifest['version']}, "
            f"expected {expected_version}"
        )

    commit = manifest["commit"]
    if not isinstance(commit, str) or len(commit) != 40:
        fail(f"{device}/{channel}: commit must be a full 40-character SHA")
        return manifest

    prefix = expected_prefix(spec, channel)
    url = manifest["url"]
    if not isinstance(url, str) or not url.startswith(prefix):
        fail(f"{device}/{channel}: artifact URL is outside expected path: {url!r}")
        return manifest

    parsed = urlparse(url)
    if parsed.query or parsed.fragment:
        fail(f"{device}/{channel}: artifact URL must not contain query/fragment")

    filename = url[len(prefix):]
    expected_filename = f"{spec['app']}-{commit[:12]}.bin"
    if filename != expected_filename:
        fail(
            f"{device}/{channel}: artifact filename={filename!r}, "
            f"expected {expected_filename!r}"
        )
        return manifest

    artifact = directory / filename
    if not artifact.is_file():
        fail(f"{device}/{channel}: missing artifact {artifact}")
        return manifest

    data = artifact.read_bytes()
    actual_sha = hashlib.sha256(data).hexdigest()
    if len(data) != manifest["size"]:
        fail(
            f"{device}/{channel}: size mismatch manifest={manifest['size']} "
            f"actual={len(data)}"
        )
    if actual_sha != manifest["sha256"]:
        fail(
            f"{device}/{channel}: SHA mismatch manifest={manifest['sha256']} "
            f"actual={actual_sha}"
        )

    try:
        chip, image_version, app = image_identity(data)
    except (ValueError, UnicodeDecodeError) as exc:
        fail(f"{device}/{channel}: invalid ESP-IDF image: {exc}")
        return manifest

    if chip != spec["chip_id"]:
        fail(
            f"{device}/{channel}: image chip={chip}, "
            f"expected {spec['chip_id']}"
        )
    if app != spec["app"]:
        fail(
            f"{device}/{channel}: image app={app!r}, expected {spec['app']!r}"
        )
    if image_version != manifest["version"]:
        fail(
            f"{device}/{channel}: image version={image_version}, "
            f"manifest={manifest['version']}"
        )

    if not any(
        message.startswith(f"{device}/{channel}:")
        for message in ERRORS
    ):
        passed(
            f"{device}/{channel}: binary identity, size, SHA, hardware, "
            "protocol, URL, and metadata valid"
        )
    return manifest


def git_output(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        text=True,
        stderr=subprocess.STDOUT,
    ).strip()


def source_repo_path(spec, scale_root, display_root):
    return scale_root if spec["source_repo"] == "KegScaleESP" else display_root


def validate_source(device, manifest, spec, scale_root, display_root):
    if manifest is None:
        return
    repo = source_repo_path(spec, scale_root, display_root)
    if not repo.exists():
        fail(f"{device}: source checkout not found: {repo}")
        return

    commit = manifest.get("commit")
    try:
        git_output(repo, "cat-file", "-e", f"{commit}^{{commit}}")
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        fail(f"{device}: manifest commit {commit} is not present in {repo}: {exc}")
        return

    version_file = spec["source_version_file"]
    try:
        source_version = git_output(repo, "show", f"{commit}:{version_file}")
    except subprocess.CalledProcessError as exc:
        fail(
            f"{device}: cannot read {version_file} from manifest commit "
            f"{commit}: {exc.output.strip()}"
        )
        return

    if source_version != manifest.get("version"):
        fail(
            f"{device}: source version at {commit[:12]} is {source_version}, "
            f"manifest is {manifest.get('version')}"
        )
    else:
        passed(
            f"{device}: manifest commit exists in source and version.txt matches "
            f"{manifest.get('version')}"
        )


def validate_promotion(device, prod_manifest, dev_manifest, spec):
    if prod_manifest is None or dev_manifest is None:
        return

    if prod_manifest.get("promoted_from") != "signed-dev":
        fail(f"{device}/production: missing promoted_from='signed-dev'")
    if prod_manifest.get("source_branch") != "dev":
        fail(f"{device}/production: missing source_branch='dev'")

    dev_manifest_path = (
        ROOT / spec["family"] / "dev" / spec["target"] / "manifest.json"
    )
    expected_manifest_sha = hashlib.sha256(dev_manifest_path.read_bytes()).hexdigest()
    if prod_manifest.get("promoted_manifest_sha256") != expected_manifest_sha:
        fail(
            f"{device}/production: promoted_manifest_sha256 does not match "
            "current signed Dev manifest"
        )

    fields = ["version", "commit", "size", "sha256"]
    for field in fields:
        if prod_manifest.get(field) != dev_manifest.get(field):
            fail(
                f"{device}/production: {field} differs from Dev "
                f"({prod_manifest.get(field)!r} != {dev_manifest.get(field)!r})"
            )

    dev_url = dev_manifest.get("url", "")
    prod_url = prod_manifest.get("url", "")
    dev_name = Path(urlparse(dev_url).path).name
    prod_name = Path(urlparse(prod_url).path).name
    if dev_name != prod_name:
        fail(
            f"{device}/production: promoted binary filename differs from Dev "
            f"({prod_name!r} != {dev_name!r})"
        )

    dev_file = ROOT / spec["family"] / "dev" / spec["target"] / dev_name
    prod_file = ROOT / spec["family"] / "production" / spec["target"] / prod_name
    if dev_file.is_file() and prod_file.is_file():
        if dev_file.read_bytes() != prod_file.read_bytes():
            fail(f"{device}/production: Production bytes differ from Dev")
        else:
            passed(f"{device}/production: exact Dev binary bytes preserved")
    else:
        fail(f"{device}/production: Dev/Production artifact missing for promotion proof")


def validate_beta_mirror(device, beta_manifest, prod_manifest, spec):
    if beta_manifest is None or prod_manifest is None:
        return

    if beta_manifest.get("mirrored_from") != "production":
        fail(f"{device}/beta: missing mirrored_from='production'")
    if beta_manifest.get("source_branch") != "main":
        fail(f"{device}/beta: missing source_branch='main'")

    prod_manifest_path = (
        ROOT / spec["family"] / "production" / spec["target"] / "manifest.json"
    )
    expected_manifest_sha = hashlib.sha256(prod_manifest_path.read_bytes()).hexdigest()
    if beta_manifest.get("mirrored_manifest_sha256") != expected_manifest_sha:
        fail(
            f"{device}/beta: mirrored_manifest_sha256 does not match "
            "current signed Production manifest"
        )

    for field in ["version", "commit", "size", "sha256"]:
        if beta_manifest.get(field) != prod_manifest.get(field):
            fail(
                f"{device}/beta: {field} differs from Production "
                f"({beta_manifest.get(field)!r} != {prod_manifest.get(field)!r})"
            )

    beta_name = Path(urlparse(beta_manifest.get("url", "")).path).name
    prod_name = Path(urlparse(prod_manifest.get("url", "")).path).name
    if beta_name != prod_name:
        fail(
            f"{device}/beta: binary filename differs from Production "
            f"({beta_name!r} != {prod_name!r})"
        )

    beta_file = ROOT / spec["family"] / "beta" / spec["target"] / beta_name
    prod_file = ROOT / spec["family"] / "production" / spec["target"] / prod_name
    if beta_file.is_file() and prod_file.is_file():
        if beta_file.read_bytes() != prod_file.read_bytes():
            fail(f"{device}/beta: Beta bytes differ from Production")
        else:
            passed(f"{device}/beta: exact Production binary bytes preserved")
    else:
        fail(f"{device}/beta: Beta/Production artifact missing for mirror proof")


def production_versions(contract):
    """Per-device Production versions; old contracts had one shared version."""
    current = contract["current_production"]
    if "versions" in current:
        return dict(current["versions"])
    return {d: current["version"] for d in contract["devices"]}


def validate_firmware_docs(contract):
    readme = ROOT / "README.md"
    if not readme.is_file():
        fail("firmware README.md missing")
        return

    text = readme.read_text(encoding="utf-8")
    current = contract["current_production"]
    date_value = datetime.strptime(current["date"], "%Y-%m-%d")
    long_date = date_value.strftime("%B %d, %Y").replace(" 0", " ")
    labels = ", ".join(
        f"{contract['devices'][d].get('label', d)} **{v}**"
        for d, v in production_versions(contract).items()
    )
    expected = f"Current Production release ({long_date}): {labels}."
    if expected not in text:
        fail(f"README current-release line is stale; expected: {expected}")
    else:
        passed("firmware README current Production release matches contract")

    required_phrases = [
        "Production, Beta, and Development are supported release channels.",
        "Beta normally mirrors current Production",
        "sync_beta_to_production.py",
        "promote_dev_to_production.py",
        "release_check.py",
    ]
    for phrase in required_phrases:
        if phrase not in text:
            fail(f"firmware README missing release-policy text: {phrase!r}")


def validate_source_docs(scale_root, display_root):
    scale_readme = scale_root / "README.md"
    roadmap = scale_root / "ROADMAP.md"
    hardening = scale_root / "docs" / "system-hardening-plan.md"
    wifi_controller = scale_root / "docs" / "wifi-controller.md"
    epaper_readme = display_root / "README.md"
    epaper_architecture = display_root / "docs" / "architecture.md"
    touch_readme = display_root / "touchscreen" / "README.md"

    required = {
        scale_readme: [
            "Dev/Beta/Production OTA trust model",
            "GitHub Actions are optional",
            "Beta uses the Dev signing trust domain",
        ],
        roadmap: [
            "release/documentation automation",
            "Signed OTA manifests",
            "MQTT TLS",
            "Download Support Bundle",
        ],
        hardening: [
            "#### 11. Strengthen the OTA supply chain — COMPLETE",
            "#### 12. Clean up documentation and release metadata — COMPLETE",
            "24 pass, 0 warning, 0 failure",
        ],
        wifi_controller: [
            "six-character hexadecimal code",
            "optional web administrator PIN/session",
            "two independent Scale profiles",
            "Simultaneous Wi-Fi touchscreen plus BLE e-paper operation",
        ],
        epaper_readme: [
            "six-digit pairing code",
            "five-minute pairing window",
            "GPIO12",
            "3-minute scheduled check-in",
            "one-hour safety timer",
            "LILYGO T5 V2.3.1",
        ],
        epaper_architecture: [
            "pairing is web-driven",
            "firmware default of 1%",
            "signed repository manifest",
        ],
        touch_readme: [
            "Waveshare ESP32-S3-Touch-LCD-4B",
            "six-character hexadecimal pairing code",
            "protocol 1",
            "Beta normally mirrors current Production",
        ],
    }

    forbidden = {
        scale_readme: [
            "# KegScaleESP - V1.3.4",
            "Dev V0.0.31 supports",
            "Publish OTA Firmware GitHub Actions workflow",
        ],
        roadmap: [
            "Finish the Touch `main_wrapper.cpp` removal checkpoint",
            "Add signed OTA manifests and protected production release gates.",
            "Add MQTT TLS certificate trust/configuration",
        ],
        wifi_controller: [
            "Scale V0.0.31 introduces",
            "does not add authentication to the existing web administration interface",
            "physical simultaneous Wi-Fi/BLE behavior still needs device testing",
        ],
        epaper_readme: [
            "## V1.3.4 release",
            "## Current bring-up behavior",
        ],
        epaper_architecture: [
            "current bring-up selection",
            "falls back to 3% with older scale firmware",
        ],
        touch_readme: [
            "# Wi-Fi touchscreen controller - V1.3.4",
            "idf.py -p COM13 flash monitor",
            "no Touch Beta manifest",
            "The manually dispatched `Wi-Fi Touchscreen` workflow",
        ],
    }

    for path, phrases in required.items():
        if not path.is_file():
            warn(f"source documentation not available locally: {path}")
            continue
        text = path.read_text(encoding="utf-8")
        for phrase in phrases:
            if phrase not in text:
                fail(f"{path}: missing required release-documentation text {phrase!r}")
        for phrase in forbidden.get(path, []):
            if phrase in text:
                fail(f"{path}: stale release-documentation text still present {phrase!r}")

    if not any(str(path) in message for path in required for message in ERRORS):
        passed("source pairing, wake-policy, hardware, protocol, and hardening docs are synchronized")



def validate_changelog(manifests):
    """Every published version needs plain-words release notes; Production
    ones need their production date (set by promote_dev_to_production.py)."""
    try:
        data = changelog.load()
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        fail(f"docs/changelog.json unreadable: {exc}")
        return
    problems = changelog.validate(data)
    for problem in problems:
        fail(f"changelog: {problem}")
    if not problems:
        passed("docs/changelog.json is valid")
    for (device, channel), manifest in sorted(manifests.items()):
        if not manifest or not manifest.get("version"):
            continue
        version = manifest["version"]
        entry = changelog.find(data, device, version)
        if entry is None:
            fail(f"{device}/{channel}: no changelog entry for {version}")
        elif channel == "production" and not entry.get("production"):
            fail(f"{device}/{channel}: changelog entry for {version} has no production date")
        else:
            passed(f"{device}/{channel}: changelog entry for {version}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--device",
        action="append",
        choices=["scale", "scale-c3", "display", "touchscreen"],
        dest="devices",
        help="Device to check. Repeat as needed. Default: all.",
    )
    parser.add_argument(
        "--channel",
        action="append",
        choices=["dev", "beta", "production"],
        dest="channels",
        help="Channel to check. Repeat as needed. Default: dev, beta, and production.",
    )
    parser.add_argument(
        "--version",
        help="Require selected manifests and embedded images to use this version.",
    )
    parser.add_argument(
        "--source-check",
        action="store_true",
        help="Verify manifest commits and source version files in sibling checkouts.",
    )
    parser.add_argument(
        "--require-promotion",
        action="store_true",
        help="Require Production to be an exact signed-Dev promotion with provenance.",
    )
    parser.add_argument(
        "--allow-beta-candidate",
        action="store_true",
        help=(
            "Allow Beta to intentionally differ from Production while validating "
            "a release candidate."
        ),
    )
    parser.add_argument(
        "--skip-docs",
        action="store_true",
        help="Skip firmware/source documentation contract checks.",
    )
    parser.add_argument(
        "--scale-root",
        type=Path,
        default=ROOT.parent / "KegScaleESP",
    )
    parser.add_argument(
        "--display-root",
        type=Path,
        default=ROOT.parent / "KegScaleESPDisplay",
    )
    args = parser.parse_args()

    contract = load_json(CONTRACT_PATH)
    if contract is None:
        return 1

    devices = args.devices or [
        name for name, spec in contract["devices"].items() if not spec.get("opt_in")
    ]
    channels = args.channels or ["dev", "beta", "production"]
    scale_root = args.scale_root.resolve()
    display_root = args.display_root.resolve()

    manifests = {}
    for device in devices:
        spec = contract["devices"][device]
        for channel in channels:
            manifests[(device, channel)] = validate_manifest(
                device,
                channel,
                spec,
                contract,
                args.version,
            )

    if "production" in channels and not args.version:
        expected = production_versions(contract)
        mismatched = {
            device: (manifests[(device, "production")] or {}).get("version")
            for device in devices
            if manifests.get((device, "production"))
            and manifests[(device, "production")].get("version") != expected.get(device)
        }
        if mismatched:
            fail(
                "Production manifests do not match the release contract: "
                + ", ".join(
                    f"{d} found={v} expected={expected.get(d)}" for d, v in mismatched.items()
                )
            )
        else:
            passed("Production versions match the release contract for all selected devices")

    if "beta" in channels and not args.allow_beta_candidate:
        for device in devices:
            spec = contract["devices"][device]
            prod_manifest = manifests.get((device, "production"))
            if prod_manifest is None:
                prod_manifest = validate_manifest(
                    device, "production", spec, contract, None
                )
            validate_beta_mirror(
                device,
                manifests.get((device, "beta")),
                prod_manifest,
                spec,
            )

    if args.source_check:
        source_channel = "dev" if "dev" in channels else channels[0]
        for device in devices:
            validate_source(
                device,
                manifests.get((device, source_channel)),
                contract["devices"][device],
                scale_root,
                display_root,
            )

    if args.require_promotion:
        if "production" not in channels:
            fail("--require-promotion requires --channel production")
        for device in devices:
            spec = contract["devices"][device]
            dev_manifest = manifests.get((device, "dev"))
            if dev_manifest is None:
                dev_manifest = validate_manifest(
                    device, "dev", spec, contract, args.version
                )
            validate_promotion(
                device,
                manifests.get((device, "production")),
                dev_manifest,
                spec,
            )

    if not args.skip_docs:
        validate_changelog(manifests)
        validate_firmware_docs(contract)
        validate_source_docs(scale_root, display_root)

    summary = (
        f"Release check summary: {len(PASSES)} pass, "
        f"{len(WARNINGS)} warning, {len(ERRORS)} failure"
    )
    if ERRORS:
        _status_line("FAIL", summary, _RED)
    else:
        _status_line("PASS", summary, _GREEN)
    return 1 if ERRORS else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        _status_line("FAIL", "Release check interrupted", _RED)
        raise SystemExit(130)
    except Exception as exc:
        _status_line(
            "FAIL",
            f"Release check internal error: {type(exc).__name__}: {exc}",
            _RED,
        )
        raise SystemExit(1)
