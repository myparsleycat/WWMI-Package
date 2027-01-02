"""Exercise WWMI Core with the XXMI shader-scope WARP harness on Windows.

Build tools/harness/shader-scope/build.bat in the XXMI-Libs fork, then run
python -B tests/check_core.py <shader-scope/bin/harness.exe> <d3d11.dll> <Dependencies>
"""
import argparse
import configparser
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
EXPECTED = dict(calls=1, first=129, last=1, single_count=24, repeat_count=24, single_offset=0,
                blend_w2=77, skeleton_w2=88, empty_bone=99, active_bone=14)


def inputs(root):
    cb = bytearray(66 * 16)
    struct.pack_into('<f', cb, 32 * 16, 1)
    struct.pack_into('<5f', cb, 64 * 16, 1, 1, 1, 1, 1)
    (root / 'original.buf').write_bytes(cb)

    # Only the last entry of the second batch contributes to vertex 1.
    (root / 'table.buf').write_bytes(struct.pack('<256I', 0, *([33] * 127), 0, *([130] * 127)))
    (root / 'indices.buf').write_bytes(bytes(162 * 4) + struct.pack('<I', 1))
    (root / 'offsets.buf').write_bytes(struct.pack('<f', 1) * 6 * 163)

    # Bone 1 follows a valid bone. Bone 3 has only its last row populated.
    bones = bytearray(768 * 16)
    struct.pack_into('<f', bones, 2 * 16, 1)
    struct.pack_into('<f', bones, 11 * 16, 7)
    (root / 'bones.buf').write_bytes(bones)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('harness', type=Path)
    parser.add_argument('dll', type=Path)
    parser.add_argument('dependencies', type=Path)
    args = parser.parse_args()
    harness = args.harness.resolve()
    with tempfile.TemporaryDirectory() as temp:
        shaders = Path(temp) / 'shaders'
        shaders.mkdir()
        subprocess.run([harness, 'compile', shaders], cwd=shaders, check=True, timeout=60)
        failures = []
        for api in ('dx11', 'dx12-warm'):
            root = Path(temp) / api
            shutil.copytree(HERE.parent / 'WWMI/Core/WWMI', root / 'Core/WWMI')
            shutil.copyfile(args.dll, root / 'd3d11.dll')
            for name in ('d3dcompiler_47.dll', 'dxcompiler.dll', 'dxil.dll', 'SPIRV-Tools-shared.dll'):
                shutil.copyfile(args.dependencies / name, root / name)
            shutil.copyfile(HERE / 'core.ini', root / 'test.ini')
            inputs(root)
            (root / 'd3dx.ini').write_text(rf"""[Loader]
target = {harness.name}
[System]
skip_early_includes_load = false
settings_auto_save_interval = 0
[Include]
include = Core\WWMI\WuWa-Model-Importer.ini
include = test.ini
user_config = d3dx_user.ini
[Rendering]
extended_rendering = true
ini_params = 120
shader_regex_background = 0
[Hunting]
hunting = 0
""", encoding='utf-8')
            subprocess.run([harness, api, root / 'd3d11.dll', shaders], cwd=root, check=True, timeout=60)
            saved = configparser.ConfigParser()
            saved.read(root / 'd3dx_user.ini', encoding='utf-8-sig')
            for key, expected in EXPECTED.items():
                actual = saved.getfloat('Constants', rf'$\coretest\{key}')
                if actual != expected:
                    failures.append(f'{api} {key}: expected {expected}, got {actual}')
        if failures:
            raise SystemExit('\n'.join(failures))
        print('WWMI Core passed on D3D11 and D3D12')


if __name__ == '__main__':
    main()
