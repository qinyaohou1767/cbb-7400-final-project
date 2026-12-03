"""Reproduce the source-evidence checks for saved background duplicate alerts.

This is a Codex/LLM-assisted review of exported source records, not clinical or
human-expert adjudication. The script checks record equality and linked report
context; it cannot establish the original measurement intent. It writes a new
JSON file and never modifies source records, detectors or archived results.
"""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import re
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'auditor'))
from fhir_json import loads

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def freeze(value):
    if isinstance(value, Decimal):
        return ('Decimal', value.as_tuple())
    if isinstance(value, dict):
        return ('dict', tuple((k,freeze(v)) for k,v in sorted(value.items())))
    if isinstance(value, list):
        return ('list', tuple(map(freeze,value)))
    return (type(value).__name__,value)

def result(resource):
    return {k:v for k,v in resource.items() if k.startswith('value')}

def obs_summary(entry, index):
    resource=entry['resource']
    return {
        'entry_index':index, 'full_url':entry.get('fullUrl'),
        'resource_id':resource.get('id'),
        **{k:resource.get(k) for k in ['status','category','code','subject','encounter','specimen',
                                     'identifier','basedOn','partOf','effectiveDateTime','issued','method','device']},
        'result':result(resource),
    }

def report_summary(entry,index):
    resource=entry['resource']
    return {'entry_index':index,'full_url':entry.get('fullUrl'),'resource_id':resource.get('id'),
            **{k:resource.get(k) for k in ['code','status','subject','encounter','effectiveDateTime','issued',
                                         'identifier','basedOn','specimen']},
            'result_references':[i.get('reference') for i in resource.get('result',[]) if isinstance(i,dict)]}

def display_path(path):
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path.resolve())

