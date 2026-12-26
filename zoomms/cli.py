"""zoomms command line. Nothing here talks to a pedal except `identify`, which only reads."""

from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
from pathlib import Path

from . import __version__, ais, asm, flash, macapp, models, parts, patcher, updater, zdl


def cmd_identify(args) -> int:
    from .midi import identify

    ident = identify(args.port)
    if ident is None:
        print("no identity reply")
        return 1
    match = models.by_sysex_id(ident.family) if ident.manufacturer == 0x52 else None
    label = match[1]["name"] if match else "unknown model"
    print(f"manufacturer 0x{ident.manufacturer:02X}  model 0x{ident.family:02X} ({label})  firmware {ident.version}")
    return 0


def cmd_updater_info(args) -> int:
    data = Path(args.updater).read_bytes()
    fw = updater.parse(data)
    print(f"sha256      {hashlib.sha256(data).hexdigest()}")
    print(f"image       offset 0x{fw.offset:X}, {fw.block_count} blocks, live table at block {fw.table_block}")
    used = sum(len(f.blocks) for f in fw.files)
    print(f"files       {len(fw.files)} using {used} of {fw.block_count - updater.SYS_BLOCKS} data blocks")
    for f in fw.files:
        extra = ""
        if f.name.upper().endswith(".ZDL") and f.content:
            try:
                z = zdl.parse(f.content)
                extra = f"  {z.category} v{z.fx_version}"
            except zdl.ZdlError as e:
                extra = f"  (bad ZDL: {e})"
        print(f"  {f.name:<12} {f.size:>8}{extra}")
    free, stale = updater.free_blocks(fw)
    print(f"free        {free} data blocks (~{free * updater.PAYLOAD // 1024} KiB)")
    for p in fw.problems:
        print(f"PROBLEM {p}")
    return 1 if fw.problems else 0


def cmd_updater_parts(args) -> int:
    found = parts.find_parts(args.updater)
    for p in found:
        h = hashlib.sha256(parts.read_part(args.updater, p)).hexdigest()[:16]
        print(f"BIN/{p.resource_id:<4} {p.role:<16} offset 0x{p.offset:07X} {p.size:>8} B  {p.kind:<18} sha256 {h}")
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        for p in found:
            (out / f"{p.resource_id}_{p.role.replace(' ', '_')}.bin").write_bytes(parts.read_part(args.updater, p))
        print(f"wrote {len(found)} parts to {out}")
    return 0


def cmd_ais(args) -> int:
    img = ais.parse(Path(args.image).read_bytes())
    print("\n".join(img.log))
    print(f"entry 0x{img.entry:08X}, {sum(len(s.data) for s in img.sections)} bytes in {len(img.sections)} sections")
    if args.elf:
        Path(args.elf).write_bytes(ais.to_elf(img))
        print(f"wrote {args.elf}; disassemble with tic6x-elf-objdump -d")
    return 0


def build_stamp(patch_paths: list[str], given: list[str] = ()) -> dict:
    """Text for the patches' stamp fields: version (from a version-X.Y patch),
    commit (git short hash), date (today), label ("DEV"); KEY=TEXT overrides."""
    import datetime
    import subprocess
    version = next((f"V{Path(p).stem[8:]}" for p in patch_paths if Path(p).stem.startswith("version-")), "?")
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                                cwd=Path(__file__).parent, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = "RELEASE"  # the frozen builder runs without git
    label = "RELEASE" if commit == "RELEASE" else "DEV"
    stamp = {"version": version, "commit": commit, "date": datetime.date.today().isoformat(), "label": label}
    stamp.update(kv.split("=", 1) for kv in given)
    return stamp


def _apply_patches(original: bytes, stock_133: bytes, patch_paths: list[str], build_id: str, stamp: list[str] = ()):
    """(new main OS, new BIN/133 or None if unchanged, parsed patched OS), or None on a patch error."""
    img = ais.parse(original)
    d133 = bytearray(stock_133)
    texts = build_stamp(patch_paths, stamp)
    for patch_path in patch_paths:
        patch = patcher.load(patch_path)
        try:
            lines = patcher.apply(img, patch, build_id, texts) + patcher.apply_bin133(d133, patch, build_id)
        except patcher.PatchError as e:
            print(f"error: {e}", file=sys.stderr)
            return None
        for line in lines:
            print(f"{patch['name']}: {line}")
    new_os = ais.build_part(img, original)
    return new_os, (bytes(d133) if d133 != stock_133 else None), img


