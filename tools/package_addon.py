#!/usr/bin/env python3
"""Package the FOC in Kodi add-on into a distribution .zip file.

Writes ``focinkodi-[version].zip`` (version taken from ``addon.xml`` in
the add-on folder, so it cannot drift from the shipped version) to the
workspace root. The zip contains a single top-level
``script.service.focinkodi/`` folder, as Kodi expects for
install-from-zip, excluding ``__pycache__`` directories and compiled
``.pyc``/``.pyo`` files.

Usage:
    python3 tools/package_addon.py [--output-dir DIR]

Defaults to writing to the workspace root (the folder containing
``script.service.focinkodi/``), regardless of the current directory.
"""
import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent.parent
ADDON_DIR = ROOT / "script.service.focinkodi"
ADDON_XML = ADDON_DIR / "addon.xml"

EXCLUDED_DIR_NAMES = {"__pycache__"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
EXCLUDED_NAMES = {".DS_Store"}


def read_addon_info():
    """Return (id, version) from addon.xml, validating the folder name."""
    if not ADDON_XML.is_file():
        raise SystemExit("error: %s not found" % ADDON_XML)
    try:
        root = ET.parse(ADDON_XML).getroot()
    except ET.ParseError as exc:
        raise SystemExit("error: could not parse %s: %s" % (ADDON_XML, exc))
    addon_id = root.get("id", "")
    version = root.get("version", "")
    if not addon_id:
        raise SystemExit("error: %s has no addon id" % ADDON_XML)
    if not version:
        raise SystemExit("error: %s has no addon version" % ADDON_XML)
    if addon_id != ADDON_DIR.name:
        raise SystemExit(
            "error: addon id %r does not match folder name %r; Kodi "
            "requires them to be the same" % (addon_id, ADDON_DIR.name))
    return addon_id, version


def iter_addon_files(output_path):
    """All files under ADDON_DIR, in sorted order, minus build artefacts."""
    output_resolved = output_path.resolve()
    files = []
    for path in sorted(ADDON_DIR.rglob("*")):
        if not path.is_file():
            continue
        if path.name in EXCLUDED_NAMES or path.suffix in EXCLUDED_SUFFIXES:
            continue
        if EXCLUDED_DIR_NAMES.intersection(path.relative_to(ADDON_DIR).parts):
            continue
        if path.resolve() == output_resolved:
            continue
        files.append(path)
    return files


def package_addon(output_dir):
    """Write focinkodi-[version].zip under output_dir; return its Path."""
    _addon_id, version = read_addon_info()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / ("focinkodi-%s.zip" % version)
    files = iter_addon_files(output_path)
    with ZipFile(output_path, "w", ZIP_DEFLATED) as archive:
        for path in files:
            arcname = Path(ADDON_DIR.name, path.relative_to(ADDON_DIR))
            archive.write(path, arcname.as_posix())
    print("wrote %s (%d files)" % (output_path, len(files)))
    return output_path


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Package the FOC in Kodi add-on into "
                    "focinkodi-[version].zip for distribution.")
    parser.add_argument("--output-dir", type=Path, default=ROOT,
                        help="directory to write the zip into "
                             "(default: workspace root)")
    return parser.parse_args(argv)


def main(argv=None):
    args = _parse_args(argv)
    package_addon(args.output_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
