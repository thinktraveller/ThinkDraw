"""Build a local Windows x64 ThinkDraw archive from verified installed inputs."""

from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
from importlib import metadata
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
SKILL_FILES = ("SKILL.md", "agents/openai.yaml", "run.ps1", "run.py", "runtime.lock.json",
               "scripts/runtime.ps1", "scripts/prepare_runtime.py", "thinkdraw/cdxml.py",
               "thinkdraw/formats.py", "thinkdraw/identity.py", "thinkdraw/layout.py",
               "thinkdraw/orientation.py", "thinkdraw/palette.py")
RUNTIME_ORIGIN = "8e85fdb775447729248b7e048c403fdbee44f206fff8aba96d19468e16348593"
OPSIN_VERSION = "2.10.0"
OPSIN_JAR = f"opsin-cli-{OPSIN_VERSION}-jar-with-dependencies.jar"
OPSIN_SHA256 = "300f6635384eb0971c5c9814cadd8de7f68c12d8e646650e1253a4056d8caf45"
PYTHON_VERSION = "3.12.16"
WHEELS = {
    "numpy": ("2.5.5", {"numpy", "numpy.libs"}),
    "pillow": ("13.0.0", {"PIL"}),
    "rdkit": ("2026.9.3", {"rdkit", "rdkit.libs"}),
}
PYTHON_BINARIES = ("python.exe", "python3.dll", "python312.dll", "LICENSE_PYTHON.txt")
PYTHON_EXTENSIONS = (
    "_bz2", "_ctypes", "_decimal", "_elementtree", "_hashlib", "_lzma", "_queue",
    "_socket", "pyexpat", "select", "unicodedata",
)
NATIVE_LIBRARIES = (
    "zlib.dll", "Library/bin/libbz2.dll", "Library/bin/libexpat.dll", "Library/bin/ffi.dll",
    "Library/bin/libcrypto-3-x64.dll", "Library/bin/liblzma.dll", "concrt140.dll", "msvcp140.dll",
    "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll",
)
STDLIB_EXCLUDE = ("site-packages", "test", "idlelib", "tkinter", "ensurepip", "turtledemo")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def copy_file(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def conda_components(root: Path, prefix: Path, copied: dict[str, str]) -> list[dict]:
    remaining = set(copied)
    components = []
    for record in sorted((prefix / "conda-meta").glob("*.json")):
        package = json.loads(record.read_text(encoding="utf-8"))
        owned = remaining.intersection(package["files"])
        if not owned:
            continue
        remaining.difference_update(owned)
        name = package["name"]
        source = Path(package["link"]["source"]) / "info/licenses"
        destination = root / "licenses/conda" / name
        notices = []
        for license_file in sorted(source.rglob("*")):
            if license_file.is_file():
                target = destination / license_file.relative_to(source)
                copy_file(license_file, target)
                notices.append(target.relative_to(root).as_posix())
        components.append({
            "name": name,
            "version": package["version"],
            "source": f"https://repo.anaconda.com/pkgs/main/win-64/{package['fn']}",
            "source_archive_sha256": package.get("sha256"),
            "license": package.get("license"),
            "notices": notices,
            "included_binaries": sorted(copied[path] for path in owned),
        })
    if remaining:
        raise ValueError(f"Could not identify installed package ownership: {sorted(remaining)}")
    return components


def copy_python(root: Path, prefix: Path) -> list[dict]:
    destination = root / "runtime/python"
    libraries = {path: Path(path).name for path in NATIVE_LIBRARIES}
    paths = {name: name for name in PYTHON_BINARIES}
    paths.update({f"DLLs/{name}.pyd": f"DLLs/{name}.pyd" for name in PYTHON_EXTENSIONS})
    paths.update(libraries)
    for path, target in paths.items():
        copy_file(prefix / path, destination / target)
    shutil.copytree(prefix / "Lib", destination / "Lib", ignore=shutil.ignore_patterns(
        *STDLIB_EXCLUDE, "__pycache__", "*.pyc",
    ))
    components = conda_components(root, prefix, {path: f"runtime/python/{target}" for path, target in paths.items()})
    for component in components:
        if component["name"] == "python":
            component["stdlib"] = "runtime/python/Lib"
    for name, (version, trees) in WHEELS.items():
        distribution = metadata.distribution(name)
        if distribution.version != version:
            raise ValueError(f"Expected {name} {version}, found {distribution.version}")
        site = prefix / "Lib/site-packages"
        info = f"{name}-{version}.dist-info"
        for entry in distribution.files or ():
            if entry.parts[0] not in trees | {info}:
                continue
            if "__pycache__" in entry.parts or "tests" in entry.parts or entry.suffix == ".pyc":
                continue
            source = distribution.locate_file(entry)
            if source.resolve() != (site / entry).resolve():
                raise ValueError(f"Installed wheel is outside the verified environment: {name}")
            copy_file(source, destination / "Lib/site-packages" / entry)
        components.append({
            "name": name,
            "version": version,
            "source": f"https://pypi.org/project/{name}/{version}/",
            "installed_wheel_metadata": f"runtime/python/Lib/site-packages/{info}",
            "runtime_paths": [f"runtime/python/Lib/site-packages/{path}" for path in sorted(trees)],
            "license": distribution.metadata.get("License-Expression") or distribution.metadata.get("License"),
            "notices": f"runtime/python/Lib/site-packages/{info}/licenses",
        })
    return components


def copy_opsin(root: Path, prefix: Path) -> tuple[Path, dict]:
    source = prefix / "share/opsin" / OPSIN_JAR
    if digest(source) != OPSIN_SHA256:
        raise ValueError("The installed OPSIN JAR did not match the recorded SHA-256")
    jar = root / "runtime/opsin" / OPSIN_JAR
    copy_file(source, jar)
    with ZipFile(jar) as archive:
        notices = [name for name in archive.namelist()
                   if name.startswith("META-INF/") and Path(name).name.startswith(("LICENSE", "NOTICE"))]
    return jar, {
        "name": "OPSIN CLI",
        "version": OPSIN_VERSION,
        "source": f"https://github.com/dan2097/opsin/releases/tag/opsin-{OPSIN_VERSION}",
        "license": "MIT for OPSIN; dependency notices in the original JAR",
        "jar": jar.relative_to(root).as_posix(),
        "jar_sha256": OPSIN_SHA256,
        "notices_in_jar": notices,
    }


def link_java(root: Path, jdk: Path, jar: Path) -> dict:
    release = dict(line.split("=", 1) for line in (jdk / "release").read_text(encoding="utf-8").splitlines())
    if release.get("JAVA_VERSION", "").strip('"').split(".", 1)[0] != "17":
        raise ValueError("A trusted Windows x64 JDK 17 installation is required")
    dependencies = subprocess.check_output([
        jdk / "bin/jdeps.exe", "--multi-release", "17", "--ignore-missing-deps", "--print-module-deps", jar,
    ], text=True).strip().splitlines()[-1]
    image = root / "runtime/java"
    subprocess.run([
        jdk / "bin/jlink.exe", "--module-path", jdk / "jmods", "--add-modules", dependencies,
        "--strip-debug", "--no-man-pages", "--no-header-files", "--compress=2", "--output", image,
    ], check=True)
    return {
        "name": "OpenJDK runtime image",
        "version": release.get("JAVA_RUNTIME_VERSION", release["JAVA_VERSION"]).strip('"'),
        "source": release.get("IMPLEMENTOR", "OpenJDK").strip('"') + " installed JDK 17, linked with jlink",
        "source_release_sha256": digest(jdk / "release"),
        "license": "GPL-2.0 with Classpath Exception for OpenJDK; module notices and bundled native binaries may have additional terms",
        "modules_requested": dependencies.split(","),
        "runtime": "runtime/java",
        "notices": "runtime/java/legal",
    }


def build_lightweight(output: Path) -> str:
    """Only package the entry point, pinned dependency lock and drawing engine."""
    output = output.resolve()
    sidecar = output.with_name(output.name + ".sha256")
    if output.exists() or sidecar.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".thinkdraw-build-", dir=output.parent) as scratch:
        target = Path(scratch) / "thinkdraw.zip"
        with ZipFile(target, "x") as archive:
            for name in SKILL_FILES:
                data = (ROOT / "skills/thinkdraw" / name).read_bytes().replace(b"\r\n", b"\n")
                item = ZipInfo("thinkdraw/" + name, date_time=(2026, 1, 1, 0, 0, 0))
                item.create_system = 0
                archive.writestr(item, data, compress_type=ZIP_DEFLATED, compresslevel=9)
        fingerprint = digest(target)
        target.rename(output)
        with sidecar.open("x", encoding="utf-8") as stream:
            stream.write(f"{fingerprint}  {output.name}\n")
    return fingerprint


