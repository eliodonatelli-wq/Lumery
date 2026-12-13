"""Build the side-by-side Astro Suite RC12 package using a private import namespace."""
import argparse
import ast
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
from io import BytesIO

from build_release import SOURCE, PACKAGES


def zip_bytes(entries):
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        for name, data in sorted(entries.items()):
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    return stream.getvalue()


NAMESPACE = 'lumerys_rc12'
LABEL = 'Lumerys RC12'
VERSION = '0.11.0-rc12'
LIBRARY = '_lumerys_rc12_lib.zip'
ABSOLUTE = re.compile(r'^(\s*from )(' + '|'.join(PACKAGES) + r')(?=[. ])', re.MULTILINE)


def private_imports(text):
    return ABSOLUTE.sub(r'\1' + NAMESPACE + r'.\2', text)


def build(destination):
    entries = {f'{NAMESPACE}/__init__.py': b''}
    for package in PACKAGES:
        for path in sorted((SOURCE / package).rglob('*.py')):
            text = private_imports(path.read_text())
            if path.relative_to(SOURCE).as_posix() == 'lumerys_core/__init__.py':
                text = f'__version__ = {VERSION!r}\n'
            ast.parse(text, filename=str(path))
            entries[f'{NAMESPACE}/{path.relative_to(SOURCE).as_posix()}'] = text.encode()
    library = zip_bytes(entries)
    astro = private_imports((SOURCE / 'Lumerys_AstroSuite.py').read_text())
    astro = astro.replace("SCRIPT_NAME = 'Lumerys'", f"SCRIPT_NAME = {LABEL!r}")
    astro = re.sub(r"^SCRIPT_VERSION = .+$", f"SCRIPT_VERSION = {VERSION!r}", astro, flags=re.MULTILINE)
    astro = astro.replace("str(folder if (folder / 'lumerys_core').is_dir() else folder / '_lumerys_shared_lib.zip')",
                         f"str(folder / {LIBRARY!r})")
    start = astro.index('    # Each completed development session')
    end = astro.index('    host = None', start)
    astro = astro[:start] + astro[end:]
    ast.parse(astro)
    readme = (
        f'{LABEL} {VERSION}\n\n'
        'Astro Suite: place the entire lumerys_rc12 folder beside existing '
        'script folders. Reload scripts and open Environments > Lumerys RC12.\n'
        'Node category colors are visual only. Legacy standalone nodes remain hidden from the add menus.\n'
    ).encode()
    builds = {
        'Lumerys_0.11.0-rc12_AstroSuite.zip': zip_bytes({
            'lumerys_rc12/Lumerys_RC12.py': astro.encode(),
            f'lumerys_rc12/{LIBRARY}': library,
            'lumerys_rc12/README.txt': readme,
        }),
    }
    destination.mkdir(parents=True, exist_ok=False)
    for name, data in builds.items():
        path = destination / name
        path.write_bytes(data)
        with ZipFile(path) as archive:
            assert archive.testzip() is None
    (destination / 'manifest.json').write_text(json.dumps({
        'version': VERSION,
        'library_sha256': hashlib.sha256(library).hexdigest(),
        'packages': {name: hashlib.sha256(data).hexdigest() for name, data in builds.items()},
    }, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    build(parser.parse_args().destination)
