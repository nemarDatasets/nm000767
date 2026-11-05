"""Merge the OpenAlex/Exa/OSF-related lane outputs (R5/extra, subagent b098fd36) into R5/verify (idempotent).

    python3 merge_extra.py R5

- verify/candidates.base.jsonl: backup of candidates.jsonl taken the first time this runs.
- verify/candidates.jsonl = current candidates.jsonl + extra/verify/candidates.jsonl rows whose cid is not present yet
  (idempotent; survives a rebuild of candidates.jsonl by the main lane).
- extra/verify/lists/<g>.jsonl -> verify/lists/x-<g>.jsonl; extra/verify/peeks/<g>.jsonl -> verify/peeks/x-<g>.jsonl;
  extra/lists/osf-related.jsonl -> verify/lists/osf-related.jsonl (classify keeps a non-empty list over an empty one).
Copies are written to <name>.tmp and renamed, so a classify run never reads half a file. Prints a JSON summary.
"""
import json
import os
import shutil
import sys


def read_jsonl(p):
    with open(p) as f:
        return [json.loads(x) for x in f if x.strip()]


def atomic_copy(src, dst):
    tmp = dst + '.tmp'
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)


def merge(r5):
    v, x = os.path.join(r5, 'verify'), os.path.join(r5, 'extra')
    base = os.path.join(v, 'candidates.base.jsonl')
    if not os.path.exists(base):
        atomic_copy(os.path.join(v, 'candidates.jsonl'), base)
    # current candidates (another lane may have rebuilt them, e.g. with saturation hits) + extra rows not yet present
    rows = read_jsonl(os.path.join(v, 'candidates.jsonl'))
    have = {r['cid'] for r in rows}
    added = 0
    xc = os.path.join(x, 'verify', 'candidates.jsonl')
    if os.path.exists(xc):
        for r in read_jsonl(xc):
            if r['cid'] not in have:
                r.setdefault('origins', [])
                rows.append(r)
                have.add(r['cid'])
                added += 1
    tmp = os.path.join(v, 'candidates.jsonl.tmp')
    with open(tmp, 'w') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(tmp, os.path.join(v, 'candidates.jsonl'))
    copied = []
    for kind in ('lists', 'peeks'):
        d = os.path.join(x, 'verify', kind)
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if fn.endswith('.jsonl'):
                    atomic_copy(os.path.join(d, fn), os.path.join(v, kind, 'x-' + fn))
                    copied.append(f'{kind}/x-{fn}')
    rel = os.path.join(x, 'lists', 'osf-related.jsonl')
    if os.path.exists(rel):
        atomic_copy(rel, os.path.join(v, 'lists', 'osf-related.jsonl'))
        copied.append('lists/osf-related.jsonl')
    return {'before': len(rows) - added, 'extra_added': added, 'total': len(rows), 'copied': copied}


if __name__ == '__main__':
    print(json.dumps(merge(sys.argv[1]), indent=1))
