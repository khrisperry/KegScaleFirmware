#!/usr/bin/env python3
"""Prepare selected OTA artifacts from clean, locally validated source checkouts.

Does not commit, push, tag, or delete older images. This helper prepares signed
Dev artifacts only. Production must be promoted from the exact signed Dev binary
with promote_dev_to_production.py; Production is never rebuilt here. Use
--device to limit the publication scope, for example:

  python tools/prepare_release.py --version V1.3.12 --device scale --channel dev

For a single-device build whose repository has advanced only in unrelated
subprojects after hardware validation, pin the manifest to the validated source
checkpoint with --source-commit.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

from ota_signing import sign_manifest
import changelog

ROOT = Path(__file__).resolve().parents[1]


def git(repo, *args):
    return subprocess.check_output(
        ['git', '-C', str(repo), *args], text=True
    ).strip()


def source_paths(selected_devices):
    # TouchPour is a separate ESP-IDF project with no touchscreen build inputs.
    # Keep every root/shared/touchscreen path protected; ignore only TouchPour.
    return ['.', ':(exclude)touchpour'] if set(selected_devices) == {'touchscreen'} else ['.']


def image_identity(data):
    if len(data) < 112 or data[0] != 0xE9:
        raise SystemExit('Not an ESP-IDF application image')
    chip = struct.unpack_from('<H', data, 12)[0]
    if struct.unpack_from('<I', data, 32)[0] != 0xABCD5432:
        raise SystemExit('Missing ESP-IDF app descriptor')
    version = data[48:80].split(b'\0')[0].decode()
    app = data[80:112].split(b'\0')[0].decode()
    return chip, version, app


def device_specs(scale, display, c3_build=None):
    return {
        'scale': {
            'family': 'firmware',
            'target': 'esp32s3',
            'repo': scale,
            'build': scale / 'build',
            'app': 'keg_scale_esp',
            'chip': 9,
        },
        # Older ESP32-C3 scales: same source, built with IDF_TARGET=esp32c3 and
        # its own sdkconfig into --c3-build-dir.
        'scale-c3': {
            'family': 'firmware',
            'target': 'esp32c3',
            'repo': scale,
            'build': c3_build or scale / 'build_c3',
            'app': 'keg_scale_esp',
            'chip': 5,
        },
        'display': {
            'family': 'display',
            'target': 'esp32',
            'repo': display,
            'build': display / 'build',
            'app': 'keg_scale_display',
            'chip': 0,
        },
        'touchscreen': {
            'family': 'touchscreen',
            'target': 'esp32s3',
            'repo': display,
            'build': display / 'touchscreen' / 'build',
            'app': 'keg_scale_touchscreen',
            'chip': 9,
        },
    }


def resolve_signing_key_dir(explicit):
    if explicit is not None:
        return explicit.resolve()
    env = os.environ.get('KEGSCALE_OTA_KEY_DIR')
    if env:
        return Path(env).expanduser().resolve()
    default = Path.home() / '.kegscale' / 'ota-keys'
    return default if default.exists() else None


def prepare(
    version,
    scale,
    display,
    selected_devices,
    channels,
    source_commit=None,
    signing_key_dir=None,
    require_signatures=False,
    c3_build=None,
):
    specs = device_specs(scale, display, c3_build)
    signing_key_dir = resolve_signing_key_dir(signing_key_dir)

    if any(channel != 'dev' for channel in channels):
        raise SystemExit(
            'Direct Production preparation is disabled. Prepare and validate Dev, '
            'then use tools/promote_dev_to_production.py to promote the exact '
            'signed Dev binary without rebuilding.'
        )

    if signing_key_dir is None:
        raise SystemExit(
            'OTA manifest signing is mandatory. No signing key directory was found.\n'
            'Use --signing-key-dir or set KEGSCALE_OTA_KEY_DIR.'
        )

    for channel in channels:
        private_key = signing_key_dir / f'ota-{channel}-private.pem'
        public_key = ROOT / 'keys' / f'ota-{channel}-public-key.json'
        if not private_key.exists():
            raise SystemExit(f'Missing {channel} private signing key: {private_key}')
        if not public_key.exists():
            raise SystemExit(f'Missing committed {channel} public key metadata: {public_key}')

    repos = {specs[name]['repo'] for name in selected_devices}
    for repo in repos:
        devices_in_repo = [name for name in selected_devices if specs[name]['repo'] == repo]
        dirty = git(repo, 'status', '--porcelain', '--', *source_paths(devices_in_repo))
        if dirty:
            raise SystemExit(f'Selected source/build inputs must be clean: {repo}\n{dirty}')

    prepared = []

    # Validate every selected image before changing any manifest or artifact.
    for name in selected_devices:
        spec = specs[name]
        image_path = spec['build'] / (spec['app'] + '.bin')
        if not image_path.exists():
            raise SystemExit(
                f'Missing local build for {name}: {image_path}\n'
                'Build the selected device locally before preparing OTA.'
            )

        data = image_path.read_bytes()
        chip, actual_version, actual_app = image_identity(data)

        if chip != spec['chip']:
            raise SystemExit(
                f'Unexpected image target for {name}: chip={chip} '
                f'expected={spec["chip"]}'
            )
        if actual_version != version or actual_app != spec['app']:
            raise SystemExit(
                f'Image identity mismatch for {name}: '
                f'version={actual_version}, app={actual_app}; '
                f'expected version={version}, app={spec["app"]}'
            )

        repo = spec['repo']
        commit = git(repo, 'rev-parse', 'HEAD')
        if source_commit:
            if len(selected_devices) != 1:
                raise SystemExit(
                    '--source-commit is only valid when exactly one --device is selected'
                )
            commit = git(repo, 'rev-parse', source_commit + '^{commit}')
            try:
                subprocess.check_call(
                    ['git', '-C', str(repo), 'merge-base', '--is-ancestor',
                     commit, 'HEAD'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except subprocess.CalledProcessError:
                raise SystemExit(
                    f'Source commit {commit} is not an ancestor of current HEAD in {repo}'
                )
        template_path = (
            ROOT / spec['family'] / 'dev' / spec['target'] / 'manifest.json'
        )
        if not template_path.exists() and name == 'scale-c3':
            # First C3 publish: the S3 scale manifest has the same fields.
            template_path = ROOT / 'firmware' / 'dev' / 'esp32s3' / 'manifest.json'
        template = json.loads(template_path.read_text())
        prepared.append((name, spec, data, commit, template))

    inventory = []
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    for name, spec, data, commit, template in prepared:
        for channel in channels:
            directory = ROOT / spec['family'] / channel / spec['target']
            directory.mkdir(parents=True, exist_ok=True)
            filename = f'{spec["app"]}-{commit[:12]}.bin'
            artifact = directory / filename

            if artifact.exists() and artifact.read_bytes() != data:
                raise SystemExit(
                    'Refusing to replace a different commit-named image: '
                    f'{artifact}'
                )

            artifact.write_bytes(data)
            manifest = dict(
                template,
                version=version,
                commit=commit,
                branch='main' if channel == 'production' else 'dev',
                channel=channel,
                target=spec['target'],
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                published_at=stamp,
                url=(
                    'https://raw.githubusercontent.com/'
                    'khrisperry/KegScaleFirmware/main/'
                    + artifact.relative_to(ROOT).as_posix()
                ),
            )
            manifest_path = directory / 'manifest.json'
            manifest_path.write_bytes(
                (json.dumps(manifest, indent=2) + '\n').encode('utf-8')
            )

            signature_path = directory / 'manifest.sig'
            signature = sign_manifest(
                manifest_path,
                channel,
                signing_key_dir / f'ota-{channel}-private.pem',
                ROOT / 'keys' / f'ota-{channel}-public-key.json',
                signature_path,
            )
            signature_key_id = signature['key_id']

            inventory.append(
                dict(
                    device=spec['family'],
                    channel=channel,
                    signed=signature_key_id is not None,
                    signature_key_id=signature_key_id,
                    **{
                        key: manifest[key]
                        for key in [
                            'version',
                            'commit',
                            'size',
                            'sha256',
                            'url',
                        ]
                    },
                )
            )

    scope = '-'.join(selected_devices)
    channel_scope = '-'.join(channels)
    report = (
        ROOT / 'docs' / 'releases'
        / f'{version}-{scope}-{channel_scope}-artifacts.json'
    )
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps(inventory, indent=2) + '\n',
        newline='\n',
    )

    print(json.dumps(inventory, indent=2))
    print(f'Artifact inventory: {report}')

    check_cmd = [
        sys.executable,
        str(ROOT / 'tools' / 'release_check.py'),
        '--channel', 'dev',
        '--version', version,
        '--source-check',
        '--skip-docs',
        '--scale-root', str(scale),
        '--display-root', str(display),
    ]
    for name in selected_devices:
        check_cmd.extend(['--device', name])
    subprocess.check_call(check_cmd)
    print('Release metadata/signature/source check: PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    parser.add_argument(
        '--scale-root',
        type=Path,
        default=ROOT.parent / 'KegScaleESP',
    )
    parser.add_argument(
        '--display-root',
        type=Path,
        default=ROOT.parent / 'KegScaleESPDisplay',
    )
    parser.add_argument(
        '--device',
        action='append',
        choices=['scale', 'scale-c3', 'display', 'touchscreen'],
        dest='devices',
        help='Device to prepare. Repeat to select multiple. Default: all.',
    )
    parser.add_argument(
        '--channel',
        action='append',
        choices=['dev', 'production'],
        dest='channels',
        help=(
            'Channel to prepare. Only dev is accepted; production is retained '
            'as a parser choice so old commands fail with an explicit promotion message.'
        ),
    )
    parser.add_argument(
        '--source-commit',
        help=(
            'Pin a single-device artifact to a validated source commit. '
            'The commit must be an ancestor of the current checkout HEAD.'
        ),
    )
    parser.add_argument(
        '--signing-key-dir',
        type=Path,
        help=(
            'Directory containing ota-dev-private.pem and/or '
            'ota-production-private.pem. Defaults to KEGSCALE_OTA_KEY_DIR '
            'or ~/.kegscale/ota-keys when present.'
        ),
    )
    parser.add_argument(
        '--require-signatures',
        action='store_true',
        help='Compatibility flag; signatures are now always required.',
    )
    parser.add_argument(
        '--c3-build-dir',
        type=Path,
        help='Build directory of the ESP32-C3 scale image (scale-c3). Default: <scale-root>/build_c3.',
    )
    args = parser.parse_args()

    # Every published version needs plain-words release notes (shown on
    # kegscale.daktech.us/changelog, in the app and on the scale's web page).
    _notes = changelog.load()
    for _device in args.devices or ['scale', 'display', 'touchscreen']:
        if changelog.find(_notes, _device, args.version) is None:
            raise SystemExit(
                f'docs/changelog.json has no entry for '
                f'{changelog.notes_device(_device)} {args.version}: add release notes first '
                '(python tools/changelog.py check)'
            )

    prepare(
        args.version,
        args.scale_root.resolve(),
        args.display_root.resolve(),
        args.devices or ['scale', 'display', 'touchscreen'],
        args.channels or ['dev'],
        args.source_commit,
        args.signing_key_dir,
        args.require_signatures,
        args.c3_build_dir.resolve() if args.c3_build_dir else None,
    )
