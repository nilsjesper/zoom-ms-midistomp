"""Assemble our C674x code (asm/*.S) with GNU binutils (target tic6x-elf,
see scripts/build-c6x-binutils.sh) into raw bytes linked at a fixed address.

Only needed when changing assembly: patch files carry the assembled bytes, so
building an updater does not need binutils.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

PREFIX = os.environ.get("C6X_PREFIX", "/opt/c6x/bin/tic6x-elf-")


def available() -> bool:
    return Path(PREFIX + "as").exists() or Path(PREFIX + "as.exe").exists()  # .exe: Windows build


def build_symbol(build: str) -> str:
    """The symbol a source tests with .ifdef to pick a build's OS addresses: ms50g-3.10 -> BUILD_MS50G_3_10."""
    return "BUILD_" + "".join(c if c.isalnum() else "_" for c in build).upper()


def assemble(src: str | Path, addr: int, whole_packets: bool = False, build: str | None = None) -> bytes:
    """build: a build id other than the default (ms70cdr-2.10), defined as build_symbol(build) = 1."""
    defsym = ["--defsym", build_symbol(build) + "=1"] if build and build != "ms70cdr-2.10" else []
    with tempfile.TemporaryDirectory() as tmp:
        obj, elf, out, ld = (os.path.join(tmp, n) for n in ("a.o", "a.elf", "a.bin", "a.ld"))
        Path(ld).write_text(f"SECTIONS {{ . = 0x{addr:08X}; .text : {{ *(.text) }} /DISCARD/ : {{ *(*) }} }}\n")
        subprocess.run([PREFIX + "as", "-mlittle-endian", "-march=c674x", *defsym, "-I", str(Path(src).parent), "-o", obj, str(src)], check=True)
        subprocess.run([PREFIX + "ld", "-EL", "-T", ld, "-e", hex(addr), "-o", elf, obj], check=True)
        subprocess.run([PREFIX + "objcopy", "-O", "binary", "-j", ".text", elf, out], check=True)
        code = Path(out).read_bytes()
    # The assembler pads the section to a whole fetch packet with zero words
    # (single-cycle nops). Our code always ends in a branch plus its delay
    # slots, so that padding is never executed: drop it.
    while code.endswith(b"\0" * 4):
        code = code[:-4]
    # Code loaded as a new section must fill its last fetch packet, though:
    # the CPU fetches whole 32-byte packets, and a stray word 7 that happens to
    # look like a compact-instruction header (0xE...) would change how the
    # whole packet decodes. Zero words are plain nops.
    if whole_packets:
        code += b"\0" * (-(addr + len(code)) % 32)
    return code
