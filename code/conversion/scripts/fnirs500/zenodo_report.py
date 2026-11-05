"""Zenodo harvest -> 'what found what' table for ZENODO-API.md (offline).

    python3 zenodo_report.py R5 > R5/zenodo/harvest/report.md
Per query family: hits, records read, records passing the fNIRS profile, gold records (by record or concept id),
records not known to the 1103 lane (gold/REJECTED/extra rows), and records that ended VERIFIED_TS.
"""
import collections
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from common import read_jsonl  # noqa: E402

R5 = sys.argv[1]
R = '/voyager/ceph/groups/sdp190/bpinto/fnirs-discovery-20261103'
recs = {}
for fn in ('records.jsonl', 'records2.jsonl'):
    for r in read_jsonl(f'{R5}/zenodo/harvest/{fn}'):
        if r['id'] in recs:
            recs[r['id']]['queries'] = sorted(set(recs[r['id']]['queries']) | set(r['queries']))
        else:
            recs[r['id']] = r
qs = read_jsonl(f'{R5}/zenodo/harvest/queries.jsonl') + read_jsonl(f'{R5}/zenodo/harvest/queries2.jsonl')
from common import fnirs_match  # noqa: E402
for r in recs.values():
    if 'fnirs_ok' not in r:
        r['fnirs_ok'] = fnirs_match(r['title'], r['description'], ' '.join(str(k) for k in r.get('keywords') or []))[0]
GOLD = {'5529797', '15186569', '20560768', '6575155', '19442640'}
prev = set()
for row in csv.DictReader(open(f'{R}/qc/extra_interim6.tsv'), delimiter='\t'):
    if row['id'].startswith('zenodo:'):
        prev.add(row['id'].split(':')[1])
for fn in (f'{R}/gold.tsv', f'{R}/negatives.tsv'):
    for row in csv.DictReader((ln for ln in open(fn) if not ln.startswith('#')), delimiter='\t'):
        for i in (row.get('identity') or '').split(';'):
            if i.strip().startswith('zenodo:'):
                prev.add(i.strip().split(':')[1])
ver, cver = {}, {}
vt = f'{R5}/verify/verified.tsv'
if os.path.exists(vt):
    for row in csv.DictReader(open(vt), delimiter='\t'):
        if row['cid'].startswith('zenodo:'):
            ver[row['cid'].split(':')[1]] = row['class']
            if row['class'] == 'VERIFIED_TS' and row.get('conceptrecid'):
                cver[row['conceptrecid']] = 'VERIFIED_TS'
for i, r in recs.items():      # a record counts as VERIFIED_TS when any version of its concept is
    if cver.get(r.get('conceptrecid')) == 'VERIFIED_TS':
        ver[i] = 'VERIFIED_TS'
fam_hits = collections.defaultdict(set)
for r in recs.values():
    for q in r['queries']:
        fam_hits[q.split('|')[0]].add(r['id'])
qtot = {}
for q in qs:
    if '|' not in str(q.get('query')):
        qtot[q['query']] = q.get('total')
print('| query | hits (total) | read | fNIRS-profile pass | gold | not in 1103 lane | VERIFIED_TS |')
print('|---|---|---|---|---|---|---|')
for name in sorted(fam_hits, key=lambda n: -len(fam_hits[n])):
    ids = fam_hits[name]
    ok = [i for i in ids if recs[i].get('fnirs_ok')]
    gold = sorted(i for i in ids if i in GOLD or recs[i].get('conceptrecid') in GOLD)
    new = [i for i in ok if i not in prev and recs[i].get('conceptrecid') not in prev]
    v = [i for i in ok if ver.get(i) == 'VERIFIED_TS']
    print(f'| `{name}` | {qtot.get(name, "")} | {len(ids)} | {len(ok)} | {",".join(gold)} | {len(new)} | {len(v)} |')
allok = [i for i, r in recs.items() if r.get('fnirs_ok')]
print()
print(f'Records read: {len(recs)}; passing the fNIRS profile: {len(allok)}; not in the 1103 lane: '
      f'{sum(1 for i in allok if i not in prev and recs[i].get("conceptrecid") not in prev)}; VERIFIED_TS: '
      f'{sum(1 for i in allok if ver.get(i) == "VERIFIED_TS")}; classes of profile-passing records: '
      f'{dict(collections.Counter(ver.get(i, "not_classified") for i in allok))}')
only = collections.Counter()
for i in allok:
    fams = {q.split('|')[0].split(':')[0] for q in recs[i]['queries']}
    if len(fams) == 1:
        only[next(iter(fams))] += 1
print(f'Profile-passing records found by one query family only: {dict(only)}')
