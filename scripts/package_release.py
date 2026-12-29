"""Build the WWMI archives, dependency manifest and release body.

The fork's versions are the official WWMI version it is based on plus a revision,
as in 1.2.2.1. The repository keeps the official version in
WuWa-Model-Importer.ini; the packaged copy carries the revision.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = 'WWMI/'
DEPENDENCY_ROOT = 'Dependency/'
EMPTY_DIRS = ('Mods/', 'ShaderFixes/')
MAIN_INI = 'WWMI/Core/WWMI/WuWa-Model-Importer.ini'
# The official version as the desktop app reads it: "global $wwmi_version = 1.22" is 1.2.2.
OFFICIAL_VERSION = re.compile(r'^global \$wwmi_version = (\d+)\.(\d)(\d*)[ \t]*\r?$', re.MULTILINE)
VERSION_LINE = re.compile(r'^global \$wwmi_version = [^\r\n]*', re.MULTILINE)
NOTIFICATION_LINE = re.compile(r'^data = "WWMI [^"\r\n]* \(PRESS F12 TO SHOW GUIDE\)"', re.MULTILINE)
REVISION_VERSION = re.compile(r'^(\d+)\.(\d)\.(\d)\.([1-9]\d*)$')
# ZIP timestamps and the creator OS otherwise vary between build hosts.
ZIP_DATE = (1980, 1, 1, 0, 0, 0)
ZIP_UNIX = 3


def git(*args, text=True):
    return subprocess.run(['git', *args], cwd=ROOT, check=True, capture_output=True, text=text).stdout


def official_version(ini):
    match = OFFICIAL_VERSION.search(ini)
    if not match:
        raise SystemExit(f'{MAIN_INI} has no global $wwmi_version line')
    return f'{match[1]}.{match[2]}.{match[3] or "0"}'


def versioned_main_ini(ini, version):
    """Return the packaged ini for a fork revision.

    Mods compare $wwmi_version with the version they require as a float, so the
    revision digits follow the official ones: revision 1 of 1.2.2 is 1.221.
    """
    major, minor, patch, revision = REVISION_VERSION.match(version).groups()
    for pattern, replacement in ((VERSION_LINE, f'global $wwmi_version = {major}.{minor}{patch}{revision}'),
                                 (NOTIFICATION_LINE, f'data = "WWMI {version} (PRESS F12 TO SHOW GUIDE)"')):
        ini, count = pattern.subn(replacement, ini)
        if count != 1:
            raise SystemExit(f'{MAIN_INI} must contain exactly one line matching {pattern.pattern!r}, found {count}')
    return ini


def tree_files(ref, root, *extras):
    """Return the committed bytes of the packaged files, unaffected by line ending conversion on checkout."""
    listing = git('ls-tree', '-r', '-z', '--format=%(objectname) %(path)', ref, '--', root, *extras)
    entries = [line.split(' ', 1) for line in listing.split('\0') if line]
    batch = subprocess.run(['git', 'cat-file', '--batch'], cwd=ROOT, check=True, capture_output=True,
                           input=''.join(f'{oid}\n' for oid, _ in entries).encode()).stdout
    files, offset = {}, 0
    for oid, path in entries:
        header_end = batch.index(b'\n', offset)
        size = int(batch[offset:header_end].split()[2])
        start = header_end + 1
        files[path.removeprefix(root)] = batch[start:start + size]
        offset = start + size + 1
    return files


def validate_packages(packages, files):
    folders = {path.partition('/')[0] for path in files}
    if not isinstance(packages, list) or not packages or any('/' not in path for path in files):
        raise SystemExit('Expected Dependency/packages.json and one folder per package')
    ids = set()
    for package in packages:
        if not isinstance(package, dict) or package.keys() != {'id', 'name', 'apis'}:
            raise SystemExit('Each dependency must declare id, name and apis')
        key, name, apis = package['id'], package['name'], package['apis']
        if not isinstance(key, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', key) or key in ids:
            raise SystemExit(f'Invalid or duplicate dependency id: {key!r}')
        if not isinstance(name, str) or name not in folders:
            raise SystemExit(f'Missing or duplicate dependency folder: {name!r}')
        if (not isinstance(apis, list) or not apis or any(api not in ('dx11', 'dx12', 'vulkan') for api in apis)
                or len(set(apis)) != len(apis)):
            raise SystemExit(f'Invalid graphics APIs for {name}')
        ids.add(key)
        folders.remove(name)
    if folders:
        raise SystemExit(f'Undeclared dependency folders: {sorted(folders)}')


def write_archive(path, files, empty_dirs=()):
    with zipfile.ZipFile(path, 'w') as zf:
        for name in (*empty_dirs, *sorted(files)):
            entry = zipfile.ZipInfo(name, date_time=ZIP_DATE)
            entry.create_system = ZIP_UNIX
            if entry.is_dir():
                entry.external_attr = 0o40755 << 16
                zf.writestr(entry, b'')
            else:
                entry.external_attr = 0o644 << 16
                zf.writestr(entry, files[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    print(f'{path} ({len(files)} files)')


parser = argparse.ArgumentParser()
parser.add_argument('--version', required=True, help='Fork version X.Y.Z.N: the official version and a revision')
parser.add_argument('--ref', default='HEAD', help='Commit to package')
parser.add_argument('--notes-file', type=Path, help='UTF-8 release notes placed in the release body')
parser.add_argument('--output-dir', type=Path, default=ROOT / 'build' / 'release')
args = parser.parse_args()

if not REVISION_VERSION.match(args.version):
    raise SystemExit(f'Version {args.version!r} is not X.Y.Z.N with single-digit Y and Z and N of 1 or more')
dependencies = tree_files(args.ref, DEPENDENCY_ROOT)
deps_version = dependencies.pop('VERSION', b'').decode('ascii').strip()
if not re.fullmatch(r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}', deps_version):
    raise SystemExit(f'{DEPENDENCY_ROOT}VERSION must contain a version in X.Y.Z format at {args.ref}')
packages = json.loads(dependencies.pop('packages.json', b'[]'))
validate_packages(packages, dependencies)

files = tree_files(args.ref, PACKAGE_ROOT, 'README.md')
ini_name = MAIN_INI.removeprefix(PACKAGE_ROOT)
ini = files[ini_name].decode('utf-8')
base = official_version(ini)
if not args.version.startswith(f'{base}.'):
    raise SystemExit(f'Version {args.version} is not a revision of WWMI {base} in {MAIN_INI}')
files[ini_name] = versioned_main_ini(ini, args.version).encode('utf-8')

out = args.output_dir
out.mkdir(parents=True, exist_ok=True)
deps_archive = out / f'WWMI-DEPS-v{deps_version}.zip'
write_archive(out / f'WWMI-PACKAGE-v{args.version}.zip', files, EMPTY_DIRS)
write_archive(deps_archive, dependencies)
manifest = {
    'schema': 1,
    'component': 'deps:WWMI',
    'source': 'myparsleycat',
    'version': deps_version,
    'asset': deps_archive.name,
    'packages': packages,
}
(out / 'dependencies.json').write_bytes((json.dumps(manifest, indent=2) + '\n').encode('utf-8'))

notes = args.notes_file.read_text(encoding='utf-8').strip() if args.notes_file else ''
notes = f'{notes}\n' if notes else ''
body = out / f'release-v{args.version}.md'
body.write_text(f'## WWMI {args.version}\n\nBased on WWMI {base}.\n\n'
                f'Optional mod dependencies are available in `{deps_archive.name}`. '
                'See `dependencies.json` for packages and supported APIs. Copy the required folders into `Mods`.\n\n'
                f'{notes}', encoding='utf-8', newline='\n')
print(body)
