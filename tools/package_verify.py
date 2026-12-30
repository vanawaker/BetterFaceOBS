"""Finalize and verify trusted BetterFace installer products on macOS.

The input to repack must be an unsigned productbuild archive. Never rewrite
a signed installer. Keep the signed plugin and component contents unchanged.
"""
import argparse
import os
from pathlib import Path
import plistlib
import re
import struct
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET
import zlib


COMPONENT = "BetterFace.pkg"
PARTS = {"Distribution", "BetterFace.pkg/Bom", "BetterFace.pkg/PackageInfo", "BetterFace.pkg/Payload"}
BUNDLE = Path("Library/Application Support/obs-studio/plugins/BetterFace.plugin")
FILES = {"Contents/Info.plist", "Contents/MacOS/BetterFace", "Contents/_CodeSignature/CodeResources",
         "Contents/Resources/betterface.effect", "Contents/Resources/LICENSE",
         "Contents/Resources/THIRD_PARTY_NOTICES.md"}
TOC_FIELDS = {"xar", "toc", "creation-time", "name", "type", "mode", "data", "size", "length", "offset"}
TOC_STYLES = {"checksum": {"sha1", "sha256"}, "archived-checksum": {"sha1", "sha256"},
              "extracted-checksum": {"sha1", "sha256"}, "encoding": {"application/x-gzip", "application/octet-stream"}}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def output(*cmd, cwd=None):
    return subprocess.check_output(cmd, cwd=cwd)


def check_paths(data):
    for value in (b"/Users/", b"/Volumes/", b"/private/var/", b"/var/folders/", b"/home/"):
        require(value not in data, "Build path in distribution")


def check_tree(root, files):
    expected = {Path(name) for name in files}
    directories = {parent for name in expected for parent in name.parents if parent != Path(".")}
    entries = list(root.rglob("*"))
    require(root.is_dir() and not root.is_symlink() and not any(p.is_symlink() for p in entries),
            "Missing directory or unexpected symlink")
    require({p.relative_to(root) for p in entries if p.is_file()} == expected and
            {p.relative_to(root) for p in entries if p.is_dir()} == directories and
            len(entries) == len(expected) + len(directories), "Unexpected distribution contents")


def check_bundle(bundle, version):
    require(re.fullmatch(r"\d+\.\d+\.\d+", version), "Expected a production version")
    check_tree(bundle, FILES)
    info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    require(info["CFBundleIdentifier"] == "local.betterface.obs" and
            info["CFBundleShortVersionString"] == info["CFBundleVersion"] == version,
            "Plugin version or identifier mismatch")
    exe = (bundle / "Contents/MacOS/BetterFace").read_bytes()
    require(all(marker not in exe for marker in (b"_test_fault", b"BETTERFACE_TEST_FAULTS", b"[BetterFace] injected fault:")),
            "Refusing a fault-injection binary")
    require(("BetterFace for OBS " + version + "\0").encode() in exe, "Binary version mismatch")
    for name in FILES:
        check_paths((bundle / name).read_bytes())
    output("codesign", "--verify", "--strict", bundle)
    signature = subprocess.check_output(["codesign", "-dv", bundle], stderr=subprocess.STDOUT)
    require(b"Signature=adhoc" in signature.splitlines(), "Expected an ad-hoc plugin signature")
    return exe


def valid_metadata(node):
    if node.tag == "file":
        return set(node.attrib) == {"id"} and node.get("id").isdecimal()
    if node.tag in TOC_STYLES:
        return set(node.attrib) == {"style"} and node.get("style") in TOC_STYLES[node.tag]
    return node.tag in TOC_FIELDS and not node.attrib


