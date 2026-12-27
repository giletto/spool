"""Build a single-file CLI that still serves the bundled dashboard and its font."""

import shutil
import tempfile
import zipapp
from pathlib import Path


def build():
    root = Path(__file__).resolve().parents[1]
    target = root / "dist" / "spool.pyz"
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        package = Path(folder) / "spool"
        package.mkdir()
        (package / "static").mkdir()
        for pattern in (
            "*.py",
            "static/*.js",
            "static/*.css",
            "static/*.html",
            "static/*.txt",
            "static/*.woff2",
        ):
            for source in (root / "spool").glob(pattern):
                shutil.copyfile(source, package / source.relative_to(root / "spool"))
        zipapp.create_archive(folder, target, main="spool.__main__:main", compressed=True)
    print(target)


if __name__ == "__main__":
    build()
