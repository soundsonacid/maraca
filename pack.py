#!/usr/bin/env python3
"""Packs extension/ and the server as build/maraca.vsix, with the packages that the lock file names. build.sh runs it.

    pack.py [--for-others]     asks for Rattle's folder at the first start, instead of having this machine's

It needs no Node. Each package comes from the lock file's address and has to have the lock file's hash.
Nothing in one is run."""

import base64
import hashlib
import io
import json
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RATTLE = HERE / "rattle" / "rattle"
REGISTRY = "https://registry.npmjs.org/"
SERVER = HERE / "build" / "maraca"
OUTPUT = HERE / "build" / "maraca.vsix"
CACHE = HERE / "build" / "packages"

# An extension's files, besides the manifest that names them.
KINDS = {".js", ".json", ".md", ".txt", ""}

CONTENT_TYPES = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension=".json" ContentType="application/json"/>
<Default Extension=".js" ContentType="application/javascript"/>
<Default Extension=".md" ContentType="text/markdown"/>
<Default Extension=".txt" ContentType="text/plain"/>
<Default Extension=".py" ContentType="text/plain"/>
<Default Extension=".vsixmanifest" ContentType="text/xml"/>
</Types>
"""

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
<Metadata>
<Identity Language="en-US" Id="{name}" Version="{version}" Publisher="{publisher}" TargetPlatform="linux-x64"/>
<DisplayName>{displayName}</DisplayName>
<Description xml:space="preserve">{description}</Description>
<Categories>Programming Languages</Categories>
<Properties>
<Property Id="Microsoft.VisualStudio.Code.Engine" Value="{engine}"/>
<Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="workspace"/>
</Properties>
</Metadata>
<Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
<Dependencies/>
<Assets>
<Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
</Assets>
</PackageManifest>
"""


def fetch(address, integrity):
    kind, _, wanted = integrity.partition("-")
    if kind != "sha512" or not address.startswith(REGISTRY):
        raise SystemExit(f"error: the lock file has no sha512 or another registry for {address}")
    kept = CACHE / address.rsplit("/", 1)[1]
    if kept.exists():
        data = kept.read_bytes()
    else:
        with urllib.request.urlopen(address, timeout=30) as response:
            data = response.read()
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != wanted:
        raise SystemExit(f"error: {address} doesn't have the hash in the lock file")
    CACHE.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(data)
    return data


def package_files(data):
    """Its plain files, by their path below the package's folder, which archives call `package`."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            _, _, path = member.name.partition("/")
            if ".." in Path(path).parts or path.startswith("/"):
                raise SystemExit(f"error: a package has a file at {member.name}")
            if member.isfile() and Path(path).suffix in KINDS:
                yield path, archive.extractfile(member).read()


def main():
    package = json.loads((HERE / "extension/package.json").read_text())
    lock = json.loads((HERE / "extension/package-lock.json").read_text())
    files = {
        "[Content_Types].xml": CONTENT_TYPES,
        "extension.vsixmanifest": MANIFEST.format(engine=package["engines"]["vscode"], **package),
    }
    folder = "" if sys.argv[1:] == ["--for-others"] else str(RATTLE)
    for path in [*sorted((HERE / "extension").iterdir()), HERE / "LICENSE", HERE / "NOTICE"]:
        if path.is_file() and path.name != "package-lock.json":
            files[f"extension/{path.name}"] = path.read_text().replace("@FOLDER@", folder)
    files["extension/antt.tmLanguage.json"] = (
        RATTLE.parent / "antt/editors/antt.tmLanguage.json"
    ).read_text()
    # The server has Rattle's code in it.
    files["extension/rattle-notice.txt"] = (RATTLE.parent / "NOTICE").read_text()
    files["extension/rattle-notice-third-party.txt"] = (RATTLE / "NOTICE").read_text()
    files["extension/maraca"] = SERVER.read_bytes()
    for place, entry in lock["packages"].items():
        if place:
            for path, data in package_files(fetch(entry["resolved"], entry["integrity"])):
                files[f"extension/{place}/{path}"] = data

    OUTPUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUTPUT, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, data in files.items():
            entry = zipfile.ZipInfo(path)
            # The editor gives each file the mode that it has here.
            entry.external_attr = (0o755 if path == "extension/maraca" else 0o644) << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)
    print(f"{OUTPUT}: {len(files)} files, {OUTPUT.stat().st_size // 1024} KiB")


if __name__ == "__main__":
    main()
