"""OSF projects whose root osfstorage is empty: list child components and add-on storage providers.

    python3 osf_children.py VERIFY_DIR       -> VERIFY_DIR/lists/osf-children.jsonl

api.osf.io (children, providers) is paced at 2 s and backs off on 429/Retry-After; file listing goes through the
WaterButler file service (files.osf.io). Depth: project -> components -> sub-components (2 levels), every provider.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from common import jget, log, Publisher, read_jsonl, fnirs_match, WORK, STATS  # noqa: E402

V = sys.argv[1]
LOCAL = os.path.join(WORK, 'out')
pub = Publisher(LOCAL, os.path.join(V, 'lists'), every=180)
fn = os.path.join(LOCAL, 'osf-children' + os.environ.get('SUFFIX', '') + '.jsonl')
lists = {}
import glob  # noqa: E402
for f in sorted(glob.glob(os.path.join(V, 'lists', 'osf*.jsonl'))):
    if 'children' in f:
        continue
    for r in read_jsonl(f):
        if r.get('files') or r['cid'] not in lists:
            lists[r['cid']] = r
done = set()
for f in glob.glob(os.path.join(V, 'lists', 'osf-children*.jsonl')):
    done |= {r['cid'] for r in read_jsonl(f)}
cands = {c['cid']: c for c in read_jsonl(os.path.join(V, 'candidates.jsonl')) if c['group'] == 'osf'}
todo = []
for cid, c in cands.items():
    l = lists.get(cid) or {}
    if cid in done or not l or (l.get('files') and len(l['files']) > 0):
        continue
    ok, _, _ = fnirs_match(c.get('title') or '', c.get('description') or '', ' '.join(c.get('keywords') or []))
    if ok or any(o.startswith(('gold', 'rejected', 'prevlit', 'lit500')) for o in c['origins']):
        todo.append(cid)
log('osf empty-root candidates to expand', len(todo))
API = 'application/vnd.api+json'


def wb_list(nid, provider='osfstorage', prefix=''):
    files, stack, n = [], [f'https://files.osf.io/v1/resources/{nid}/providers/{provider}/?meta='], 0
    while stack and n < 200:
        n += 1
        st, j, d = jget(stack.pop(), interval=1.0, retries=1, max_wait=60)
        if st != 200 or not isinstance(j, dict):
            break
        for x in j.get('data') or []:
            a = x.get('attributes') or {}
            if a.get('kind') == 'folder':
                stack.append(f'https://files.osf.io/v1/resources/{nid}/providers/{provider}{a.get("path")}?meta=')
            else:
                h = ((a.get('extra') or {}).get('hashes') or {})
                files.append({'name': f'{prefix}{provider}/' + (a.get('materialized') or a.get('name') or '').lstrip('/'),
                              'size': a.get('size'), 'checksum': ('sha256:' + h['sha256']) if h.get('sha256') else (('md5:' + h['md5']) if h.get('md5') else None),
                              'url': f'https://files.osf.io/v1/resources/{nid}/providers/{provider}{a.get("path")}'})
    return files


def api(url):
    st, j, d = jget(url, interval=2.0, accept=API)
    return st, j


def expand(nid, depth, prefix):
    files, kids, errs = [], [], []
    st, j = api(f'https://api.osf.io/v2/nodes/{nid}/files/')
    if st == 404:
        st, j = api(f'https://api.osf.io/v2/registrations/{nid}/files/')
    if st != 200:
        errs.append(f'files {nid} {st}')
    for p in (j or {}).get('data') or [] if isinstance(j, dict) else []:
        prov = ((p.get('attributes') or {}).get('provider')) or p.get('id', '').split(':')[-1]
        files += wb_list(nid, prov, prefix)
    if depth < 2:
        st, j = api(f'https://api.osf.io/v2/nodes/{nid}/children/?page[size]=100')
        if st == 404:
            st, j = api(f'https://api.osf.io/v2/registrations/{nid}/children/?page[size]=100')
        for ch in (j or {}).get('data') or [] if isinstance(j, dict) else []:
            cid = ch.get('id')
            title = ((ch.get('attributes') or {}).get('title')) or ''
            kids.append({'id': cid, 'title': title})
            f2, k2, e2 = expand(cid, depth + 1, f'{prefix}{cid}/')
            files += f2
            kids += k2
            errs += e2
    return files, kids, errs


for i, cid in enumerate(todo):
    nid = cid.split(':', 1)[1]
    t0 = time.time()
    files, kids, errs = expand(nid, 0, '')
    res = {'cid': cid, 'status': 200 if not errs else 'partial', 'files': files, 'children': kids, 'error': '; '.join(errs)[:300],
           'access': 'open', 'via': 'osf_children'}
    with open(fn, 'a') as f:
        f.write(json.dumps(res, ensure_ascii=False) + '\n')
    log(i, len(todo), cid, 'children', len(kids), 'files', len(files), 'errs', errs[:2], round(time.time() - t0, 1), 's', STATS['by_status'])
    pub.maybe()
pub.maybe(force=True)
log('DONE', STATS)
