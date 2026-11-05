"""Gates for one converted dataset: BIDS validator, round trip (from the conversion report), events count, privacy,
size and file count. Writes <work>/gate_report.json and prints GATE_OK or GATE_FAIL <reasons>.

Usage: python -m fnirs_bids.gate --bids <tree> --work <work> [--validator <bids-validator-deno>]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter

from .privacy import scan_tree

VALIDATOR = '/voyager/ceph/groups/sdp190/bpinto/ieeg-nemar-20261005/env/bin/bids-validator-deno'


def run_validator(tree, exe, out_json):
    p = subprocess.run([exe, tree, '--json'], capture_output=True, text=True, timeout=7200)
    txt = p.stdout
    try:
        d = json.loads(txt[txt.find('{'):])
    except Exception:  # noqa: BLE001
        return {'parse_error': True, 'rc': p.returncode, 'stderr': p.stderr[-2000:]}
    with open(out_json, 'w') as f:
        json.dump(d, f)
    iss = d.get('issues', {}).get('issues', [])
    sev = Counter(i.get('severity') for i in iss)
    codes = Counter((i.get('severity'), i.get('code')) for i in iss)
    return {'rc': p.returncode, 'errors': sev.get('error', 0), 'warnings': sev.get('warning', 0),
            'codes': {f'{a}:{b}': n for (a, b), n in codes.most_common()},
            'schema': d.get('summary', {}).get('schemaVersion'), 'validator': d.get('summary', {}).get('validatorVersion')}


def tree_stats(tree):
    n = b = 0
    for dp, dns, fns in os.walk(tree):
        dns[:] = [x for x in dns if x not in ('.git', '.nemar')]
        for fn in fns:
            n += 1
            b += os.path.getsize(os.path.join(dp, fn))
    return n, b


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--bids', required=True)
    ap.add_argument('--work', required=True)
    ap.add_argument('--validator', default=VALIDATOR)
    a = ap.parse_args(argv)
    rep = json.load(open(os.path.join(a.work, 'conversion_report.json')))
    g = {'id': rep['id'], 'cid': rep['cid']}
    g['validator'] = run_validator(a.bids, a.validator, os.path.join(a.work, 'validator.json'))
    recs = rep['recordings']
    ok = [r for r in recs if r.get('ok')]
    g['roundtrip'] = {'n': len(recs), 'ok': len(ok), 'data_exact': sum(bool(r.get('data_exact')) for r in recs),
                      'n_times_ok': sum(bool(r.get('n_times_ok')) for r in recs),
                      'time_equal': sum(bool(r.get('time_equal')) for r in recs),
                      'mne_ok': sum(bool(r.get('mne_ok')) for r in recs)}
    g['events'] = {'expected': sum(r.get('events_expected') or 0 for r in ok),
                   'tsv': sum(r.get('events_tsv') or 0 for r in ok),
                   'src_stim_rows': sum(r.get('events_src') or 0 for r in ok),
                   'duplicate_rows': sum((r.get('events_stats') or {}).get('duplicate_rows', 0) for r in ok),
                   'placeholder_rows': sum((r.get('events_stats') or {}).get('placeholder_rows', 0) for r in ok),
                   'from_source_events_tsv': sum(r.get('events_from') == 'source_events_tsv' for r in ok)}
    warn = []
    try:
        sc = int(float(rep.get('subjects_census') or 0))
    except ValueError:
        sc = 0
    exp = rep.get('subjects_expected')
    if exp:
        if rep.get('subjects') != int(exp):
            warn.append(f"subjects {rep.get('subjects')} vs config subjects_expected {exp}")
            g['subjects_mismatch'] = True
    elif sc and rep.get('subjects') and abs(rep['subjects'] - sc) > max(1, 0.1 * sc):
        rules = rep.get('subject_rules') or {}
        n_bids = rules.get('bids', 0)
        if n_bids and n_bids >= 0.9 * sum(rules.values()):
            # labels are the depositor's own BIDS sub- folders: the census count is the estimate that differs
            warn.append(f"subjects {rep['subjects']} (source BIDS sub- labels) vs census {sc}: census estimate differs")
        else:
            warn.append(f"subjects {rep['subjects']} vs census {sc}")
            g['subjects_mismatch'] = True
    if any('task-unknown' in r.get('bids', '') for r in ok):
        warn.append('task label unknown')
    g['warnings'] = warn
    toks = []
    tf = os.path.join(a.work, 'forbidden_tokens.txt')
    if os.path.exists(tf):
        toks = [x.strip() for x in open(tf, encoding='utf-8') if x.strip()]
    pv = scan_tree(a.bids, toks)
    with open(os.path.join(a.work, 'privacy.json'), 'w') as f:
        json.dump(pv, f, indent=1)
    g['privacy'] = {'n_files': pv['n_files'], 'findings': pv['n_findings'],
                    'kinds': dict(Counter(x['kind'] for x in pv['findings'])), 'tokens_checked': len(toks)}
    g['files'], g['bytes'] = tree_stats(a.bids)
    g['subjects'], g['hours'] = rep.get('subjects'), rep.get('hours')
    reasons = []
    v = g['validator']
    if v.get('parse_error') or v.get('errors', 1) != 0:
        reasons.append(f"validator errors={v.get('errors', 'parse_error')}")
    if not rep.get('rt_all'):
        reasons.append(f"roundtrip ok {g['roundtrip']['ok']}/{g['roundtrip']['n']}")
    if g['events']['expected'] != g['events']['tsv']:
        reasons.append(f"events expected={g['events']['expected']} tsv={g['events']['tsv']}")
    if g.get('subjects_mismatch'):
        reasons.append('subject count differs from the census/config (set subjects_expected in the dataset config with evidence)')
    if pv['n_findings']:
        reasons.append(f"privacy findings={pv['n_findings']}")
    g['verdict'] = 'GATE_OK' if not reasons else 'GATE_FAIL'
    g['reasons'] = reasons
    with open(os.path.join(a.work, 'gate_report.json'), 'w') as f:
        json.dump(g, f, indent=1)
    print(json.dumps({k: g[k] for k in ('validator', 'roundtrip', 'events', 'privacy', 'files', 'bytes', 'subjects', 'hours',
                                        'warnings')}))
    print(g['verdict'] + ('' if not reasons else ' ' + '; '.join(reasons)))
    return 0 if not reasons else 1


if __name__ == '__main__':
    sys.exit(main())
