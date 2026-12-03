"""Run real upload/render/download checks in an isolated local headless Chrome.

Uses only Python's standard library and an existing Chrome executable. The test
server adds error listeners before the unchanged production app.js source.
No user's browser profile is opened.
"""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Thread
from urllib.parse import urlsplit

from fhir_auditor import audit_bundle, to_operation_outcome
from fhir_json import dumps as dumps_fhir
from test_web_app import mixed_bundle, new_rules_bundle
from web_app import AuditHandler, WEB_DIR


CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
HTML = b'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/__regression.css"><script src="/__regression.js" defer></script></head><body><pre id="evidence">Running browser checks...</pre><iframe id="app" src="/"></iframe></body></html>'''
CSS = b'body{margin:0}iframe{display:block;width:100%;height:1800px;border:0}body.mobile iframe{width:390px}#evidence{margin:0;height:40px;overflow:auto;white-space:pre-wrap;font:12px monospace}'
JAVASCRIPT = r'''
"use strict";
(async () => {
  const evidence = {tests:[], errors:[], viewport: {outer: innerWidth}};
  const output = document.querySelector("#evidence");
  const frame = document.querySelector("#app");
  function check(condition, message) { if (!condition) throw new Error(message); }
  async function until(predicate) {
    for (let i=0; i<300; i++) {
      if (predicate()) return;
      await new Promise(resolve=>setTimeout(resolve,20));
    }
    throw new Error("Timed out waiting for UI state");
  }
  function canonical(value) {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === "object") return Object.fromEntries(Object.keys(value).sort().map(key=>[key,canonical(value[key])]));
    return value;
  }
  try {
    await until(()=>frame.contentDocument && frame.contentDocument.querySelector("#run-audit") && typeof frame.contentWindow.chooseFile === "function");
    const doc=frame.contentDocument, win=frame.contentWindow;
    evidence.viewport.application=win.innerWidth;
    const fixture = await (await fetch("/__fixtures")).json();
    async function upload(source, name) {
      const input=doc.querySelector("#bundle-file");
      const transfer=new win.DataTransfer();
      transfer.items.add(new win.File([source],name,{type:"application/json"}));
      input.files=transfer.files;
      input.dispatchEvent(new win.Event("change",{bubbles:true}));
      check(!doc.querySelector("#run-audit").disabled,"Audit button did not enable after file selection");
      doc.querySelector("#run-audit").click();
      await until(()=>doc.querySelector(".results").getAttribute("aria-busy")==="false");
    }
    async function success(source, expected, name) {
      await upload(source,name+".json");
      check(doc.querySelector("#upload-error").hidden,"Valid upload showed an error");
      check(!doc.querySelector("#result-data").hidden,"Results did not appear");
      const cards=[...doc.querySelectorAll("details.finding")];
      check(cards.length===expected.categories.length,"Rendered finding count differs from auditor");
      check(JSON.stringify(cards.map(c=>c.dataset.category).sort())===JSON.stringify([...expected.categories].sort()),"Rendered categories differ from auditor");
      check(cards.every(c=>!c.querySelector(".finding-name").textContent.includes("_")),"A rule is missing its user-facing label");
      const link=doc.querySelector("#download-outcome");
      check(!link.hidden && link.download===name+".operation-outcome.json","Outcome download unavailable or misnamed");
      const downloaded=await (await fetch(link.href)).json();
      check(JSON.stringify(canonical(downloaded))===JSON.stringify(canonical(expected.outcome)),"Downloaded outcome differs from direct auditor output");
      check(doc.documentElement.scrollWidth<=doc.documentElement.clientWidth,"Application has horizontal overflow");
      evidence.tests.push({name, finding_count:cards.length, categories:cards.map(c=>c.dataset.category),download_matches:true,horizontal_overflow:false});
    }
    await success(fixture.mixed.source,fixture.mixed,"medication-encounter");
    await success(fixture.new_rules.source,fixture.new_rules,"new-observation-rules");
    await success(fixture.empty.source,fixture.empty,"empty-bundle");
    check(!doc.querySelector("#no-findings").hidden,"No-findings state did not appear");
    await upload('{"broken":',"invalid.json");
    check(!doc.querySelector("#upload-error").hidden,"Malformed JSON did not show error");
    check(doc.querySelector("#download-outcome").hidden,"Stale download remained after invalid upload");
    check(doc.querySelector("#result-data").hidden,"Stale results remained after invalid upload");
    evidence.tests.push({name:"invalid-json", error_shown:true,stale_results_cleared:true});
    await success(fixture.new_rules.source,fixture.new_rules,"recovery");
    evidence.errors=win.__testPageErrors || [];
    check(evidence.errors.length===0,"Page error or unhandled promise rejection");
    const urls=win.performance.getEntriesByType("resource").map(entry=>entry.name);
    evidence.off_origin_requests=urls.filter(url=>new URL(url,location.href).origin!==location.origin);
    check(evidence.off_origin_requests.length===0,"Application made an off-origin request");
    evidence.success=true;
  } catch(error) {
    evidence.success=false;
    evidence.errors.push(String(error.stack || error));
  }
  output.textContent=JSON.stringify(evidence);
  output.dataset.complete="true";
})();
'''


