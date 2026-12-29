"""Build the WWMI release zip of a fork revision and its release body.

The fork's versions are the official WWMI version it is based on plus a revision,
as in 1.2.2.1. The repository keeps the official version in
WuWa-Model-Importer.ini; the packaged copy carries the revision.
"""
import argparse
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = 'WWMI/'
EXTRA_FILES = ('README.md', 'Dependency/')
EMPTY_DIRS = ('Mods/', 'ShaderFixes/')
MAIN_INI = 'WWMI/Core/WWMI/WuWa-Model-Importer.ini'
# The official version as the desktop app reads it: "global $wwmi_version = 1.22" is 1.2.2.
OFFICIAL_VERSION = re.compile(r'^global \$wwmi_version = (\d+)\.(\d)(\d*)[ \t]*\r?$', re.MULTILINE)
VERSION_LINE = re.compile(r'^global \$wwmi_version = [^\r\n]*', re.MULTILINE)
NOTIFICATION_LINE = re.compile(r'^data = "WWMI [^"\r\n]* \(PRESS F12 TO SHOW GUIDE\)"', re.MULTILINE)
REVISION_VERSION = re.compile(r'^(\d+)\.(\d)\.(\d)\.([1-9]\d*)$')
# Fixed entry timestamps make the archive bytes depend only on file contents.
ZIP_DATE = (1980, 1, 1, 0, 0, 0)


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


def tree_files(ref):
    """Return the committed bytes of the packaged files, unaffected by line ending conversion on checkout."""
    listing = git('ls-tree', '-r', '-z', '--format=%(objectname) %(path)', ref, '--', PACKAGE_ROOT, *EXTRA_FILES)
    entries = [line.split(' ', 1) for line in listing.split('\0') if line]
    batch = subprocess.run(['git', 'cat-file', '--batch'], cwd=ROOT, check=True, capture_output=True,
                           input=''.join(f'{oid}\n' for oid, _ in entries).encode()).stdout
    files, offset = {}, 0
    for oid, path in entries:
        header_end = batch.index(b'\n', offset)
        size = int(batch[offset:header_end].split()[2])
        start = header_end + 1
        files[path.removeprefix(PACKAGE_ROOT)] = batch[start:start + size]
        offset = start + size + 1
    return files


parser = argparse.ArgumentParser()
parser.add_argument('--version', required=True, help='Fork version X.Y.Z.N: the official version and a revision')
parser.add_argument('--ref', default='HEAD', help='Commit to package')
parser.add_argument('--notes-file', type=Path, help='UTF-8 release notes placed in the release body')
parser.add_argument('--output-dir', type=Path, default=ROOT / 'build' / 'release')
args = parser.parse_args()

if not REVISION_VERSION.match(args.version):
    raise SystemExit(f'Version {args.version!r} is not X.Y.Z.N with single-digit Y and Z and N of 1 or more')
files = tree_files(args.ref)
ini_name = MAIN_INI.removeprefix(PACKAGE_ROOT)
ini = files[ini_name].decode('utf-8')
base = official_version(ini)
if not args.version.startswith(f'{base}.'):
    raise SystemExit(f'Version {args.version} is not a revision of WWMI {base} in {MAIN_INI}')
files[ini_name] = versioned_main_ini(ini, args.version).encode('utf-8')

out = args.output_dir
out.mkdir(parents=True, exist_ok=True)
archive = out / f'WWMI-PACKAGE-v{args.version}.zip'
with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for name in EMPTY_DIRS:
        entry = zipfile.ZipInfo(name, date_time=ZIP_DATE)
        entry.external_attr = 0o40755 << 16
        zf.writestr(entry, b'')
    for name in sorted(files):
        entry = zipfile.ZipInfo(name, date_time=ZIP_DATE)
        entry.compress_type = zipfile.ZIP_DEFLATED
        entry.external_attr = 0o644 << 16
        zf.writestr(entry, files[name], compresslevel=9)
print(f'{archive} ({len(files)} files)')

notes = args.notes_file.read_text(encoding='utf-8').strip() if args.notes_file else ''
notes = f'{notes}\n' if notes else ''
body = out / f'release-v{args.version}.md'
body.write_text(f'## WWMI {args.version}\n\nBased on WWMI {base}.\n\n{notes}', encoding='utf-8', newline='\n')
print(body)
