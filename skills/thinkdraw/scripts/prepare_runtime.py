"""Provision only the pinned x64 wheels and OPSIN libraries, without pip or site hooks."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
from zipfile import ZipFile


SKILL = Path(__file__).resolve().parents[1]
SOURCES = {
    "official": ("https://files.pythonhosted.org/packages/", "https://repo.maven.apache.org/maven2/"),
    "mirror": ("https://mirrors.aliyun.com/pypi/packages/", "https://maven.aliyun.com/repository/central/"),
}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def fetch(cache, base, item):
    """Keep verified downloads for retries. Never execute anything from the cache."""
    name = PurePosixPath(item["path"]).name
    target = cache / name
    if target.is_file() and not target.is_symlink() and digest(target) == item["sha256"]:
        return target
    print(f"ThinkDraw: {name}", file=sys.stderr, flush=True)
    with NamedTemporaryFile(dir=cache, suffix=".part", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        curl = Path(os.environ["SystemRoot"]) / "System32/curl.exe"
        proc = subprocess.run([
            str(curl), "-q", "--fail", "--silent", "--show-error", "--proto", "=https",
            "--connect-timeout", "20", "--max-time", "5400", "--retry", "2",
            "--speed-limit", "1024", "--speed-time", "90",
            "--output", str(temporary), base + item["path"],
        ], stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if proc.returncode:
            raise RuntimeError(f"download failed for {name} (curl {proc.returncode})")
        if digest(temporary) != item["sha256"]:
            raise RuntimeError(f"SHA-256 mismatch for {name}")
        temporary.replace(target)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def unpack_wheel(wheel, root):
    """Map the known wheel layouts into one private, relocatable runtime."""
    python = root / "python"
    site = python / "Lib/site-packages"
    with ZipFile(wheel) as archive:
        for member in archive.infolist():
            parts = PurePosixPath(member.filename).parts
            if member.is_dir() or "tests" in parts or "__pycache__" in parts:
                continue
            if member.filename in {
                "PIL/_avif.cp312-win_amd64.pyd",
                "rdkit/Contrib/NP_Score/publicnp.model.gz",
                "rdkit/Contrib/SA_Score/fpscores.pkl.gz",
            }:
                continue
            if parts[:2] == ("jdk4py", "java-runtime"):
                output = root.joinpath("java", *parts[2:])
            elif parts[0].startswith("msvc_runtime-") and parts[0].endswith(".data"):
                # The embeddable interpreter already supplies the two vcruntime DLLs.
                if len(parts) != 3 or parts[1] != "data" or not parts[-1].endswith(".dll"):
                    continue
                output = python / parts[-1]
            else:
                output = site.joinpath(*parts)
            if not output.resolve().is_relative_to(root):
                raise ValueError("invalid path in wheel")
            output.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, output.open("xb") as destination:
                shutil.copyfileobj(source, destination)


def install(cache, source):
    root = Path(sys.executable).resolve().parents[1]
    if root.parent != cache.parent or not root.name.startswith("stage-"):
        raise ValueError("expected a fresh project-local staging directory")
    lock = json.loads((SKILL / "runtime.lock.json").read_bytes())
    wheels, jars = SOURCES[source]
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(fetch, cache, wheels, item) for item in lock["wheels"]]
        libraries = [pool.submit(fetch, cache, jars, item) for item in lock["jars"]]
        for job in jobs:
            unpack_wheel(job.result(), root)
        (root / "opsin").mkdir()
        for job in libraries:
            jar = job.result()
            shutil.copyfile(jar, root / "opsin" / jar.name)
    (root / "python/python312._pth").write_bytes(b"python312.zip\n.\nLib/site-packages\n")


def probe(java, jar, arial):
    """Exercise both input paths, native extensions and all four formats."""
    sys.path.insert(0, str(SKILL))
    from thinkdraw.identity import resolve_identity, OpsinConfig
    from thinkdraw.layout import generate_layout
    from thinkdraw.formats import render_formats
    request = {"name": "ethanol", "inchi": "InChI=1S/C2H6O/c1-2-3/h3H,2H2,1H3"}
    result = resolve_identity(request, opsin=OpsinConfig(jar=Path(jar), java=Path(java)))
    if result.status != "resolved":
        raise RuntimeError(f"OPSIN or RDKit probe failed: {result.code}")
    drawing = render_formats(result.mol, generate_layout(result.mol).final, Path(arial))
    if set(drawing.files) != {"svg", "png", "mol", "cdxml"}:
        raise RuntimeError("four-format rendering probe failed")


if __name__ == "__main__":
    try:
        if sys.argv[1] == "install":
            install(Path(sys.argv[2]).resolve(), sys.argv[3])
        elif sys.argv[1] == "probe":
            probe(*sys.argv[2:])
        else:
            raise ValueError("invalid runtime command")
    except Exception as exc:
        print(json.dumps({"message": str(exc)}))
        sys.exit(1)