def decimal_json(value):
    if isinstance(value,Decimal):
        return str(value)
    raise TypeError(f'Unsupported evidence value: {type(value).__name__}')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--study-dir',type=Path,default=ROOT/'experiment-prep/current-version',
                        help='Directory containing the saved development/test detection results')
    parser.add_argument('--archive',type=Path,default=ROOT/'experiment-prep/synthea-r4.zip',
                        help='Frozen Synthea source ZIP; checksum must match detection results')
    parser.add_argument('--splits',nargs='+',choices=('development','test'),default=['development','test'])
    parser.add_argument('--output',type=Path,help='New evidence JSON path (default: study-dir/background-review.json)')
    args=parser.parse_args()
    splits=args.splits
    if len(splits)!=len(set(splits)):
        parser.error('Each split may be selected only once.')
    output=args.output or args.study_dir/'background-review.json'
    if output.exists():
        parser.error('Output exists; choose a new --output path to preserve archived evidence.')
    archive_path=args.archive
    archive_hash=sha(archive_path.read_bytes())
    results_hashes={}
    reviews=[]
    split_counts={}
    groups={}
    with ZipFile(archive_path) as archive:
        for split in splits:
            path=args.study_dir/f'{split}-results.json'
            raw=path.read_bytes()
            detection=json.loads(raw)
            assert detection['split']==split
            assert detection['archive_sha256']==archive_hash
            results_hashes[display_path(path)]=sha(raw)
            expected=detection['background']['finding_count']
            before=len(reviews)
            for control in detection['background']['controls']:
                if not control['findings']:
                    continue
                raw_bundle=archive.read(control['source_bundle'])
                assert sha(raw_bundle)==control['source_bundle_sha256']
                bundle=loads(raw_bundle)
                entries=bundle['entry']
                indexed={e.get('fullUrl'):i for i,e in enumerate(entries) if e.get('fullUrl')}
                reports_by_target=defaultdict(list)
                for i,entry in enumerate(entries):
                    resource=entry.get('resource',{})
                    if resource.get('resourceType')=='DiagnosticReport':
                        for ref in resource.get('result',[]):
                            if isinstance(ref,dict) and ref.get('reference'):
                                reports_by_target[ref['reference']].append(i)
                for finding in control['findings']:
                    assert finding['category']=='duplicate_observation'
                    later=int(re.fullmatch(r'/entry/(\d+)/resource',finding['json_pointer'])[1])
                    earlier=int(re.search(r'Bundle.entry\[(\d+)\]',finding['explanation'])[1])
                    assert earlier<later
                    a,b=entries[earlier],entries[later]
                    assert b.get('fullUrl')==finding['resource_full_url']
                    ra,rb=a['resource'],b['resource']
                    ca={k:v for k,v in ra.items() if k not in {'id','meta','text'}}
                    cb={k:v for k,v in rb.items() if k not in {'id','meta','text'}}
                    identical=freeze(ca)==freeze(cb)
                    assert identical
                    differences=[k for k in sorted(set(ra)|set(rb)) if freeze(ra.get(k))!=freeze(rb.get(k))]
                    inbound_a=reports_by_target[a['fullUrl']]
                    inbound_b=reports_by_target[b['fullUrl']]
                    panel_distinct=bool(inbound_a and inbound_b and set(inbound_a)!=set(inbound_b))
                    group_key=(split,control['patient_id'],ra.get('effectiveDateTime'),
                               ra.get('encounter',{}).get('reference'),tuple(inbound_a),tuple(inbound_b))
                    if group_key not in groups:
                        # Compare all common analytes in the linked report pair,
                        # including source results that did not trigger alerts.
                        overlap=[]
                        for ia in inbound_a:
                            for ib in inbound_b:
                                def members(report_index):
                                    out={}
                                    for ref in entries[report_index]['resource'].get('result',[]):
                                        target=ref.get('reference') if isinstance(ref,dict) else None
                                        if target not in indexed: continue
                                        entry_index=indexed[target]; resource=entries[entry_index].get('resource',{})
                                        codings=resource.get('code',{}).get('coding',[])
                                        if not codings: continue
                                        coding=codings[0]
                                        out[(coding.get('system'),coding.get('code'))]=(entry_index,resource,coding)
                                    return out
                                ma,mb=members(ia),members(ib)
                                for code in sorted(set(ma)&set(mb)):
                                    ja,oa,coding=ma[code];jb,ob,_=mb[code]
                                    overlap.append({'earlier_report_entry':ia,'later_report_entry':ib,
                                                    'coding':coding,'earlier_observation_entry':ja,'later_observation_entry':jb,
                                                    'earlier_result':result(oa),'later_result':result(ob),
                                                    'result_equal_with_decimal_precision':freeze(result(oa))==freeze(result(ob))})
                        groups[group_key]={
                            'group_id':f'{split}-background-{sum(g[0]==split for g in groups)+1:02d}',
                            'split':split,'patient_id':control['patient_id'],'source_bundle':control['source_bundle'],
                            'source_bundle_sha256':control['source_bundle_sha256'],
                            'effective_date_time':ra.get('effectiveDateTime'),'encounter':ra.get('encounter'),
                            'earlier_reports':[report_summary(entries[i],i) for i in inbound_a],
                            'later_reports':[report_summary(entries[i],i) for i in inbound_b],
                            'different_report_membership':panel_distinct,
                            'common_report_analytes':overlap,
                            'alert_count':0,'alert_json_pointers':[],
                        }
                    group=groups[group_key]
                    group['alert_count']+=1
                    group['alert_json_pointers'].append(finding['json_pointer'])
                    assessment=('ambiguous_shared_panel_component' if panel_distinct else
                                'candidate_repeated_source_measurement_unconfirmed')
                    reason=(
                        'The pair has exactly equal clinical Observation payloads, including code, result, exact effective/issued time, '
                        'subject and encounter. The two resources are linked from distinct DiagnosticReports. This is consistent '
                        'with repeated shared panel components, but the Bundle alone does not establish whether the same measurement '
                        'was exported twice or two intended panel results coincided. Report membership is not part of the detector key.'
                        if panel_distinct else
                        'The pair has exactly equal clinical Observation payloads and distinct resource identities. This supports '
                        'a repeated-source-record candidate, but measurement provenance is insufficient to exclude an intentional '
                        'same-time repeat. No clinical adjudication has been performed.'
                    )
                    reviews.append({
                        'review_id':f'{split}-background-alert-{len(reviews)-before+1:02d}',
                        'group_id':group['group_id'],'split':split,'patient_id':control['patient_id'],
                        'source_bundle':control['source_bundle'],'source_bundle_sha256':control['source_bundle_sha256'],
                        'finding':finding,
                        'earlier':obs_summary(a,earlier),'later':obs_summary(b,later),
                        'resource_top_level_differing_fields':differences,
                        'clinical_payload_equal_excluding_id_meta_text':identical,
                        'clinical_payload_precision_hash':sha(repr(freeze(ca)).encode()),
                        'same_meta':freeze(ra.get('meta'))==freeze(rb.get('meta')),
                        'same_narrative':freeze(ra.get('text'))==freeze(rb.get('text')),
                        'different_full_urls':a['fullUrl']!=b['fullUrl'],
                        'measurement_identifiers_present':bool(ra.get('identifier') or rb.get('identifier')),
                        'specimen_references_present':bool(ra.get('specimen') or rb.get('specimen')),
                        'earlier_report_entries':inbound_a,'later_report_entries':inbound_b,
                        'assessment':assessment,'assessment_reason':reason,
                        'source_evidence_review_status':'complete',
                        'clinical_confirmation_status':'unresolved; no independent human adjudication',
                        'ground_truth_classification':None,
                        'proposed_disposition':'retain both records; verify generator/source measurement and report provenance before merging or removing',
                    })
            assert len(reviews)-before==expected
            split_counts[split]={'background_alerts':expected,'source_evidence_reviews_completed':len(reviews)-before,
                                 'patient_bundles_with_alerts':detection['background']['bundles_with_findings'],
                                 'all_original_bundles':detection['background']['original_bundle_count'],
                                 'clinical_confirmation_unresolved':expected}
    report={
        'review_type':'Codex LLM-assisted source-evidence review; not clinical or human-expert adjudication',
        'created_utc':datetime.now(timezone.utc).isoformat(),
        'scope':'Unmodified frozen development/test source Bundles only; reserve data not accessed. No data or detector changes.',
        'method':'Read each saved finding, resolve its earlier/later zero-based entry indexes in the checksummed source ZIP member, '
                 'independently compare all clinical payload fields preserving Decimal tuples, and inspect linked DiagnosticReport result membership '
                 'and all common report analytes. Source resource IDs identify records, not independent measurement provenance.',
        'decimal_representation':'FHIR Decimal values in this evidence JSON are encoded as strings to retain all source digits and exponent.',
        'source_archive_sha256':archive_hash,
        'detection_results_sha256':results_hashes,
        'analysis_script_sha256':sha(Path(__file__).read_bytes()),
        'fhir_json_source_sha256':sha((ROOT/'auditor/fhir_json.py').read_bytes()),
        'split_summary':split_counts,
        'grouped_summary':list(groups.values()),
        'assessment_counts':dict(Counter(review['assessment'] for review in reviews)),
        'conclusions':{
            'all_alerts_reviewed_against_source':True,
            'all_flagged_pairs_have_exactly_equal_clinical_payloads':all(r['clinical_payload_equal_excluding_id_meta_text'] for r in reviews),
            'background_true_error_rate':None,'background_false_positive_rate':None,
            'interpretation':'Exact repeated payloads substantiate the narrowly defined detector match. Different linked panels and absent '
                             'measurement provenance leave the clinical meaning unresolved. Counts are background alerts, not confirmed '
                             'clinical errors or labeled false positives. No automatic deduplication is justified by this review.',
        },
        'reviews':reviews,
    }
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('x',encoding='utf-8') as target:
        json.dump(report,target,ensure_ascii=False,indent=2,default=decimal_json)
        target.write('\n')
    print(json.dumps({'path':str(output),'reviewed':len(reviews),'groups':len(groups),'assessments':report['assessment_counts'],'splits':split_counts},indent=2))

if __name__=='__main__':
    main()
