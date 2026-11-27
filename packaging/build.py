#!/usr/bin/env python3
"""
Build a Pagewing release for 64-bit Windows:

    dist/Pagewing/                         the app, with Python and every library inside
    dist/Pagewing-<version>-portable.zip   the same folder zipped (unzip, run Pagewing.exe)
    dist/Pagewing-Setup-<version>.exe      installer (per user by default, no admin needed)
    dist/SHA256SUMS.txt                    checksums for the release page

Needs the packages in requirements.txt, PyInstaller (pip install pyinstaller) and, for the
installer, Inno Setup 6 (https://jrsoftware.org/isinfo.php). Run:

    python packaging/build.py [--out FOLDER]

--out puts build/ and dist/ in FOLDER instead of the repository - useful when the
repository sits in OneDrive or Dropbox, which would otherwise sync about 300 MB of build files.
"""
import glob
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import zipfile
from importlib import metadata

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BUILD = os.path.join(ROOT, "build")
DIST = os.path.join(ROOT, "dist")
APP = os.path.join(DIST, "Pagewing")
REPO = "https://github.com/RichoThings/pagewing"
# Modules Pagewing never uses that would otherwise be bundled: PyMuPDF's AI layout
# analysis and its add-ons, NumPy, Pillow's AVIF codec, and OpenSSL (only an optional
# extra for asyncio / hashlib, which work without it).
EXCLUDE = ["numpy", "pymupdf4llm", "pymupdf_layout", "pymupdf.layout", "PIL._avif",
           "ssl", "_ssl", "_hashlib"]
# Data folders collected with PyMuPDF that Pagewing never reads: the layout models
# (about 45 MB) and MuPDF's C/C++ developer files.
PRUNE = [os.path.join("pymupdf", "layout"), os.path.join("pymupdf", "mupdf-devel")]

VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Pagewing'),
      StringStruct('FileDescription', 'Pagewing'),
      StringStruct('FileVersion', '{v}'),
      StringStruct('InternalName', 'Pagewing'),
      StringStruct('LegalCopyright', 'Pagewing contributors. GNU AGPL v3.0.'),
      StringStruct('OriginalFilename', 'Pagewing.exe'),
      StringStruct('ProductName', 'Pagewing'),
      StringStruct('ProductVersion', '{v}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""

NOTICES = """Pagewing {v} - {repo}
Copyright (C) Pagewing contributors. Licensed under the GNU Affero General Public License
v3.0 (LICENSE.txt). Source code: {repo}

This build also contains the components below. Their licence texts are in the "licenses"
folder.

- Python {py}: PSF License Agreement (and the licences listed in it)
- Tcl/Tk {tk}: Tcl/Tk licence (BSD style)
- PyMuPDF {pymupdf}: GNU AGPL v3.0. Source: https://pypi.org/project/PyMuPDF/{pymupdf}/#files
- MuPDF {mupdf}: GNU AGPL v3.0. Source: https://mupdf.com/releases
- Pillow {pillow}: MIT-CMU licence
- psutil {psutil}: BSD 3-Clause licence
- PyWinRT {winrt}: MIT licence
- PyInstaller {pyi} (the start-up program inside Pagewing.exe): GPL 2.0 with the
  PyInstaller bootloader exception

MuPDF itself contains FreeType, HarfBuzz, libjpeg, OpenJPEG, JBIG2dec, LCMS2, zlib and other
libraries; their licences are in the "thirdparty" folder of the MuPDF source above.
"""


def version():
    with open(os.path.join(ROOT, "pagewing.py"), encoding="utf-8") as f:
        return re.search(r'^VERSION = "([0-9.]+)"', f.read(), re.M).group(1)


def run(cmd):
    print(">", " ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    subprocess.run(cmd, check=True)


def make_icon(path):
    """Multi-size .ico drawn from the logo code (simplified art at small sizes)."""
    sys.path.insert(0, ROOT)
    import pagewing
    from PIL import Image
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    imgs = {s: Image.open(io.BytesIO(pagewing.logo_png(s))).convert("RGBA") for s in sizes}
    imgs[256].save(path, format="ICO", sizes=[(s, s) for s in sizes],
                   append_images=[imgs[s] for s in sizes if s != 256])


def make_version_file(path, v):
    t = tuple(int(x) for x in (v.split(".") + ["0"] * 4)[:4])
    with open(path, "w", encoding="utf-8") as f:
        f.write(VERSION_INFO.format(t=t, v=v))


def pyinstaller(ico, version_file):
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
           "--onedir", "--noupx", "--name", "Pagewing", "--icon", ico,
           "--version-file", version_file, "--distpath", DIST,
           "--workpath", os.path.join(BUILD, "pyinstaller"), "--specpath", BUILD]
    for m in EXCLUDE:
        cmd += ["--exclude-module", m]
    run(cmd + [os.path.join(ROOT, "pagewing.py")])
    for rel in PRUNE:
        shutil.rmtree(os.path.join(APP, "_internal", rel), ignore_errors=True)


def dist_version(name):
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "?"


def copy_notices(v):
    """LICENSE, README, third-party notices and every bundled licence text."""
    shutil.copyfile(os.path.join(ROOT, "LICENSE"), os.path.join(APP, "LICENSE.txt"))
    shutil.copyfile(os.path.join(ROOT, "README.md"), os.path.join(APP, "README.md"))
    lic = os.path.join(APP, "licenses")
    os.makedirs(lic, exist_ok=True)
    seen = set()

    def keep(src, name):
        with open(src, "rb") as f:
            data = f.read()
        digest = hashlib.sha256(data).digest()
        if digest not in seen:
            seen.add(digest)
            with open(os.path.join(lic, name), "wb") as f:
                f.write(data)

    keep(os.path.join(sys.base_prefix, "LICENSE.txt"), "Python-LICENSE.txt")
    for lib in ("tcl8.*", "tk8.*"):
        for terms in glob.glob(os.path.join(sys.base_prefix, "tcl", lib, "license.terms")):
            keep(terms, os.path.basename(os.path.dirname(terms)) + "-license.terms.txt")
    names = ["pymupdf", "pillow", "psutil", "pyinstaller", "winrt-runtime"]
    names += sorted(d.metadata["Name"] for d in metadata.distributions()
                    if (d.metadata["Name"] or "").lower().startswith("winrt-windows."))
    for name in names:
        try:
            d = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        for f in d.files or []:
            base = os.path.basename(str(f))
            if ".dist-info" in str(f) and base.upper().startswith(
                    ("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")):
                out = f"{d.metadata['Name']}-{base}"
                keep(str(f.locate()), out if out.lower().endswith(".txt") else out + ".txt")
    import tkinter
    import pymupdf
    with open(os.path.join(APP, "THIRD-PARTY-NOTICES.txt"), "w", encoding="utf-8") as f:
        f.write(NOTICES.format(
            v=v, repo=REPO, py=sys.version.split()[0], tk=tkinter.TkVersion,
            pymupdf=pymupdf.VersionBind, mupdf=pymupdf.VersionFitz,
            pillow=dist_version("pillow"), psutil=dist_version("psutil"),
            winrt=dist_version("winrt-runtime"), pyi=dist_version("pyinstaller")))


def make_zip(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for folder, _, files in os.walk(APP):
            for name in files:
                full = os.path.join(folder, name)
                z.write(full, os.path.relpath(full, DIST))


def find_iscc():
    found = [os.environ.get("ISCC", ""), shutil.which("ISCC") or ""]
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("ProgramFiles")):
        if base:
            found += glob.glob(os.path.join(base, "Programs", "Inno Setup *", "ISCC.exe"))
            found += glob.glob(os.path.join(base, "Inno Setup *", "ISCC.exe"))
    return next((p for p in found if p and os.path.exists(p)), None)


def make_installer(v, ico):
    iscc = find_iscc()
    if not iscc:
        print("Inno Setup 6 was not found, so no installer was made (set ISCC=path\\ISCC.exe).")
        return None
    run([iscc, "/Q", f"/DAppVersion={v}", f"/DAppDir={APP}", f"/DOutputDir={DIST}",
         f"/DIconFile={ico}", os.path.join(HERE, "pagewing.iss")])
    return os.path.join(DIST, f"Pagewing-Setup-{v}.exe")


def write_checksums(paths):
    lines = []
    for p in paths:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        lines.append(f"{h.hexdigest()}  {os.path.basename(p)}")
    with open(os.path.join(DIST, "SHA256SUMS.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return lines


def folder_mb(path):
    return sum(os.path.getsize(os.path.join(d, n)) for d, _, ns in os.walk(path) for n in ns) / 1048576


def main():
    global BUILD, DIST, APP
    if sys.platform != "win32":
        sys.exit("Pagewing releases are built on Windows.")
    import argparse
    ap = argparse.ArgumentParser(description="Build a Pagewing release.")
    ap.add_argument("--out", help="folder for build/ and dist/ (default: the repository)")
    out = ap.parse_args().out
    if out:
        BUILD, DIST = os.path.join(os.path.abspath(out), "build"), os.path.join(os.path.abspath(out), "dist")
        APP = os.path.join(DIST, "Pagewing")
    v = version()
    print(f"Building Pagewing {v} with Python {sys.version.split()[0]}", flush=True)
    for d in (BUILD, DIST):
        if os.path.exists(d):
            shutil.rmtree(d)
        os.makedirs(d)
    ico = os.path.join(BUILD, "Pagewing.ico")
    make_icon(ico)
    version_file = os.path.join(BUILD, "version_info.txt")
    make_version_file(version_file, v)
    pyinstaller(ico, version_file)
    copy_notices(v)
    portable = os.path.join(DIST, f"Pagewing-{v}-portable.zip")
    make_zip(portable)
    setup = make_installer(v, ico)
    sums = write_checksums([p for p in (setup, portable) if p])
    print(f"\nDone. App folder: {folder_mb(APP):.0f} MB")
    for p, line in zip([p for p in (setup, portable) if p], sums):
        print(f"  {os.path.basename(p):34} {os.path.getsize(p) / 1048576:6.1f} MB  sha256 {line.split()[0]}")


if __name__ == "__main__":
    main()