WIN_TITLE = "MIDISTOMP V2.0.3 Updater"  # Windows window title
MODEL_AT = 0x2C00  # the model byte the pedal reports, in BIN/133 (flash 0x3FFC00)


def _set_pedal(stock_133: bytes, new_133: bytes | None, pedal: str | None) -> bytes | None:
    """new_133 with the model byte of pedal (a models/*.yaml key); None when it equals stock."""
    d133 = bytearray(new_133 or stock_133)
    if pedal:
        ids = {k: cfg["sysex_model_id"] for k, cfg in models.load_all().items()}
        if d133[MODEL_AT] not in ids.values():
            raise ValueError(f"BIN/133 byte 0x{MODEL_AT:X} is 0x{d133[MODEL_AT]:02X}, not a model byte; "
                             "--pedal works only on the MS-50G/60B/70CDR updaters")
        d133[MODEL_AT] = ids[pedal]
    return None if d133 == stock_133 else bytes(d133)


def cmd_build(args) -> int:
    stock = Path(args.updater).read_bytes()
    found = parts.find_parts(args.updater)
    os_part = next(p for p in found if p.resource_id == 129)
    p133 = next(p for p in found if p.resource_id == 133)
    original = parts.read_part(args.updater, os_part)
    stock_133 = parts.read_part(args.updater, p133)
    patched = _apply_patches(original, stock_133, args.patch, args.build_id, args.stamp)
    if patched is None:
        return 1
    new_os, new_133, img = patched
    try:
        new_133 = _set_pedal(stock_133, new_133, args.pedal)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    d133 = new_133 or stock_133
    exe = flash.build_updater(args.updater, new_os, skip_boot=not args.keep_boot_steps, new_133=new_133,
                               title=WIN_TITLE)

    # Re-read what we are about to write and check it.
    check = ais.parse(exe[os_part.offset:os_part.offset + os_part.size])
    assert [s.addr for s in check.sections] == [s.addr for s in img.sections]
    assert check.entry == img.entry
    assert exe[os_part.offset + os_part.size - 32:os_part.offset + os_part.size] == original[-32:]
    outside = [i for i in range(min(len(stock), len(exe))) if stock[i] != exe[i]
               and not os_part.offset <= i < os_part.offset + os_part.size
               and not p133.offset <= i < p133.offset + p133.size]
    changed_os = sum(1 for a, b in zip(original, new_os) if a != b)
    changed_133 = sum(1 for a, b in zip(stock_133, d133) if a != b)
    print(f"OS bytes changed: {changed_os}; BIN/133 bytes changed: {changed_133}; other bytes changed: {len(outside)} "
          f"(flash script and PE header); Zoom's signature removed ({len(stock) - len(exe)} B)")
    print("flash steps: " + "; ".join(s.describe() for s in flash.find_script(exe)))
    Path(args.out).write_bytes(exe)
    print(f"wrote {args.out}  sha256 {hashlib.sha256(exe).hexdigest()}")
    return 0


def _parts_from_exe(exe_path: str, res: Path):
    """(main OS, BIN/133) of a built Windows updater, which must sit on the same
    Zoom release as the Mac app: its bootloader and effects file system have to
    match the app's boot.bin and FS.bin, as the Mac app keeps those."""
    import pefile

    if not Path(exe_path).is_file():
        raise ValueError(f"{exe_path}: not found, or not a file")
    try:
        open(exe_path, "rb").close()  # pefile turns an unreadable file into a bare Exception
        found = {p.resource_id: p for p in parts.find_parts(exe_path)}
    except (OSError, pefile.PEFormatError) as e:
        raise ValueError(f"{exe_path}: not a Windows updater .exe ({e})") from e
    for rid in (129, 133, 136, 137):
        if rid not in found:
            raise ValueError(f"{exe_path}: no BIN/{rid}; not a Zoom updater .exe")
    for rid, name in ((136, "boot.bin"), (137, "FS.bin")):
        if parts.read_part(exe_path, found[rid]) != (res / name).read_bytes():
            raise ValueError(f"{exe_path}: BIN/{rid} does not match the app's {name}; "
                             "the .exe and the .app must be updaters for the same Zoom release")
    return parts.read_part(exe_path, found[129]), parts.read_part(exe_path, found[133])


