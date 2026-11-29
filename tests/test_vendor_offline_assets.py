"""Offline vendored frontend asset integrity, serving, and portable packaging tests."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import server.db as db

_original_log_path = db.LOG_PATH
db.LOG_PATH = Path(tempfile.gettempdir()) / "talk-vendor-test.log"
import server.main as main
db.LOG_PATH = _original_log_path

from scripts import build_portable

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
VENDOR_DIR = WEB_DIR / "vendor"


class VendorOfflineAssetsTests(unittest.TestCase):
    def test_web_sources_contain_no_external_cdn_links(self):
        for page_name in ("index.html", "loading.html"):
            html = (WEB_DIR / page_name).read_text(encoding="utf-8")
            stripped = html.replace('xmlns="http://www.w3.org/2000/svg"', "")
            external_urls = re.findall(r"""(?:src|href)\s*=\s*["'](?:https?:)?//[^"']+["']""", stripped, re.I)
            self.assertEqual(external_urls, [], f"{page_name} still references external URLs: {external_urls}")
            self.assertNotIn("cdn.jsdelivr.net", html)
            self.assertNotIn("unpkg.com", html)

        for asset in sorted(WEB_DIR.glob("*.css")) + sorted(WEB_DIR.glob("*.js")):
            text = asset.read_text(encoding="utf-8")
            self.assertNotIn("cdn.jsdelivr.net", text, str(asset))
            self.assertNotIn("unpkg.com", text, str(asset))
            if asset.suffix == ".css":
                remote = re.findall(r"""(?:@import|url\()\s*["']?(?:https?:)?//[^)"'\s]+""", text, re.I)
                self.assertEqual(remote, [], f"{asset.name} has external CSS fetch: {remote}")

    def test_index_html_references_all_vendored_assets_and_no_extra_files(self):
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        manifest = json.loads((VENDOR_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
        assets = manifest["assets"]
        expected_files = {"tailwind.min.css", "highlight-github.min.css", "marked.min.js", "purify.min.js", "highlight.min.js"}
        self.assertEqual({item["file"] for item in assets}, expected_files)
        disk_files = {p.name for p in VENDOR_DIR.iterdir() if p.is_file()}
        self.assertEqual(disk_files, expected_files | {"MANIFEST.json"})
        for item in assets:
            self.assertIn(f"/vendor/{item['file']}", html)

    def test_manifest_sha256_and_offline_hygiene(self):
        manifest = json.loads((VENDOR_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
        for item in manifest["assets"]:
            asset_path = VENDOR_DIR / item["file"]
            self.assertTrue(asset_path.is_file(), f"missing vendor asset: {asset_path}")
            raw = asset_path.read_bytes()
            self.assertEqual(len(raw), item["bytes"])
            self.assertEqual(hashlib.sha256(raw).hexdigest(), item["sha256"])
            text = raw.decode("utf-8")
            self.assertNotIn("sourceMappingURL=", text, f"{item['file']} has dangling sourceMappingURL")
            remote_css = re.findall(r"""(?:@import|url\()\s*["']?(?:https?:)?//[^)"'\s]+""", text, re.I)
            self.assertEqual(remote_css, [], f"{item['file']} has remote CSS fetch: {remote_css}")
            self.assertIsNone(build_portable.SECRET.search(raw), f"{item['file']} tripped portable secret scan")

    def test_fastapi_serves_all_vendor_assets_with_200(self):
        manifest = json.loads((VENDOR_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
        client = TestClient(main.app)
        for item in manifest["assets"]:
            resp = client.get(f"/vendor/{item['file']}")
            self.assertEqual(resp.status_code, 200, item["file"])
            self.assertEqual(resp.content, (VENDOR_DIR / item["file"]).read_bytes())
            ctype = resp.headers.get("content-type", "").lower()
            if item["file"].endswith(".css"):
                self.assertIn("text/css", ctype)
            else:
                self.assertIn("javascript", ctype)

    def test_portable_build_includes_and_scans_web_vendor(self):
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory) / "stage"
            build_portable.copy_entry(WEB_DIR, stage / "web")
            count = build_portable.scan(stage)
            self.assertGreaterEqual(count, 6)
            self.assertTrue((stage / "web" / "vendor" / "MANIFEST.json").is_file())
            manifest = json.loads((VENDOR_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
            for item in manifest["assets"]:
                self.assertTrue((stage / "web" / "vendor" / item["file"]).is_file())

    def test_vendored_js_runtime_api_compatibility(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const ctx = { console, setTimeout, clearTimeout };
ctx.window = ctx;
ctx.self = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync('web/vendor/marked.min.js', 'utf8'), ctx);
vm.runInContext(fs.readFileSync('web/vendor/highlight.min.js', 'utf8'), ctx);
vm.runInContext(fs.readFileSync('web/vendor/purify.min.js', 'utf8'), ctx);
ctx.marked.setOptions({ gfm: true, breaks: true });
const html = ctx.marked.parse('**offline**\n\n```python\ndef f(): return 1\n```');
if (!html.includes('<strong>offline</strong>') || !html.includes('language-python')) {
  throw new Error('marked render mismatch: ' + html);
}
const fakeBlock = {
  className: 'language-python',
  textContent: 'def f(): return 1',
  innerHTML: '',
  parentNode: null,
  children: [],
  childNodes: [],
  dataset: {},
  classList: {
    _set: new Set(['language-python']),
    add(...items) { items.forEach(i => this._set.add(i)); },
    contains(i) { return this._set.has(i); },
  },
  getAttribute() { return null; },
  setAttribute() {},
};
ctx.hljs.highlightElement(fakeBlock);
if (!fakeBlock.innerHTML.includes('hljs-keyword')) {
  throw new Error('hljs.highlightElement mismatch: ' + fakeBlock.innerHTML);
}
if (!ctx.DOMPurify || ctx.DOMPurify.version !== '3.2.7' || typeof ctx.DOMPurify !== 'function') {
  throw new Error('DOMPurify factory export missing or version mismatch');
}
"""
        result = subprocess.run(
            ["node", "-e", script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
