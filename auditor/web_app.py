"""Serve the FHIR Bundle audit page on this computer."""

import argparse
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import urlsplit

from fhir_auditor import audit_bundle, to_operation_outcome
from fhir_json import loads as loads_fhir


WEB_DIR = Path(__file__).with_name("web")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
MAX_BUNDLE_BYTES = 50 * 1024 * 1024


class AuditHandler(BaseHTTPRequestHandler):
    def send_body(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # The browser can cancel a request when the user selects another file.
            pass

    def send_json(self, status, payload):
        self.send_body(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/config":
            self.send_json(200, {"max_bundle_bytes": MAX_BUNDLE_BYTES})
            return
        asset = ASSETS.get(path)
        if asset is None:
            self.send_json(404, {"error": "未找到页面。"})
            return
        filename, content_type = asset
        self.send_body(200, (WEB_DIR / filename).read_bytes(), content_type)

    def do_POST(self):
        if urlsplit(self.path).path != "/api/audit":
            self.send_json(404, {"error": "未找到审计接口。"})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "请选择 JSON 格式的 FHIR Bundle。"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self.send_json(411, {"error": "无法读取文件大小，请重新选择文件。"})
            return
        if length > MAX_BUNDLE_BYTES:
            self.send_json(413, {"error": "文件超过 50 MiB 的本地上传上限。"})
            return
        if length <= 0:
            self.send_json(400, {"error": "文件为空，请选择有效的 Bundle。"})
            return

        try:
            bundle = loads_fhir(self.rfile.read(length))
        except json.JSONDecodeError as exc:
            self.send_json(400, {"error": f"无法解析 JSON。请检查第 {exc.lineno} 行、第 {exc.colno} 列。"})
            return
        except (UnicodeDecodeError, RecursionError):
            self.send_json(400, {"error": "无法读取此 JSON 文件。请检查文件编码和结构。"})
            return
        try:
            findings = audit_bundle(bundle)
        except ValueError as exc:
            self.send_json(422, {"error": f"文件无法作为 FHIR Bundle 审计。{exc}"})
            return

        resources = [entry["resource"] for entry in bundle.get("entry", []) if "resource" in entry]
        self.send_json(200, {
            "resource_count": len(resources),
            "observation_count": sum(resource.get("resourceType") == "Observation" for resource in resources),
            "findings": [asdict(finding) for finding in findings],
            "operation_outcome": to_operation_outcome(findings),
        })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="Local TCP port (default: 8765)")
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), AuditHandler)
    except (OSError, OverflowError) as exc:
        parser.error(str(exc))
    with server:
        print(f"FHIR Bundle Auditor is running at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
