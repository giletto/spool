"""Package only the application modules and the pinned, unmodified Python runtime."""

import hashlib
import tarfile
from io import BytesIO
from pathlib import Path
from shutil import copyfile
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

DEMO = Path(__file__).resolve().parent
ROOT = DEMO.parent
SITE = ROOT / "dist" / "site"
VERSION = "314.0.8"
RUNTIME_FILES = (
    "pyodide.mjs",
    "pyodide.asm.mjs",
    "pyodide.asm.wasm",
    "pyodide-lock.json",
    "python_stdlib.zip",
)


def fetch(url: str, digest: str) -> bytes:
    """Use the cache only when it matches the same digest as a new download."""
    cache = ROOT / "build" / digest
    if cache.is_file() and hashlib.sha256(data := cache.read_bytes()).hexdigest() == digest:
        return data
    with urlopen(url, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Unexpected content at {url}")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    return data


def build_runtime(files: list[str]) -> None:
    runtime = SITE / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    archive = fetch(
        f"https://registry.npmjs.org/pyodide/-/pyodide-{VERSION}.tgz",
        "9a52704e0ae5b07aaacb8e4fed9f1658e8024694a078695ea45ac79dee4cefcb",
    )
    with tarfile.open(fileobj=BytesIO(archive), mode="r:gz") as package:
        for name in RUNTIME_FILES:
            member = package.extractfile(f"package/{name}")
            if member is None:
                raise ValueError(f"Missing runtime file {name}")
            (runtime / name).write_bytes(member.read())
    (runtime / "Pyodide-LICENSE.txt").write_bytes(
        fetch(
            f"https://raw.githubusercontent.com/pyodide/pyodide/{VERSION}/LICENSE",
            "1f256ecad192880510e84ad60474eab7589218784b9a50bc7ceee34c2b91f1d5",
        )
    )
    (runtime / "CPython-LICENSE.txt").write_bytes(
        fetch(
            "https://raw.githubusercontent.com/python/cpython/v3.14.2/LICENSE",
            "b0e25a78cffb43f4d92de8b61ccfa1f1f98ecbc22330b54b5251e7b6ba010231",
        )
    )
    for name in ("bridge.js", "worker.js", "runtime.html"):
        copyfile(DEMO / name, SITE / name)
    with ZipFile(SITE / "app.zip", "w", compression=ZIP_DEFLATED) as bundle:
        for name in files:
            bundle.writestr(ZipInfo(name), (ROOT / name).read_bytes(), ZIP_DEFLATED)
        bundle.writestr(ZipInfo("entry.py"), (DEMO / "entry.py").read_bytes(), ZIP_DEFLATED)
