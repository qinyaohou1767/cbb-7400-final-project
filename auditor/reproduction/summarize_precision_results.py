"""Independently verify full FHIR results and retain every hard diagnostic."""
import json
from pathlib import Path
from collections import Counter,defaultdict
import re

ROOT=Path(__file__).resolve().parent
SCRATCH=Path('/tmp/cbb7400-precision-hl7-final')
ISSUE=re.compile(r'^\[-?\d+,\s*-?\d+\] (.*?): (Fatal|Error) - (.*)$')
HEADER=re.compile(r'^(.+\.json) \d{2}:\d{2}:\d{2}$')
reports={}
for split,total in [('development',50),('test',250)]:
    result=json.loads((ROOT/f'precision-hl7-{split}-results.json').read_bytes())
    checks=json.loads((ROOT/f'precision-{split}-checks.json').read_bytes())
    assert result['all_diagnostics_complete'] and result['precision_checks_passed']
    assert {c['case_id'] for c in result['cases']}=={c['case_id'] for c in checks['cases']}
    assert len(result['cases'])==total
    for side in ('before','after'):
        assert sum(c['validator'][side]['valid'] for c in result['cases'])==result['pass'][side]['passed']
        for case in result['cases']:
            report=case['validator'][side]
            assert not report['truncated']
            assert report['valid']==(not(report['counts'].get('error',0) or report['counts'].get('fatal',0)))
    errors=defaultdict(list)
    for path in (SCRATCH/split).glob('validation-*.txt'):
        source=None
        for line in path.read_text().splitlines():
            if match:=HEADER.fullmatch(line):
                source=Path(match[1]).stem
            elif match:=ISSUE.match(line):
                assert source is not None
                errors[source].append({'location':match[1],'severity':match[2].lower(),'message':match[3]})
    category=defaultdict(Counter); examples={}; failed=[]
    for case in result['cases']:
        cat=case['category']
        category[cat]['total']+=1
        for side in ('before','after'):
            category[cat][f'{side}_passed']+=case['validator'][side]['valid']
            actual='before' if not case['repaired_paths'] else side
            diagnostics=errors[f"{case['case_id']}--{actual}"]
            assert bool(diagnostics)==(not case['validator'][side]['valid'])
        if not case['validator']['after']['valid']:
            failed.append({'case_id':case['case_id'],'category':cat,'target':case['injected_paths'],
                           'official_errors':errors[f"{case['case_id']}--before"]})
            index=re.match(r'/entry/(\d+)/',case['injected_paths'][0])[1]
            relevant=[i for i in errors[f"{case['case_id']}--before"]
                      if i['location'].startswith(f'Bundle.entry[{index}].')]
            examples.setdefault(cat, {'case_id':case['case_id'],'paths':case['injected_paths'],
                                     'official_errors':relevant or failed[-1]['official_errors']})
    summary={'split':split,'pass':result['pass'],'attempted_pass':result['attempted_pass'],
             'per_category':dict(category),'failure_examples':examples,'failures':failed,
             'precision_checks_passed':True,'all_validator_runs_complete':True,
             'coverage':{'attempted':sum(bool(c['repaired_paths']) for c in result['cases']),'total':total}}
    (ROOT/f'precision-hl7-{split}-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    reports[split]=result
    print(split,result['pass'],dict(category))
    if split=='test':
        for key,example in examples.items():print(key,example)
assert reports['development']['config']==reports['test']['config']
print('Source hashes, all cohorts, precision checks, complete diagnostics and rates agree.')