def cmd_build_mac(args) -> int:
    res = macapp.resources(Path(args.app))
    original = (res / "Main.bin").read_bytes()
    stock_133 = (res / "Preset.bin").read_bytes()
    out = Path(args.out)
    as_zip = out.suffix.lower() == ".zip"
    if as_zip and out.exists():
        print(f"error: {out} already exists", file=sys.stderr)
        return 1
    if args.from_exe:
        if args.patch:
            print("error: --from-exe takes the OS as built; don't pass --patch", file=sys.stderr)
            return 1
        try:
            new_os, new_133 = _parts_from_exe(args.from_exe, res)
            sections = [s.addr for s in ais.parse(new_os).sections]
        except ValueError as e:  # ais.AisError included
            print(f"error: {e}", file=sys.stderr)
            return 1
        new_133 = None if new_133 == stock_133 else new_133
    else:
        patched = _apply_patches(original, stock_133, args.patch, args.build_id, args.stamp)
        if patched is None:
            return 1
        new_os, new_133, img = patched
        sections = [s.addr for s in img.sections]
    try:
        new_133 = _set_pedal(stock_133, new_133, args.pedal)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        app_out = Path(tmp) / f"{out.stem}.app" if as_zip else out
        try:
            steps = macapp.build_app(args.app, app_out, new_os, new_133=new_133, skip_boot=not args.keep_boot_steps,
                                     title=args.title or out.stem)
        except (ValueError, FileExistsError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

        check = ais.parse((macapp.resources(app_out) / "Main.bin").read_bytes())
        assert [s.addr for s in check.sections] == sections
        assert check.entry == ais.parse(new_os).entry
        if as_zip:
            macapp.zip_app(app_out, out)  # out was checked not to exist above
    changed_os = sum(1 for a, b in zip(original, new_os) if a != b)
    changed_133 = sum(1 for a, b in zip(stock_133, new_133 or stock_133) if a != b)
    print(f"OS bytes changed: {changed_os}; Preset.bin bytes changed: {changed_133}")
    print("flash steps: " + "; ".join(s.describe() for s in steps))
    app_name = f"{out.stem}.app" if as_zip else str(out)
    if as_zip:
        print(f"wrote {out}\nOn the Mac, unzip it and double-click {macapp.INSTALL} (the first time, "
              "right-click > Open): it re-signs the app and opens it.")
    else:
        print(f"wrote {out}\nOn the Mac, re-sign it before running: "
              f"xattr -cr \"{app_name}\" && codesign --force --deep --sign - \"{app_name}\"")
    return 0


def cmd_asm(args) -> int:
    code = asm.assemble(args.source, int(args.addr, 0), whole_packets=args.section, build=args.build_id)
    print(f"{len(code)} B at {args.addr}")
    print(code.hex())
    return 0


def cmd_updater_extract(args) -> int:
    fw = updater.load(args.updater)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for f in fw.files:
        (out / f.name).write_bytes(f.content)
    print(f"extracted {len(fw.files)} files to {out}")
    return 1 if fw.problems else 0


def cmd_updater_verify(args) -> int:
    fw = updater.load(args.updater)
    rebuilt = updater.rebuild(fw)
    diffs = updater.diff_blocks(fw.image, rebuilt)
    free, stale = updater.free_blocks(fw)
    print(f"live file system: {len(fw.files)} files; {free} free data blocks, {stale} holding stale data (kept as-is)")
    if fw.problems:
        print("\n".join(f"PROBLEM {p}" for p in fw.problems))
    if not diffs:
        print("round trip exact: the live file system is fully understood")
        return 1 if fw.problems else 0
    print(f"round trip differs in {len(diffs)} of {fw.block_count} blocks: {diffs[:20]}{' ...' if len(diffs) > 20 else ''}")
    return 1


def cmd_zdl_info(args) -> int:
    rc = 0
    for path in args.files:
        try:
            z = zdl.load(path)
        except zdl.ZdlError as e:
            print(f"{path}: {e}")
            rc = 1
            continue
        machine = "C6000" if z.elf_machine == zdl.EM_TI_C6000 else f"machine {z.elf_machine}"
        print(f"{Path(path).name:<16} {z.category:<12} v{z.fx_version:<6} sort {z.sort_index:>3}  elf {len(z.elf)} B {machine}")
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="zoomms", description=__doc__)
    ap.add_argument("--version", action="version", version=f"zoomms {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("identify", help="ask the pedal for its model and firmware version")
    p.add_argument("--port")
    p.set_defaults(func=cmd_identify)
    p = sub.add_parser("updater-info", help="list files inside an official updater")
    p.add_argument("updater")
    p.set_defaults(func=cmd_updater_info)
    p = sub.add_parser("updater-parts", help="list (and optionally extract) bootloader, OS, patches and file system")
    p.add_argument("updater")
    p.add_argument("--out")
    p.set_defaults(func=cmd_updater_parts)
    p = sub.add_parser("build", help="build a modified updater from a stock one plus patch files")
    p.add_argument("updater", help="stock official updater .exe")
    p.add_argument("--patch", action="append", default=[], help="patch file; omit to rebuild the stock OS")
    p.add_argument("--build-id", default="", help="e.g. ms50g-3.10, used by address-specific patches")
    p.add_argument("--stamp", action="append", default=[], metavar="KEY=TEXT",
                   help="stamp field text (version, commit, date, label; defaults: version-X.Y patch, git, today, DEV)")
    p.add_argument("--out", required=True)
    p.add_argument("--keep-boot-steps", action="store_true",
                   help="also rewrite the bootloader like the stock updater does (not recommended)")
    p.add_argument("--pedal", choices=sorted(models.load_all()),
                   help="write this pedal's model byte, so it keeps reporting its own model (default: the updater's)")
    p.set_defaults(func=cmd_build)
    p = sub.add_parser("build-mac", help="build a modified Mac updater app from Zoom's Mac one plus patch files")
    p.add_argument("app", help="stock official updater .app")
    p.add_argument("--patch", action="append", default=[], help="patch file; omit to rebuild the stock OS")
    p.add_argument("--build-id", default="", help="e.g. ms50g-3.10, used by address-specific patches")
    p.add_argument("--stamp", action="append", default=[], metavar="KEY=TEXT",
                   help="stamp field text (version, commit, date, label; defaults: version-X.Y patch, git, today, DEV)")
    p.add_argument("--from-exe", metavar="EXE",
                   help="take the OS and BIN/133 from an already built Windows updater for the same Zoom release "
                        "instead of applying patches")
    p.add_argument("--out", required=True,
                   help="new .app, or .zip holding the app (works on Windows too); must not exist; "
                        "its name is also the window title unless --title is given")
    p.add_argument("--title", help="window title, at most as long as Zoom's (27 characters for the MS-70CDR)")
    p.add_argument("--pedal", choices=sorted(models.load_all()),
                   help="write this pedal's model byte, so it keeps reporting its own model (default: the updater's)")
    p.add_argument("--keep-boot-steps", action="store_true",
                   help="also rewrite the bootloader (and, in the MS-70CDR app, the effects file system, "
                        "which deletes installed effects) like the stock updater does (not recommended)")
    p.set_defaults(func=cmd_build_mac)
    p = sub.add_parser("ais", help="decode a TI AIS boot image (bootloader or main OS part)")
    p.add_argument("image")
    p.add_argument("--elf", help="also write an ELF for tic6x-elf-objdump")
    p.set_defaults(func=cmd_ais)
    p = sub.add_parser("asm", help="assemble asm/*.S at an address and print the bytes (needs tic6x binutils)")
    p.add_argument("source")
    p.add_argument("--addr", required=True)
    p.add_argument("--section", action="store_true",
                   help="code for a new section: zero-pad to a whole fetch packet")
    p.add_argument("--build-id", help="assemble for this build's OS addresses, e.g. ms50g-3.10 (default ms70cdr-2.10)")
    p.set_defaults(func=cmd_asm)
    p = sub.add_parser("updater-extract", help="extract files from an official updater")
    p.add_argument("updater")
    p.add_argument("out")
    p.set_defaults(func=cmd_updater_extract)
    p = sub.add_parser("updater-verify", help="check the parser accounts for every byte of the image")
    p.add_argument("updater")
    p.set_defaults(func=cmd_updater_verify)
    p = sub.add_parser("zdl-info", help="show ZDL header fields")
    p.add_argument("files", nargs="+")
    p.set_defaults(func=cmd_zdl_info)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
