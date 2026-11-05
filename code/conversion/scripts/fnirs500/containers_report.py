"""Containers lane report: decisions, class changes vs a baseline classification, download totals, top new datasets.

    python3 containers_report.py R5 BASELINE_TAG NEW_TAG > R5/containers/REPORT.md
"""
import collections
import csv
import glob
import json
import os
import sys

R5, BASE, NEW = sys.argv[1], sys.argv[2], sys.argv[3]
V = os.path.join(R5, 'verify')
C = os.path.join(R5, 'containers')


def tsv(p):
    return {r['cid']: r for r in csv.DictReader(open(p), delimiter='\t')}


base = tsv(os.path.join(V, f'verified-{BASE}.tsv'))
new = tsv(os.path.join(V, f'verified-{NEW}.tsv'))
dec = tsv(os.path.join(C, 'decisions.tsv')) if os.path.exists(os.path.join(C, 'decisions.tsv')) else {}
sb = json.load(open(os.path.join(V, f'summary-{BASE}.json')))
sn = json.load(open(os.path.join(V, f'summary-{NEW}.json')))
extra = {json.loads(x)['cid'] for x in open(os.path.join(R5, 'extra', 'verify', 'candidates.jsonl')) if x.strip()}

out = []
P = out.append
P(f'# fNIRS containers lane report ({BASE} -> {NEW})\n')
P(f"VERIFIED_TS unique records: **{sb['by_class'].get('VERIFIED_TS')} -> {sn['by_class'].get('VERIFIED_TS')}** "
  f"(candidates {sb['candidates']} -> {sn['candidates']}).\n")
ver_new = [r for c, r in new.items() if r['class'] == 'VERIFIED_TS' and base.get(c, {}).get('class') != 'VERIFIED_TS']
ver_lost = [r for c, r in base.items() if r['class'] == 'VERIFIED_TS' and new.get(c, {}).get('class') != 'VERIFIED_TS']
src = collections.Counter()
for r in ver_new:
    why = r['why'] or ''
    if why.startswith('opened VERIFIED_TS'):
        src['containers (downloaded + opened)'] += 1
    elif r['cid'] in extra:
        src['OpenAlex/Exa/OSF-related lane (extra)'] += 1
    elif 'deep ' in why:
        src['main lane deep peek'] += 1
    else:
        src['other (osf-related lists / reclassification)'] += 1
P(f'New VERIFIED_TS vs {BASE}: {len(ver_new)} ({dict(src)}); lost: {len(ver_lost)}.\n')
if ver_lost:
    P('Lost VERIFIED_TS (now -> reason):\n')
    for r in ver_lost:
        n = new.get(r['cid'], {})
        P(f"- {r['cid']}: {n.get('class', 'absent')} — {(n.get('why') or n.get('dup_why') or '')[:160]}")
    P('')
P('## Class counts\n')
P('| class | ' + BASE + ' | ' + NEW + ' |\n|---|---|---|')
for k in sorted(set(sb['by_class']) | set(sn['by_class'])):
    P(f"| {k} | {sb['by_class'].get(k, 0)} | {sn['by_class'].get(k, 0)} |")
P('')
tr = collections.Counter((base[c]['class'], new[c]['class']) for c in base if c in new and base[c]['class'] != new[c]['class'])
P('## Class changes (same cid)\n')
P('| from | to | n |\n|---|---|---|')
for (a, b), n in tr.most_common():
    P(f'| {a} | {b} | {n} |')
P('')
if dec:
    P('## Container decisions (R5/containers/decisions.tsv)\n')
    dc = collections.Counter(r['decision'] for r in dec.values())
    P(', '.join(f'{k} {v}' for k, v in dc.most_common()) + '\n')
    byc = collections.defaultdict(collections.Counter)
    for r in dec.values():
        byc[r['class_before'] or '?'][r['decision']] += 1
    P('| class before | ' + ' | '.join(k for k, _ in dc.most_common()) + ' |\n|---|' + '---|' * len(dc))
    for cb, cnt in sorted(byc.items()):
        P(f'| {cb} | ' + ' | '.join(str(cnt.get(k, 0)) for k, _ in dc.most_common()) + ' |')
    P('')
# downloads by the containers lane
tot_b, n_ok, n_bad, lanes = 0, 0, 0, collections.Counter()
for f in glob.glob(os.path.join(R5, 'download', 'ledger', '*.claim')):
    try:
        cl = json.load(open(f))
    except Exception:  # noqa: BLE001
        continue
    if not str(cl.get('lane', '')).startswith(('c-', 'r-')):
        continue
    lanes[cl['lane'][:2]] += 1
    try:
        rr = json.load(open(f[:-6] + '.result.json'))
        tot_b += rr.get('bytes') or 0
        n_ok += bool(rr.get('ok'))
        n_bad += not rr.get('ok')
    except Exception:  # noqa: BLE001
        pass
P('## Downloads by this lane\n')
P(f'Datasets claimed {sum(lanes.values())} (containers {lanes.get("c-", 0)}, recheck {lanes.get("r-", 0)}); complete {n_ok}, '
  f'incomplete {n_bad}; {tot_b / 1e12:.3f} TB on disk.\n')
P('## New VERIFIED_TS (largest participant counts first)\n')
P('| cid | participants | licence | size GB | title | evidence |\n|---|---|---|---|---|---|')
for r in sorted(ver_new, key=lambda x: -int(x['participants'] or 0)):
    P(f"| {r['cid']} | {r['participants']} | {r['license'][:30]} | {int(r['size_bytes'] or 0) / 1e9:.2f} | {r['title'][:70]} | "
      f"{(r['why'] or '')[:140].replace('|', '/')} |")
P('')
und = [r for r in new.values() if r['class'] == 'CONTAINER_TO_PEEK']
why = collections.Counter()
for r in und:
    w = r['why'] or ''
    k = ('opened AMBIGUOUS' if w.startswith('opened AMBIGUOUS') else 'opened UNREADABLE' if w.startswith('opened UNREADABLE')
         else 'not opened yet / not downloadable')
    why[k] += 1
P(f'## Still undecidable (CONTAINER_TO_PEEK in {NEW}): {len(und)}\n')
P(', '.join(f'{k} {v}' for k, v in why.most_common()) + '\n')
if dec:
    ur = collections.Counter()
    for r in dec.values():
        if r['decision'] in ('UNREADABLE', 'AMBIGUOUS'):
            e = r['evidence']
            key = ('Dryad bearer token' if 'dryad' in r['cid'] else 'Kaggle login' if 'Kaggle' in e else
                   'no anonymous link on landing' if 'no anonymous file link' in e else 'nothing downloaded' if 'nothing downloaded' in e
                   else 'fs not stated' if 'sampling rate not' in e else 'no fNIRS identity' if 'no fNIRS identity' in e
                   else 'supplementary/results table' if 'supplementary' in e else 'fs suspicious' if 'suspicious' in e else
                   'archive/format not readable' if 'not readable' in e or 'error' in e.lower() else 'other')
            ur[(r['decision'], key)] += 1
    P('| decision | reason | n |\n|---|---|---|')
    for (d, k), n in ur.most_common():
        P(f'| {d} | {k} | {n} |')
print('\n'.join(out))
