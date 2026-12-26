"""Zoom's stock OS images (MS-70CDR 2.10, MS-50G 3.10), for tests that decode
the stock bytes a write replaces. The yaml keeps only their sha256
(expect_sha256), so they come from Zoom's updaters (never committed), Windows
.exe or Mac .app: MIDISTOMP_70CDR_UPDATER / MIDISTOMP_50G_UPDATER=path, else the
default folder in the repo. Tests that need one skip without it."""

import functools
import os
from pathlib import Path

import pytest

from zoomms import ais, parts

ROOT = Path(__file__).resolve().parent.parent
UPDATERS = {  # build id: (environment variable, default path)
    "ms70cdr-2.10": ("MIDISTOMP_70CDR_UPDATER", "MS-70CDR_v2.10_Win_E/ZOOM MS-70CDR v2.10 Updater.exe"),
    "ms50g-3.10": ("MIDISTOMP_50G_UPDATER", "MS-50G_v3.10_Win_E/ZOOM MS-50G System v3.10 Updater.exe"),
}


@functools.cache
def _image(build):
    var, default = UPDATERS[build]
    path = Path(os.environ.get(var, ROOT / default))
    if path.is_dir():   # a Mac .app: its Main.bin is the Windows updater's BIN/129
        return ais.parse((path / "Contents/Resources/Main.bin").read_bytes())
    if not path.is_file():
        return None
    os_part = next(p for p in parts.find_parts(path) if p.resource_id == 129)
    return ais.parse(parts.read_part(path, os_part))


def stock_image(build: str = "ms70cdr-2.10") -> ais.AisImage:
    img = _image(build)
    if img is None:
        pytest.skip(f"no {build} updater")
    return img


def with_stock(w: dict) -> dict:
    """The write entry with "expect" as hex: its own (bytes another patch wrote) or the stock bytes it replaces."""
    if "expect" in w:
        return w
    return {**w, "expect": stock_image(w["model"]).read(w["addr"], len(bytes.fromhex(w["data"]))).hex()}
