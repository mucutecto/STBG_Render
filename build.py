"""Build the two installable zips of STBG_Render into dist/.

  stbg_render-<version>-legacy.zip     Preferences > Add-ons > Install from Disk
                                       (legacy add-on: top folder stbg_render/,
                                       bl_info, no manifest)
  stbg_render-<version>-extension.zip  Drag & drop onto Blender 4.2+
                                       (Extension: blender_manifest.toml at the
                                       zip root)

Usage:  python build.py
"""

import pathlib
import re
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent
PKG = ROOT / "stbg_render"
DIST = ROOT / "dist"
MANIFEST = "blender_manifest.toml"
README = ("README_parabola.md", ROOT / "README_parabola.md")


def package_files():
    return sorted(p for p in PKG.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts
                  and p.suffix not in (".pyc", ".pyo"))


def write_zip(out, prefix, include_manifest):
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in package_files():
            rel = path.relative_to(PKG).as_posix()
            if rel == MANIFEST and not include_manifest:
                continue
            zf.write(path, prefix + rel)
        zf.write(README[1], prefix + README[0])
    print("Wrote", out)
    for name in zipfile.ZipFile(out).namelist():
        print("  ", name)


def main():
    manifest = (PKG / MANIFEST).read_text(encoding="utf-8")
    version = re.search(r'^version\s*=\s*"([^"]+)"', manifest, re.M).group(1)
    DIST.mkdir(exist_ok=True)
    write_zip(DIST / ("stbg_render-%s-legacy.zip" % version), "stbg_render/", False)
    write_zip(DIST / ("stbg_render-%s-extension.zip" % version), "", True)


if __name__ == "__main__":
    main()
