"""Container records whose file list has names but no public URL (landing-page scrapes, older Dataverse/ScienceDB lists):
drop page junk, resolve real files to download URLs, decide the rest without downloading.

    python3 resolve_urls.py VERIFY_TSV OUT_LIST.jsonl OUT_PRECHECK.jsonl [--class CONTAINER_TO_PEEK] [--cids-from MANIFEST]

OUT_LIST rows use the verify list format ({cid, status, files[{name,size,checksum,url}], via: 'c_resolve'}) so
classify.py/manifest.py pick them up; OUT_PRECHECK rows use the opened-decision format ({cid, decision, evidence}):
  NO_DATA_FILES  the landing names are page artefacts (thesis PDF text extracts, EPrints/DSpace exports, licence files,
                 web-app assets, prose fragments), so the record has no data file to open
  UNREADABLE     data files exist but no anonymous download route (Kaggle needs a login; HTTP 401/403; no link found)
Routes: Dataverse native API (verify.L_dataverse), ScienceDB file tree (verify.L_sciencedb), GitHub codeload zip,
GIN archive zip / doi.gin.g-node.org zip, NITRC frs links and generic <a href> matching of the listed names.
"""
import csv
import html
import json
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(__file__))

JUNK = re.compile(r'(?i)(\.pdf\.txt$|^license\.txt$|eprint-\d+\.(txt|csv)$|^export-as-tabular-data\.csv$|usage-reports\.export\.csv$|'
                  r'statistics\.export\.csv$|^form\.group\.set$|metadataexport|^(get|info|embed|payloads|context-region|home_chart|'
                  r'en|en_runtime|en_solidify|frontend-version|manifest|site|search|config)\.json$|\.min\.js|LICENSE\.txt$|'
                  r'^download\b|^m?\d[\d.\-]*c-|\s{2,}|^[a-z ]+ \.txt$|fichier|\(\.|recordings were|^\.snirf$|sha256sums|'
                  r'\.docx?\.txt$|^readme\.txt$|^robots\.txt$|^\.)')


def real_names(files):
    out = []
    for f in files or []:
        n = (f.get('name') or '').strip()
        if not n or len(n) > 200 or JUNK.search(os.path.basename(n)) or ' ' in n and not re.search(r'\.\w{1,6}$', n):
            continue
        out.append(f)
    return out


def file_url(u):
    """Dataverse file landing pages (file.xhtml?fileId=N) return HTML; the file itself is /api/access/datafile/N."""
    p = urllib.parse.urlsplit(u)
    if p.path.endswith('/file.xhtml'):
        q = urllib.parse.parse_qs(p.query)
        if q.get('fileId', [''])[0].isdigit():
            return urllib.parse.urlunsplit((p.scheme, p.netloc, '/api/access/datafile/' + q['fileId'][0], '', ''))
    return u


def anchors(text, base):
    res = []
    for m in re.finditer(r'<a\b[^>]*?href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', text or '', re.I | re.S):
        href = html.unescape(m.group(1))
        label = re.sub(r'<[^>]+>', ' ', m.group(2))
        res.append((file_url(urllib.parse.urljoin(base, href)), html.unescape(re.sub(r'\s+', ' ', label)).strip()))
    return res


def match_links(names, links):
    """Listed names -> landing hrefs. A nested name (sourcedata/README.md) must match its full relative path; matching by
    base name alone gave it the root README's URL (NEMAR mirrors, debug 2026-11-04 N1). Names without a directory part
    keep the base-name/label match."""
    out = []
    for f in names:
        full = f['name'].strip('/')
        nested = '/' in full
        n = full if nested else os.path.basename(full)
        qn = urllib.parse.quote(n)
        hit = None
        for u, lab in links:
            path = urllib.parse.urlparse(u).path
            if path.endswith('/' + n) or path.endswith('/' + qn) or (lab == n and not nested):
                hit = u
                if re.search(r'(?i)download|bitstream|/files?/|frs/download', u):
                    break
        if hit:
            out.append({'name': f['name'], 'size': f.get('size'), 'checksum': f.get('checksum'), 'url': hit})
    return out


