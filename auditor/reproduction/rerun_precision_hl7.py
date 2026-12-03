"""Verify precision-aware frozen mutations, then fully validate paired E8 cases."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile
from decimal import Decimal

PROJECT = Path('/Users/phoebep/Documents/CBB7400/final project')
sys.path.insert(0, str(PROJECT / 'auditor'))
from fhir_json import loads, dumps
from fhir_repair import repair_bundle
from evaluate import make_variant
from evaluate_experiment_7 import apply_case
from revalidate_experiment_8_hl7 import parse_outcomes
from validate_development_baseline import FLAGS as BASE_FLAGS, JAR_SHA256, US_CORE_SHA256

FLAGS = [flag for flag in BASE_FLAGS if flag != "-show-message-ids"] + ["-level", "errors"]

ROOT = Path(__file__).resolve().parent
DATA = PROJECT / 'experiment-prep'
JAR = Path('/tmp/cbb7400-validator.UBRFPf/validator_cli.jar')
US_CORE = Path('/tmp/cbb7400-e8-hl7/us-core-6.1.0.tgz')
JAVA_HOME = Path('/tmp/cbb7400-validator.UBRFPf/java-home')
DEFS = ROOT / 'definitions'
SCRATCH = Path('/tmp/cbb7400-precision-hl7-final')


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def differences(a, b, path=''):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(a.keys() | b.keys()):
            pointer = path + '/' + key.replace('~', '~0').replace('/', '~1')
            if key not in a or key not in b:
                yield pointer
            else:
                yield from differences(a[key], b[key], pointer)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for index, (left, right) in enumerate(zip(a,b)):
            yield from differences(left,right,path+'/'+str(index))
    elif isinstance(a, Decimal) or isinstance(b, Decimal):
        if not (isinstance(a,Decimal) and isinstance(b,Decimal) and a.as_tuple()==b.as_tuple()):
            yield path
    elif type(a) is not type(b) or a != b:
        yield path


def stage(split, config):
    prior = json.loads((DATA/'experiment-8'/f'{split}-results.json').read_bytes())
    manifest = json.loads((DATA/'patient_split.json').read_bytes())
    assert digest(DATA/'patient_split.json') == prior['inputs']['manifest_sha256']
    assert digest(DATA/'synthea-r4.zip') == prior['inputs']['archive_sha256']
    patients={p['patient_id']:p for p in manifest['patients'] if p['split']==split}
    labels=[]
    for filename, mutate in [(f'{split}_cases.jsonl',make_variant),
                             (f'experiment-7/{split}-cases.jsonl',apply_case)]:
        assert digest(DATA/filename)==prior['inputs']['label_sha256'][filename]
        labels.extend((json.loads(line),mutate) for line in (DATA/filename).read_bytes().splitlines())
    old={r['case_id']:r for r in prior['case_results']}
    assert len(labels)==(50 if split=='development' else 250)
    assert {c['case_id'] for c,_ in labels}==old.keys()
    directory=SCRATCH/split
    directory.mkdir(parents=True,exist_ok=True)
    jobs={}; checks=[]
    with ZipFile(DATA/'synthea-r4.zip') as archive:
        for case, mutate in labels:
            p=patients[case['patient_id']]
            raw=archive.read(p['archive_member'])
            assert sha256(raw).hexdigest()==p['bundle_sha256']==case['source_bundle_sha256']
            original=loads(raw)
            assert not list(differences(original,loads(dumps(original))))
            assert not repair_bundle(original).applied
            before=mutate(raw,case)
            expected=sorted(e['path'] for e in case['changes'])
            assert sorted(differences(original,before))==expected
            result=repair_bundle(before)
            applied=json.loads(json.dumps(result.applied))
            assert applied==old[case['case_id']]['applied']
            actual=sorted(differences(before,result.bundle))
            assert actual==sorted(r['json_pointer'] for r in applied)
            assert not result.failed
            if applied:
                assert not list(differences(original,result.bundle))
            sides={'before':before}
            if applied:sides['after']=result.bundle
            check={'case_id':case['case_id'],'category':case['expected_issue']['category'],
                   'patient_id':case['patient_id'],'injected_paths':expected,
                   'repaired_paths':actual,'exact':bool(applied),'validator':{}}
            checks.append(check)
            for side,bundle in sides.items():
                path=directory/f"{case['case_id']}--{side}.json"
                encoded=dumps(bundle).encode()
                assert not list(differences(bundle,loads(encoded)))
                path.write_bytes(encoded)
                jobs[str(path)]={'case_id':case['case_id'],'side':side,'category':check['category'],
                                 'pointer':case['expected_issue']['primary_json_pointer'],
                                 'entries':len(bundle['entry']),'sha256':sha256(encoded).hexdigest()}
    (ROOT/f'precision-{split}-checks.json').write_text(json.dumps({
        'split':split,'source_hashes':config,'variants':len(checks),
        'all_field_and_decimal_precision_checks_passed':True,'cases':checks},indent=2)+'\n')
    print(split,len(checks),'precision-aware field checks passed.',flush=True)
    return jobs,checks


def validate(batch, config):
    key=sha256(json.dumps(batch,sort_keys=True).encode()).hexdigest()[:16]
    directory=Path(next(iter(batch))).parent
    output=directory/f'validation-{key}.txt'
    checkpoint=output.with_suffix('.json')
    log=output.with_suffix('.log')
    if checkpoint.exists():
        prior=json.loads(checkpoint.read_bytes())
        assert prior['config']==config and prior['jobs']==batch
        return prior['reports']
    command=['java','-Xmx2100m','-XX:ActiveProcessorCount=2',f'-Duser.home={JAVA_HOME}',
             '-jar',str(JAR),*FLAGS,'-ig',str(US_CORE),'-ig',str(DEFS),
             '-output-style','compact','-output',str(output),*batch]
    with log.open('wb') as stream:
        run=subprocess.run(command,stdout=stream,stderr=subprocess.STDOUT,timeout=2400)
    if run.returncode not in (0,1) or not output.exists():
        raise RuntimeError(f'Validator did not complete. See {log}')
    version=log.read_text().splitlines()[0]
    assert 'Version 7.0.8' in version
    reports=parse_outcomes(output,batch,version)
    assert all(not r['truncated'] for r in reports.values())
    text=output.read_text()
    assert 'Returned validation messages may be incomplete or inaccurate' not in text
    checkpoint.write_text(json.dumps({'config':config,'jobs':batch,'reports':reports},indent=2)+'\n')
    return reports


def run(split):
    assert digest(JAR)==JAR_SHA256 and digest(US_CORE)==US_CORE_SHA256
    config={p.name:digest(p) for p in [*sorted((PROJECT/'auditor').glob('*.py')),
                                     *sorted(DEFS.glob('*.json')),Path(__file__)]}
    if split=='test':
        dev=json.loads((ROOT/'precision-hl7-development-results.json').read_bytes())
        assert dev['config']==config and dev['precision_checks_passed'] and dev['incorrect_repairs']==0
    jobs,checks=stage(split,config)
    batches=[]; batch={}; count=0
    for path,job in sorted(jobs.items(),key=lambda item:item[1]['entries'],reverse=True):
        if batch and (count+job['entries']>7000 or len(batch)>=8):
            batches.append(batch); batch={}; count=0
        batch[path]=job; count+=job['entries']
    if batch:batches.append(batch)
    reports={}
    print(split,len(jobs),'full inputs',len(batches),'batches',flush=True)
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(validate,b,config) for b in batches]
        for future in as_completed(futures):
            reports.update(future.result())
            print(split,len(reports),'/',len(jobs),'full inputs completed',flush=True)
    by_id={c['case_id']:c for c in checks}
    for path,job in jobs.items():
        by_id[job['case_id']]['validator'][job['side']]=reports[path]
    for c in checks:
        if not c['repaired_paths']:c['validator']['after']=c['validator']['before']
    def rates(cohort):
        return {s:{'passed':sum(c['validator'][s]['valid'] for c in cohort),'total':len(cohort)}
                for s in ('before','after')}
    result={'split':split,'config':config,'precision_checks_passed':True,'incorrect_repairs':0,
            'validator_flags':FLAGS,'pass':rates(checks),
            'attempted_pass':rates([c for c in checks if c['repaired_paths']]),
            'distinct_inputs':len(jobs),'all_diagnostics_complete':True,'cases':checks}
    (ROOT/f'precision-hl7-{split}-results.json').write_text(json.dumps(result,indent=2)+'\n')
    print(split,result['pass'],flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('split',choices=['development','test'])
    run(parser.parse_args().split)
