"""Verify archived development demo exports through the actual HTTP handler."""
import argparse
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Thread

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'auditor'))
from fhir_auditor import audit_bundle,to_operation_outcome
from fhir_json import loads
from web_app import AuditHandler

class QuietHandler(AuditHandler):
    def log_message(self,*_args):
        pass

def digest(raw):
    return sha256(raw).hexdigest()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--demo-dir',type=Path,default=ROOT/'demo',help='Development demo directory with manifest and saved outcomes')
    parser.add_argument('--report',type=Path,default=ROOT/'experiment-prep/current-version/demo-http-regression.json',
                        help='New evidence JSON path; existing files are never replaced')
    args=parser.parse_args()
    output=args.report
    if output.exists():
        parser.error('Report exists; choose a new --report path to preserve archived evidence.')
    manifest_path=args.demo_dir/'manifest.json'
    manifest_bytes=manifest_path.read_bytes()
    manifest=json.loads(manifest_bytes)
    assert manifest['split']=='development'
    sources=[ROOT/'auditor/web_app.py',ROOT/'auditor/fhir_auditor.py',ROOT/'auditor/fhir_json.py',
             ROOT/'auditor/observation_rules.py',ROOT/'auditor/data/observation-rule-policy.json',
             ROOT/'auditor/data/rxnorm-rxcuis.txt.gz',ROOT/'auditor/data/rxnorm-source.json',
             *sorted((ROOT/'auditor/web').glob('*'))]
    hashes={str(p.relative_to(ROOT)):digest(p.read_bytes()) for p in sources if p.is_file()}
    for path,expected in manifest['source_hashes'].items():
        assert digest((ROOT/path).read_bytes())==expected,path
    cases=[manifest['original'],*manifest['demos']]
    assert len(cases)==14
    report={'scope':'Actual loopback AuditHandler HTTP uploads for all 13 frozen development demo variants plus original. No browser or app launches.',
            'created_utc':datetime.now(timezone.utc).isoformat(),
            'source_hashes':hashes,'manifest_sha256':digest(manifest_bytes),
            'analysis_script_sha256':digest(Path(__file__).read_bytes()),'cases':[]}
    server=ThreadingHTTPServer(('127.0.0.1',0),QuietHandler)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        for case in cases:
            path=args.demo_dir/case['file'];raw=path.read_bytes()
            assert digest(raw)==case['sha256'],case['file']
            bundle=loads(raw)
            findings=audit_bundle(bundle)
            expected_findings=[asdict(f) for f in findings]
            assert expected_findings==case['findings'],case['file']
            expected_outcome=to_operation_outcome(findings)
            outcome_path=path.with_name(path.stem+'-outcome.json')
            saved_outcome_hash=None
            if case.get('category'):
                outcome_bytes=outcome_path.read_bytes()
                assert json.loads(outcome_bytes)==expected_outcome,case['file']
                saved_outcome_hash=digest(outcome_bytes)
            connection=HTTPConnection('127.0.0.1',server.server_port,timeout=20)
            try:
                connection.request('POST','/api/audit',body=raw,headers={'Content-Type':'application/json'})
                response=connection.getresponse();status=response.status;payload=response.read()
            finally:
                connection.close()
            assert status==200,(case['file'],status,payload)
            data=json.loads(payload)
            assert data['findings']==expected_findings,case['file']
            assert data['operation_outcome']==expected_outcome,case['file']
            resources=[e['resource'] for e in bundle.get('entry',[]) if 'resource' in e]
            assert data['resource_count']==len(resources)
            assert data['observation_count']==sum(r.get('resourceType')=='Observation' for r in resources)
            report['cases'].append({'file':case['file'],'case_id':case.get('case_id'),
                                    'category':case.get('category'),'input_bytes':len(raw),'input_sha256':digest(raw),
                                    'saved_operation_outcome_sha256':saved_outcome_hash,
                                    'http_status':status,'resource_count':data['resource_count'],
                                    'observation_count':data['observation_count'],'finding_count':len(data['findings']),
                                    'finding_categories':[f['category'] for f in data['findings']],
                                    'findings_match_manifest_and_direct_auditor':True,
                                    'operation_outcome_matches_direct_auditor':True,
                                    'operation_outcome_matches_saved_export':True if saved_outcome_hash else None,
                                    'response_sha256':digest(payload)})
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)
    for name,expected in hashes.items():
        assert digest((ROOT/name).read_bytes())==expected,name
    assert digest(manifest_path.read_bytes())==report['manifest_sha256']
    report['success']=True
    report['case_count']=len(report['cases'])
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('x',encoding='utf-8') as target:
        json.dump(report,target,ensure_ascii=False,indent=2);target.write('\n')
    print(json.dumps({'path':str(output),'success':True,'cases':report['case_count']},indent=2))

if __name__=='__main__':main()