def resolve(c, l, http):
    """-> (list_row or None, precheck_row or None)."""
    cid = c['cid']
    files = l.get('files') or c.get('files') or []
    land = l.get('landing') or c.get('landing') or c.get('url') or ''
    names = real_names(files)
    if not names:
        return None, {'cid': cid, 'decision': 'NO_DATA_FILES',
                      'evidence': f'landing {urllib.parse.urlparse(land).netloc or "?"}: only page artefacts '
                                  f'{[f.get("name") for f in files[:4]]}'[:400]}
    import verify
    if cid.startswith('dataverse:'):
        r = verify.L_dataverse({'cid': cid, 'landing': None})
        if r.get('files'):
            return {'cid': cid, 'via': 'c_resolve', **r}, None
        return None, {'cid': cid, 'decision': 'UNREADABLE', 'evidence': f'Dataverse API {r.get("status")} {r.get("error", "")[:120]}'}
    if cid.startswith('sciencedb:'):
        r = verify.L_sciencedb({'cid': cid, 'dataSetId': cid.split(':', 1)[1], 'landing': land})
        if r.get('files'):
            return {'cid': cid, 'via': 'c_resolve', **r}, None
        return None, {'cid': cid, 'decision': 'UNREADABLE', 'evidence': f'ScienceDB file tree {r.get("status")} {r.get("error", "")}'}
    if cid.startswith('kaggle:'):
        u = 'https://www.kaggle.com/api/v1/datasets/download/' + cid.split(':', 1)[1]
        d = http(u, interval=3.0, max_bytes=1024, retries=1, timeout=60, max_wait=30)
        if d['status'] == 200:
            return {'cid': cid, 'via': 'c_resolve', 'status': 200,
                    'files': [{'name': cid.split('/')[-1] + '.zip', 'size': None, 'url': u}]}, None
        return None, {'cid': cid, 'decision': 'UNREADABLE', 'evidence': f'Kaggle download needs a login (HTTP {d["status"]}); '
                                                                         f'{len(files)} files listed e.g. {[f.get("name") for f in files[:3]]}'}
    m = re.search(r'github\.com/([^/\s]+)/([^/\s#?]+?)(?:\.git)?(?:/|$)', land + ' ' + cid)
    if m and m.group(2).lower() not in ('dot-hub',):
        o, r_ = m.group(1), m.group(2)
        return {'cid': cid, 'via': 'c_resolve', 'status': 200,
                'files': [{'name': f'{r_}-HEAD.zip', 'size': None, 'url': f'https://codeload.github.com/{o}/{r_}/zip/HEAD'}]}, None
    m = re.search(r'doi\.gin\.g-node\.org/(10\.12751/g-node\.[a-z0-9]+)', land)
    if m:
        z = m.group(1).replace('/', '_') + '.zip'
        return {'cid': cid, 'via': 'c_resolve', 'status': 200,
                'files': [{'name': z, 'size': None, 'url': f'https://doi.gin.g-node.org/{m.group(1)}/{z}'}]}, None
    m = re.search(r'gin\.g-node\.org/([^/\s]+)/([^/\s#?]+)', land + ' ' + cid.replace(':gin:', 'gin.g-node.org/'))
    if m and 'doi.gin' not in land:
        o, r_ = m.group(1), m.group(2)
        return {'cid': cid, 'via': 'c_resolve', 'status': 200,
                'files': [{'name': f'{r_}-master.zip', 'size': None, 'url': f'https://gin.g-node.org/{o}/{r_}/archive/master.zip'}]}, None
    if not land.startswith('http'):
        return None, {'cid': cid, 'decision': 'UNREADABLE', 'evidence': 'no landing URL to resolve file links'}
    d = http(land, interval=2.0, max_bytes=8_000_000, retries=1, timeout=40, max_wait=30)
    if d['status'] != 200:
        return None, {'cid': cid, 'decision': 'UNREADABLE', 'evidence': f'landing HTTP {d["status"]}'}
    links = anchors(d['text'], d.get('final_url') or d.get('url') or land)    # relative hrefs: base = page after redirects
    got = match_links(names, links)
    if got:
        return {'cid': cid, 'via': 'c_resolve', 'status': 200, 'landing': land, 'files': got}, None
    gated = re.search(r'(?i)(log ?in to download|sign in|request access|restricted|data use agreement|upon request)', d['text'] or '')
    return None, {'cid': cid, 'decision': 'UNREADABLE',
                  'evidence': (f'landing lists {[f.get("name") for f in names[:4]]} but no anonymous file link'
                               + (f' (page says: {gated.group(0)})' if gated else ''))[:400]}


def main():
    vtsv, out_list, out_pre = sys.argv[1], sys.argv[2], sys.argv[3]
    a = sys.argv[4:]
    cls = a[a.index('--class') + 1] if '--class' in a else 'CONTAINER_TO_PEEK'
    have = set()
    if '--cids-from' in a:
        have = {json.loads(x)['cid'] for x in open(a[a.index('--cids-from') + 1]) if x.strip()}
    from common import read_jsonl  # noqa: E402
    import verify
    V = os.path.dirname(vtsv)
    rows = [r for r in csv.DictReader(open(vtsv), delimiter='\t') if r['class'] == cls and r['cid'] not in have]
    want = {r['cid'] for r in rows}
    cands = {c['cid']: c for c in read_jsonl(os.path.join(V, 'candidates.jsonl')) if c['cid'] in want}
    lists = {}
    for fn in sorted(os.listdir(os.path.join(V, 'lists'))):
        if fn.endswith('.jsonl') and not fn.startswith('c-resolved'):
            for r in read_jsonl(os.path.join(V, 'lists', fn)):
                if r['cid'] in want:
                    old = lists.get(r['cid'])
                    if old and old.get('files') and (not r.get('files') or len(r['files']) < len(old['files'])):
                        continue
                    lists[r['cid']] = r
    n_l = n_p = 0
    with open(out_list + '.tmp', 'w') as fl, open(out_pre + '.tmp', 'w') as fp:
        for r in rows:
            c = {**cands.get(r['cid'], {'cid': r['cid']}), 'landing': r.get('landing')}
            try:
                lr, pr = resolve(c, lists.get(r['cid'], {}), verify.http)
            except Exception as e:  # noqa: BLE001
                lr, pr = None, {'cid': r['cid'], 'decision': 'UNREADABLE', 'evidence': f'resolver error {e!r}'[:300]}
            if lr:
                fl.write(json.dumps(lr, default=str) + '\n')
                n_l += 1
            if pr:
                fp.write(json.dumps(pr) + '\n')
                n_p += 1
            print(r['cid'], 'resolved' if lr else pr['decision'], flush=True)
    os.replace(out_list + '.tmp', out_list)
    os.replace(out_pre + '.tmp', out_pre)
    print('RESOLVE_DONE', len(rows), 'resolved', n_l, 'decided', n_p)


if __name__ == '__main__':
    main()