def refresh_archive(output: Path, runtime_zip: Path) -> str:
    """Rebuild the skill from the checkout plus only the pinned runtime and notices."""
    if digest(runtime_zip) != RUNTIME_ORIGIN:
        raise ValueError("runtime source must be the verified local Windows x64 package")
    output = output.resolve()
    sidecar = output.with_name(output.name + ".sha256")
    if output.exists() or sidecar.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".thinkdraw-build-", dir=output.parent) as scratch:
        target = Path(scratch) / "thinkdraw.zip"
        with ZipFile(runtime_zip) as source, ZipFile(target, "x", ZIP_DEFLATED, compresslevel=3) as archive:
            manifest = json.loads(source.read("thinkdraw/bundle-manifest.json"))
            expected = manifest["files_sha256"]
            hashes = {}

            def write(name, data):
                item = ZipInfo("thinkdraw/" + name, date_time=(2026, 1, 1, 0, 0, 0))
                item.create_system = 0
                archive.writestr(item, data, compress_type=ZIP_DEFLATED, compresslevel=3)

            for name, known in sorted(expected.items()):
                if name.startswith(("runtime/", "licenses/")):
                    data = source.read("thinkdraw/" + name)
                    if sha256(data).hexdigest() != known:
                        raise ValueError("runtime manifest mismatch")
                    write(name, data)
                    hashes[name] = known
            for name in SKILL_FILES:
                data = (ROOT / "skills/thinkdraw" / name).read_bytes().replace(b"\r\n", b"\n")
                write(name, data)
                hashes[name] = sha256(data).hexdigest()
            manifest.update(files_sha256=hashes, runtime_source_sha256=RUNTIME_ORIGIN,
                            evaluation="Local development edition. No independent holdout or native pixel certification.")
            write("bundle-manifest.json", (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
        fingerprint = digest(target)
        target.rename(output)
        with sidecar.open("x", encoding="utf-8") as stream:
            stream.write(f"{fingerprint}  {output.name}\n")
        return fingerprint


def build_archive(output: Path, jdk: Path) -> str:
    if sys.platform != "win32" or platform.machine().upper() not in {"AMD64", "X86_64"}:
        raise ValueError("This experiment targets Windows x64")
    prefix = Path(sys.prefix)
    if platform.python_version() != PYTHON_VERSION or prefix.name.casefold() != "thinkdraw":
        raise ValueError(f"Run this build from the verified thinkdraw Python {PYTHON_VERSION} environment")
    output = output.resolve()
    sha_file = output.with_name(output.name + ".sha256")
    if output.exists() or sha_file.exists():
        raise FileExistsError(f"Choose an unused archive path: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".thinkdraw-build-", dir=output.parent) as scratch:
        staging = Path(scratch)
        root = staging / "thinkdraw"
        skill = ROOT / "skills/thinkdraw"
        for path in SKILL_FILES:
            copy_file(skill / path, root / path)
        jar, opsin_component = copy_opsin(root, prefix)
        components = [*copy_python(root, prefix), opsin_component, link_java(root, jdk, jar)]
        manifest = {
            "task": "A-2-004",
            "platform": "Windows x64",
            "entry": "run.ps1",
            "distribution_status": "Local experiment. Redistribution review is pending for the project and bundled components.",
            "system_font": "Use legally installed Arial Regular. The entry defaults to %SystemRoot%\\Fonts\\arial.ttf. The archive contains no Arial file.",
            "components": components,
            "files_sha256": {path.relative_to(root).as_posix(): digest(path)
                             for path in sorted(root.rglob("*")) if path.is_file()},
        }
        (root / "bundle-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        temporary_zip = staging / "thinkdraw.zip"
        with ZipFile(temporary_zip, "x", ZIP_DEFLATED, compresslevel=3) as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(staging).as_posix())
        archive_hash = digest(temporary_zip)
        temporary_zip.rename(output)
        with sha_file.open("x", encoding="utf-8") as stream:
            stream.write(f"{archive_hash}  {output.name}\n")
    return archive_hash


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--jdk", type=Path, help="installed JDK 17 directory")
    source.add_argument("--runtime-zip", type=Path, help="verified local Windows x64 runtime source")
    source.add_argument("--lightweight", action="store_true", help="install dependencies on first use")
    parser.add_argument("--output", type=Path, required=True, help="new .zip file path")
    args = parser.parse_args()
    if args.lightweight:
        result = build_lightweight(args.output)
    elif args.runtime_zip:
        result = refresh_archive(args.output, args.runtime_zip)
    else:
        result = build_archive(args.output, args.jdk.resolve())
    print(f"{result}  {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
