"""compress_reports.py: pack a set's reports/ directory into a .tar.gz, leaving out the large data files.

zip_folder() zips a folder to a file you name, for the report UI's downloads, without writing into the set.
"""

import argparse
import os
import tarfile
import zipfile
from pathlib import Path

EXCLUDE_EXT = ('.h5', '.hkl', '.cal', '.uvx')
# A single run's download keeps its cal files and sensitivity results; only the images and data are left out
RUN_EXCLUDE_EXT = ('.h5', '.uvx')


def compress_reports(set_dir, exclude=EXCLUDE_EXT):
    """Write `{set_dir}/reports.tar.gz` holding reports/ minus files ending in `exclude`; return its path."""
    out = os.path.join(set_dir, 'reports.tar.gz')

    def skip(ti):
        return None if ti.name.endswith(tuple(exclude)) else ti

    with tarfile.open(out, 'w:gz') as tar:
        tar.add(os.path.join(set_dir, 'reports'), arcname='reports', filter=skip)
    return out


def zip_folder(src: str | Path, out: str | Path, arc_root: str | Path | None = None,
               exclude: tuple[str, ...] = EXCLUDE_EXT) -> int:
    """Zip every file under `src` not ending in `exclude` to `out`; return how many files it holds.

    Paths in the zip are relative to `arc_root` (default: src's parent), so `<set>/reports/...` unzips into a folder
    named for the set. Links are followed only within src.
    """
    src = Path(src).resolve()
    root = Path(arc_root).resolve() if arc_root else src.parent
    n = 0
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(src.rglob('*')):
            if not f.is_file() or f.name.endswith(tuple(exclude)) or src not in f.resolve().parents:
                continue
            z.write(f, f.relative_to(root).as_posix())
            n += 1
    return n


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('set_dir', help='Set folder that holds reports/, e.g. sweeps/set1615_2026-10-18')
    a = p.parse_args()
    out = compress_reports(a.set_dir)
    print(f'{out}: {os.path.getsize(out) / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
