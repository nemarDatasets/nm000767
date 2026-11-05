"""Compose R5/REPORT-tables.md from verified.tsv, summary.json, gold_recall.tsv, manifest and download ledger (offline).

    python3 report.py R5
"""
import collections
import csv
import glob
import json
import os
import re
import sys

R5 = sys.argv[1]
V = os.path.join(R5, 'verify')
rows = list(csv.DictReader(open(os.path.join(V, 'verified.tsv')), delimiter='\t'))
summ = json.load(open(os.path.join(V, 'summary.json')))
gold = list(csv.DictReader(open(os.path.join(V, 'gold_recall.tsv')), delimiter='\t'))
out = []
P = out.append
classes = ['VERIFIED_TS', 'CONTAINER_TO_PEEK', 'DERIVED_ONLY', 'GATED', 'TOOL_SAMPLE', 'NO_DATA_FILES', 'UNLISTED',
           'NOT_FNIRS', 'ANIMAL', 'DUPLICATE']
P('## Classes by source (unique identities after dedupe; DUPLICATE = copies of another row)\n')
P('| source | ' + ' | '.join(classes) + ' | total |')
P('|---|' + '---|' * (len(classes) + 1))
by = collections.defaultdict(collections.Counter)
for r in rows:
    by[r['group']][r['class']] += 1
for g in sorted(by, key=lambda g: -by[g]['VERIFIED_TS']):
    P(f'| {g} | ' + ' | '.join(str(by[g][c]) for c in classes) + f' | {sum(by[g].values())} |')
tot = collections.Counter(r['class'] for r in rows)
P('| **all** | ' + ' | '.join(f'**{tot[c]}**' for c in classes) + f' | **{len(rows)}** |\n')

ver = [r for r in rows if r['class'] == 'VERIFIED_TS']
studies = collections.defaultdict(list)
for r in ver:
    studies[r['study_key']].append(r)
lic = collections.Counter(re.sub(r'\s+', ' ', (r['license'] or 'unknown').lower())[:30] for r in ver)
parts = [int(r['participants']) for r in ver if r['participants'].isdigit()]
P(f"VERIFIED_TS: **{len(ver)} unique records**, {len(studies)} study groups (same first author + participant count + "
  f"title stem), {round(sum(int(r['size_bytes'] or 0) for r in ver) / 1e12, 3)} TB listed, "
  f"{sum(1 for r in ver if not r['gold'])} not in the gold list, {sum(1 for r in ver if r['gold'].startswith('gold'))} gold, "
  f"{sum(1 for r in ver if r['gold'].startswith('rejected'))} REJECTED.md. Stated participants (where the text gives a number): "
  f"{len(parts)} records, sum {sum(parts)}, median {sorted(parts)[len(parts) // 2] if parts else 'n/a'}.\n")
P('Licences of VERIFIED_TS: ' + ', '.join(f'{k} {v}' for k, v in lic.most_common(12)) + '\n')
kept_gold = collections.defaultdict(set)
for r in rows:
    for g_ in (r['gold'] or '').split(';'):
        if g_.startswith('gold:'):
            kept_gold[g_[5:]].add(r['class'])
P('## Gold recall (67 datasets; best class over each dataset\'s sources)\n')
gb = collections.defaultdict(set)
for g in gold:
    gb[g['name']].add(g['class'])
rank = {c: i for i, c in enumerate(classes + ['NOT_IN_CANDIDATES'])}
for n in gb:
    gb[n] |= {c for c in kept_gold.get(n, set()) if c != 'DUPLICATE'}
best = {n: min(s - ({'DUPLICATE'} if len(s) > 1 else set()), key=lambda c: rank.get(c, 99)) for n, s in gb.items()}
P('| best class | gold datasets |')
P('|---|---|')
for c, n in collections.Counter(best.values()).most_common():
    P(f'| {c} | {n} |')
P('')
P('Gold not VERIFIED_TS: ' + '; '.join(f"{g['name']} ({g['cid']}: {g['class']} {g['why'][:80]})" for g in gold
                                        if best[g['name']] != 'VERIFIED_TS') + '\n')
P('## Top new VERIFIED_TS datasets (not gold / REJECTED; by stated participants, then size)\n')
P('| id | title | participants | GB | licence | evidence |')
P('|---|---|---|---|---|---|')
new = [r for r in ver if not r['gold']]
new.sort(key=lambda r: (-(int(r['participants']) if r['participants'].isdigit() else 0), -int(r['size_bytes'] or 0)))
for r in new[:40]:
    P(f"| {r['cid']} | {r['title'][:70]} | {r['participants']} | {round(int(r['size_bytes'] or 0) / 1e9, 2)} | {r['license'][:20]} | {r['why'][:60]} |")
P('')
man = os.path.join(R5, 'manifests')
ms = sorted(glob.glob(os.path.join(man, '*/manifest_summary.json')), key=os.path.getmtime)
if ms:
    P('## Manifest\n')
    P('```\n' + open(ms[-1]).read() + '\n```\n')
res = [json.load(open(f)) for f in glob.glob(os.path.join(R5, 'download', 'ledger', '*.result.json'))]
claims = glob.glob(os.path.join(R5, 'download', 'ledger', '*.claim'))
P('## Downloads\n')
P(f"claimed {len(claims)} datasets ({round(sum(json.load(open(c))['total_bytes'] for c in claims) / 1e12, 3)} TB); "
  f"finished {sum(1 for r in res if r['ok'])} verified-complete, {sum(1 for r in res if not r['ok'])} incomplete; "
  f"{round(sum(r['bytes'] for r in res) / 1e9, 1)} GB on disk in finished datasets; files with repository checksum verified: "
  f"{sum(r['verified_files'] for r in res)} of {sum(r['n_files'] for r in res)}.\n")
bad = [r for r in res if not r['ok']]
if bad:
    P('Incomplete: ' + '; '.join(f"{r['cid']} ({collections.Counter(x['status'] for x in r['failed']).most_common(3)})" for r in bad[:30]) + '\n')
open(os.path.join(R5, 'REPORT-tables.md'), 'w').write('\n'.join(out))
print('\n'.join(out))