class RegressionHandler(AuditHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/__regression":
            page = HTML.replace(b"<body>", b'<body class="mobile">') if "width=390" in self.path else HTML
            # Only the test parent allows reading the same-origin Blob for parity;
            # the embedded production page retains its original CSP.
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self' blob:; object-src 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(page)
        elif path == "/__regression.css":
            self.send_body(200, CSS, "text/css; charset=utf-8")
        elif path == "/__regression.js":
            self.send_body(200, JAVASCRIPT.encode(), "text/javascript; charset=utf-8")
        elif self.path == "/__fixtures":
            fixtures = {"mixed": mixed_bundle(), "new_rules": new_rules_bundle(),
                        "empty": {"resourceType": "Bundle", "type": "collection", "entry": []}}
            self.send_json(200, {name: {"source": dumps_fhir(bundle),
                                      "categories": [f.category for f in audit_bundle(bundle)],
                                      "outcome": to_operation_outcome(audit_bundle(bundle))}
                                 for name, bundle in fixtures.items()})
        elif self.path == "/app.js":
            instrument = b'window.__testPageErrors=[];window.addEventListener("error",e=>window.__testPageErrors.push(e.message));window.addEventListener("unhandledrejection",e=>window.__testPageErrors.push(String(e.reason)));\n'
            self.send_body(200, instrument + (WEB_DIR / "app.js").read_bytes(), "text/javascript; charset=utf-8")
        else:
            super().do_GET()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory for evidence and screenshots")
    parser.add_argument("--chrome", type=Path, default=CHROME)
    args = parser.parse_args()
    if not args.chrome.is_file():
        parser.error("Chrome executable not found; pass --chrome")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    root = Path(__file__).resolve().parents[1]
    sources = [Path(__file__).resolve(), root / "auditor/test_web_app.py", root / "auditor/web_app.py",
               root / "auditor/fhir_auditor.py", root / "auditor/fhir_json.py", root / "auditor/observation_rules.py",
               root / "auditor/data/observation-rule-policy.json", root / "auditor/data/rxnorm-source.json",
               root / "auditor/data/rxnorm-rxcuis.txt.gz",
               *sorted((root / "auditor/web").glob("*"))]
    hashes = {str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest() for p in sources if p.is_file()}
    report = {"scope": "Real headless Chrome UI upload, rendering, invalid-input recovery, Blob download and layout checks.",
              "created_utc": datetime.now(timezone.utc).isoformat(),
              "chrome_version": subprocess.check_output([str(args.chrome), "--version"], text=True).strip(),
              "source_sha256": hashes, "runs": []}
    server = ThreadingHTTPServer(("127.0.0.1", 0), RegressionHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for width in (1280, 390):
            screenshot = (args.output_dir / f"browser-{width}.png").resolve()
            with tempfile.TemporaryDirectory(prefix="cbb7400-chrome-") as profile:
                command = [str(args.chrome), "--headless=new", "--disable-gpu", "--no-first-run",
                           "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
                           "--disable-default-apps", "--disable-extensions", "--disable-sync", "--force-device-scale-factor=1",
                           f"--user-data-dir={profile}", f"--window-size={width},1100", "--virtual-time-budget=15000",
                           f"--screenshot={screenshot}", "--dump-dom", f"http://127.0.0.1:{server.server_port}/__regression?width={width}"]
                process = subprocess.run(command, capture_output=True, text=True, timeout=45)
            (args.output_dir / f"browser-{width}.html").write_text(process.stdout, encoding="utf-8")
            (args.output_dir / f"browser-{width}.log").write_text(process.stderr, encoding="utf-8")
            match = re.search(r'<pre id="evidence"[^>]*data-complete="true"[^>]*>(.*?)</pre>', process.stdout, re.S)
            if match is None:
                result = {"success": False, "errors": ["Browser did not finish; inspect saved HTML/log"]}
            else:
                import html
                result = json.loads(html.unescape(match[1]))
            result.update({"requested_width": width, "process_exit_code": process.returncode,
                           "screenshot": screenshot.name})
            report["runs"].append(result)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    report["success"] = all(run["success"] and run["process_exit_code"] == 0 for run in report["runs"])
    with (args.output_dir / "browser-regression.json").open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(json.dumps({"success": report["success"], "runs": report["runs"]}, ensure_ascii=False))
    raise SystemExit(0 if report["success"] else 1)


if __name__ == "__main__":
    main()
