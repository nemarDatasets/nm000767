"""Next containers download wave: CONTAINER_TO_PEEK rows that no earlier wave queued and no lane claimed.

    python3 next_wave.py MANIFEST.jsonl LEDGER_DIR OUT.jsonl QUEUED.jsonl [QUEUED.jsonl ...]
    python3 next_wave.py --auto CONTAINERS_DIR MANIFEST.jsonl LEDGER_DIR

--auto (run after every decide pass by wave_loop.sh): queued = CONTAINERS_DIR/manifest/manifest-wave*.jsonl +
CONTAINERS_DIR/manifest-recheck/manifest-r*.jsonl; new rows go to manifest-wave<N+1>.jsonl with lanes c<N+1>-<source>;
nothing is written when no row is new. Prints {wave, path, rows, bytes, lanes}.

MANIFEST.jsonl is manifest.py output for --class CONTAINER_TO_PEEK (current verify/verified.tsv). A row is kept when
it has files, its cid and its dataset identity (common.dataset_identity: doi:/dataverse:/dryad:doi: spellings, case)
appear in none of the QUEUED manifests, and no ledger claim exists for any spelling. Background: the containers
manifest waves were built once (prep_containers.sh) and never refreshed, so records that became CONTAINER_TO_PEEK in
later classify runs were never downloaded and the open loops logged 'opened 0' (debug 2026-11-04, problem C).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import dataset_identity, _ident_from_key  # noqa: E402


def _rows(path):
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


def next_wave(manifest, queued_paths, ledger):
    queued = set()
    for p in queued_paths:
        for r in _rows(p):
            queued.add(dataset_identity(r['cid']))
    claimed = {_ident_from_key(fn[:-6]) for fn in os.listdir(ledger) if fn.endswith('.claim')}
    out, seen = [], set()
    for r in _rows(manifest):
        i = dataset_identity(r['cid'])
        if not r.get('n_files') or i in queued or i in claimed or i in seen:
            continue
        seen.add(i)
        out.append(r)
    return out


def write_next_wave(cdir, manifest, ledger):
    import glob
    import re
    waves = glob.glob(os.path.join(cdir, 'manifest', 'manifest-wave*.jsonl'))
    queued = waves + glob.glob(os.path.join(cdir, 'manifest-recheck', 'manifest-r*.jsonl'))
    nums = [int(m.group(1)) for m in (re.search(r'manifest-wave(\d+)\.jsonl$', w) for w in waves) if m]
    n = max(nums, default=0) + 1
    rows = next_wave(manifest, queued, ledger)
    if not rows:
        return {'wave': None, 'path': None, 'rows': 0, 'bytes': 0, 'lanes': []}
    for r in rows:
        r['lane'] = f'c{n}-' + (r.get('lane') or 'other').split('-', 1)[-1]
    path = os.path.join(cdir, 'manifest', f'manifest-wave{n}.jsonl')
    with open(path + '.tmp', 'w') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(path + '.tmp', path)
    return {'wave': n, 'path': path, 'rows': len(rows), 'bytes': sum(r.get('total_bytes') or 0 for r in rows),
            'lanes': sorted({r['lane'] for r in rows})}


if __name__ == '__main__' and sys.argv[1:2] == ['--auto']:
    print(json.dumps(write_next_wave(sys.argv[2], sys.argv[3], sys.argv[4])))
elif __name__ == '__main__':
    man, ledger, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
    rows = next_wave(man, sys.argv[4:], ledger)
    with open(out_path + '.tmp', 'w') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(out_path + '.tmp', out_path)
    print(json.dumps({'rows': len(rows), 'bytes': sum(r.get('total_bytes') or 0 for r in rows),
                      'by_lane': {ln: sum(1 for r in rows if r.get('lane') == ln) for ln in sorted({r.get('lane') for r in rows})}}))