def check_archive(pkg, clean):
    # Inspect the stored XML directly. xar --dump-toc serializes a parsed copy.
    with pkg.open("rb") as archive:
        magic, offset, fmt, packed, size, _ = struct.unpack(">4sHHQQI", archive.read(28))
        require(magic == b"xar!" and fmt == 1 and offset >= 28, "Invalid XAR header")
        archive.seek(offset)
        xml = zlib.decompress(archive.read(packed))
        require(len(xml) == size, "Invalid XAR directory length")
    root = ET.fromstring(xml)
    require(root.find("toc") is not None and not any("signature" in node.tag.lower() for node in root.iter()),
            "Expected an unsigned product archive")
    names = output("xar", "-tf", pkg).decode().splitlines()
    require(sorted(names) == sorted(PARTS | {COMPONENT}), "Unexpected product layout")
    require(all(node.findtext("type") == ("directory" if node.findtext("name") == COMPONENT else "file")
                for node in root.iter("file")), "Unexpected XAR entry type")
    if clean:
        # No namespaces, comments, DTDs or processing instructions in our product directory.
        require(b"xmlns" not in xml and b"<!" not in xml and b"<?" not in xml.removeprefix(b"<?xml")
                and all(valid_metadata(node) for node in root.iter()),
                "Unexpected XAR metadata (ownership, attributes or filesystem details)")
        check_paths(xml)


def verify(pkg, version, tmp, reference=None):
    check_archive(pkg, True)
    expanded = tmp / "expanded"
    output("pkgutil", "--expand-full", pkg, expanded)
    component = expanded / COMPONENT
    payload = component / "Payload"
    info = (component / "PackageInfo").read_bytes()
    require(ET.fromstring(info).get("version") == version, "Component version mismatch")
    check_paths(info)
    check_paths((expanded / "Distribution").read_bytes())
    check_tree(payload, {BUNDLE / name for name in FILES})
    entries = output("lsbom", component / "Bom").decode().splitlines()
    require({row.split("\t")[0] for row in entries} ==
            {"."} | {"./" + str(p.relative_to(payload)) for p in payload.rglob("*")},
            "Bill of materials differs from the payload")
    require(all(row.split("\t")[2] == "0/0" for row in entries), "Unexpected installer ownership")
    binary = check_bundle(payload / BUNDLE, version)
    if reference is not None:
        require(binary == check_bundle(reference, version), "Plugin changed during packaging")
        for name in FILES:
            require((payload / BUNDLE / name).read_bytes() == (reference / name).read_bytes(),
                    "Plugin resources changed during packaging")


def repack(src, dest, version, tmp, reference=None):
    check_archive(src, False)
    raw = tmp / "original"
    raw.mkdir()
    output("xar", "-xf", src, cwd=raw)
    product = tmp / "verified.pkg"
    omit = ("user", "group", "uid", "gid", "ea", "ctime", "mtime", "atime", "inode", "deviceno")
    output("xar", "-cf", product, "--distribution", *("--prop-exclude=" + key for key in omit),
           "--no-compress=Payload$", "Distribution", COMPONENT, cwd=raw)
    verify(product, version, tmp, reference)
    after = tmp / "after"
    after.mkdir()
    output("xar", "-xf", product, cwd=after)
    for name in PARTS:
        require((raw / name).read_bytes() == (after / name).read_bytes(), "Component changed")
    # tmp is on the destination volume. Publish only the checked file, without overwriting.
    os.link(product, dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("path", type=Path)
    parser.add_argument("--repack", type=Path, metavar="NEW_PKG")
    parser.add_argument("--reference", type=Path, metavar="TESTED_BUNDLE")
    args = parser.parse_args()
    if args.repack:
        with TemporaryDirectory(dir=args.repack.parent) as tmp:
            repack(args.path.resolve(), args.repack, args.version, Path(tmp).resolve(), args.reference)
    elif args.path.is_dir():
        check_bundle(args.path, args.version)
    else:
        with TemporaryDirectory() as tmp:
            verify(args.path, args.version, Path(tmp), args.reference)
    print("Verified", args.repack or args.path)
