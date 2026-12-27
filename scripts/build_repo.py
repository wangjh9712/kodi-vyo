#!/usr/bin/env python3
"""Build and optionally verify a static Kodi add-on repository for GitHub Pages."""

import argparse
import ast
import hashlib
import html
import os
from pathlib import Path
import re
import shutil
import sys
import xml.etree.ElementTree as ET
import zipfile

ADDON_DIRS = ["repository.vyo", "plugin.service.emby-next-gen"]
EXCLUDE_DIRS = {"__pycache__", ".git", ".pytest_cache"}
EXCLUDE_FILES = {".gitignore", ".DS_Store", "Thumbs.db"}
EXCLUDE_SUFFIXES = (".pyc", ".pyo")
XML_DECL_RE = re.compile(r"^\s*<\?xml[^?]*\?>\s*", re.IGNORECASE)


def parse_addon_meta(addon_path: Path):
    xml_path = addon_path / "addon.xml"
    if not xml_path.is_file():
        raise FileNotFoundError(f"Missing addon.xml in {addon_path}")
    raw_text = xml_path.read_text(encoding="utf-8")
    root = ET.fromstring(raw_text)
    addon_id = root.attrib.get("id", "").strip()
    version = root.attrib.get("version", "").strip()
    if not addon_id or not version:
        raise ValueError(f"Invalid id/version in {xml_path}")
    if addon_path.name != addon_id:
        raise ValueError(f"Folder name {addon_path.name!r} != addon id {addon_id!r}")

    assets = []
    for ext in root.findall("extension"):
        if ext.attrib.get("point") == "xbmc.addon.metadata":
            assets_node = ext.find("assets")
            if assets_node is not None:
                for child in assets_node:
                    rel = (child.text or "").strip()
                    if rel:
                        assets.append(rel)

    return addon_id, version, raw_text, assets


def extract_vyo_version(init_path: Path) -> str:
    tree = ast.parse(init_path.read_text(encoding="utf-8"), filename=str(init_path))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "VYO_VERSION":
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        return node.value.value
    raise ValueError(f"VYO_VERSION not found in {init_path}")


def is_excluded_file(filename: str) -> bool:
    if filename in EXCLUDE_FILES:
        return True
    return filename.endswith(EXCLUDE_SUFFIXES)


def collect_addon_files(addon_path: Path):
    files = []
    for dirpath, dirnames, filenames in os.walk(addon_path):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
        for fname in sorted(filenames):
            if is_excluded_file(fname):
                continue
            full_path = Path(dirpath) / fname
            rel_path = full_path.relative_to(addon_path)
            files.append((full_path, rel_path))
    files.sort(key=lambda pair: pair[1].as_posix())
    return files


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def build_repo(repo_root: Path, out_dir: Path):
    if out_dir.exists():
        shutil.rmtree(out_dir)

    repo_dir = out_dir / "repo"
    zips_root = repo_dir / "zips"
    zips_root.mkdir(parents=True, exist_ok=True)

    metadata_list = []
    addon_xml_snippets = []

    for dirname in ADDON_DIRS:
        addon_path = repo_root / dirname
        addon_id, version, raw_xml, assets = parse_addon_meta(addon_path)

        if addon_id == "plugin.service.emby-next-gen":
            vyo_init = addon_path / "vyo" / "__init__.py"
            vyo_ver = extract_vyo_version(vyo_init)
            if vyo_ver != version:
                raise ValueError(f"VYO_VERSION ({vyo_ver}) != addon.xml version ({version})")

        addon_out_dir = zips_root / addon_id
        addon_out_dir.mkdir(parents=True, exist_ok=True)

        zip_name = f"{addon_id}-{version}.zip"
        zip_path = addon_out_dir / zip_name
        files = collect_addon_files(addon_path)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for full_path, rel_path in files:
                arcname = f"{addon_id}/{rel_path.as_posix()}"
                zf.write(full_path, arcname=arcname)

        zip_bytes = zip_path.read_bytes()
        (addon_out_dir / f"{zip_name}.sha256").write_text(sha256_hex(zip_bytes), encoding="utf-8")

        shutil.copy2(addon_path / "addon.xml", addon_out_dir / "addon.xml")

        for rel_asset in assets:
            src_asset = addon_path / rel_asset
            if not src_asset.is_file():
                raise FileNotFoundError(f"Referenced asset not found: {src_asset}")
            dst_asset = addon_out_dir / rel_asset
            dst_asset.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_asset, dst_asset)

        snippet = XML_DECL_RE.sub("", raw_xml).strip()
        addon_xml_snippets.append(snippet)
        metadata_list.append((addon_id, version, assets))

    addons_xml_str = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        "<addons>\n"
        + "\n".join(addon_xml_snippets)
        + "\n</addons>\n"
    )
    addons_xml_bytes = addons_xml_str.encode("utf-8")
    (repo_dir / "addons.xml").write_bytes(addons_xml_bytes)
    (repo_dir / "addons.xml.sha256").write_text(sha256_hex(addons_xml_bytes), encoding="utf-8")
    (repo_dir / "addons.xml.md5").write_text(md5_hex(addons_xml_bytes), encoding="utf-8")

    repo_addon_ver = dict((aid, ver) for aid, ver, _ in metadata_list)["repository.vyo"]
    root_zip_name = f"repository.vyo-{repo_addon_ver}.zip"
    shutil.copy2(zips_root / "repository.vyo" / root_zip_name, out_dir / root_zip_name)

    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    escaped_zip = html.escape(root_zip_name, quote=True)
    root_index = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>Vyo Kodi Repository</title>
</head>
<body>
  <a href="{escaped_zip}">{escaped_zip}</a>
  <p>Vyo for Kodi 在线更新源。在 Kodi 文件管理器中添加此地址后，选择“从 ZIP 文件安装”并点击上方文件即可安装 repository.vyo，随后从仓库安装或更新 Vyo for Kodi (Emby Next Gen)。</p>
</body>
</html>
"""
    (out_dir / "index.html").write_text(root_index, encoding="utf-8")

    repo_index = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Vyo Kodi Repository Index</title>
</head>
<body>
  <ul>
    <li><a href="addons.xml">addons.xml</a></li>
    <li><a href="addons.xml.sha256">addons.xml.sha256</a></li>
    <li><a href="addons.xml.md5">addons.xml.md5</a></li>
    <li><a href="zips/">zips/</a></li>
  </ul>
</body>
</html>
"""
    (repo_dir / "index.html").write_text(repo_index, encoding="utf-8")
    return metadata_list, root_zip_name


def verify_repo(out_dir: Path, metadata_list, root_zip_name: str):
    repo_dir = out_dir / "repo"
    zips_root = repo_dir / "zips"

    addons_xml_path = repo_dir / "addons.xml"
    addons_xml_bytes = addons_xml_path.read_bytes()
    root = ET.fromstring(addons_xml_bytes)
    found_ids = {elem.attrib.get("id") for elem in root.findall("addon")}
    expected_ids = {aid for aid, _, _ in metadata_list}
    if found_ids != expected_ids:
        raise AssertionError(f"addons.xml IDs mismatch: found={found_ids}, expected={expected_ids}")

    expected_sha = sha256_hex(addons_xml_bytes)
    actual_sha = (repo_dir / "addons.xml.sha256").read_text(encoding="utf-8")
    if actual_sha != expected_sha:
        raise AssertionError(f"addons.xml.sha256 mismatch: {actual_sha!r} != {expected_sha!r}")

    expected_md5 = md5_hex(addons_xml_bytes)
    actual_md5 = (repo_dir / "addons.xml.md5").read_text(encoding="utf-8")
    if actual_md5 != expected_md5:
        raise AssertionError(f"addons.xml.md5 mismatch: {actual_md5!r} != {expected_md5!r}")

    root_zip_path = out_dir / root_zip_name
    if not root_zip_path.is_file():
        raise AssertionError(f"Missing root zip: {root_zip_path}")

    repo_sha_file = zips_root / "repository.vyo" / f"{root_zip_name}.sha256"
    if sha256_hex(root_zip_path.read_bytes()) != repo_sha_file.read_text(encoding="utf-8"):
        raise AssertionError("Root repository zip SHA-256 mismatch")

    index_html = (out_dir / "index.html").read_text(encoding="utf-8")
    hrefs = re.findall(r'href\s*=\s*["\']([^"\']+)["\']', index_html, flags=re.IGNORECASE)
    if hrefs != [root_zip_name]:
        raise AssertionError(f"Root index.html must contain only [{root_zip_name!r}], got {hrefs}")

    for addon_id, version, assets in metadata_list:
        addon_out_dir = zips_root / addon_id
        zip_name = f"{addon_id}-{version}.zip"
        zip_path = addon_out_dir / zip_name
        sha_path = addon_out_dir / f"{zip_name}.sha256"
        if not zip_path.is_file() or not sha_path.is_file():
            raise AssertionError(f"Missing zip or sha256 for {addon_id}")

        actual_zip_sha = sha256_hex(zip_path.read_bytes())
        expected_zip_sha = sha_path.read_text(encoding="utf-8")
        if actual_zip_sha != expected_zip_sha:
            raise AssertionError(f"SHA-256 mismatch for {zip_name}")

        with zipfile.ZipFile(zip_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise AssertionError(f"Corrupt member {bad_member} in {zip_name}")
            names = zf.namelist()
            prefix = f"{addon_id}/"
            if f"{prefix}addon.xml" not in names:
                raise AssertionError(f"Missing {prefix}addon.xml in {zip_name}")
            for name in names:
                if not name.startswith(prefix):
                    raise AssertionError(f"Unexpected root entry {name!r} in {zip_name}")
                parts = name.split("/")
                if any(part in EXCLUDE_DIRS for part in parts):
                    raise AssertionError(f"Excluded dir member {name!r} in {zip_name}")
                if is_excluded_file(parts[-1]):
                    raise AssertionError(f"Excluded file member {name!r} in {zip_name}")

        for rel_asset in assets:
            if not (addon_out_dir / rel_asset).is_file():
                raise AssertionError(f"Missing copied asset {rel_asset} in {addon_out_dir}")


def main():
    parser = argparse.ArgumentParser(description="Build static Kodi repository site.")
    parser.add_argument("--out", default="_site", help="Output directory (default: _site)")
    parser.add_argument("--verify", action="store_true", help="Verify generated output")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    out_dir = Path(args.out).resolve()

    metadata_list, root_zip_name = build_repo(repo_root, out_dir)
    if args.verify:
        verify_repo(out_dir, metadata_list, root_zip_name)
    print(f"Built Kodi repository in {out_dir} ({', '.join(f'{a}=={v}' for a, v, _ in metadata_list)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
