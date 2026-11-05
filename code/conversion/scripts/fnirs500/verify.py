"""Part C: verify every candidate at file-list level (no full downloads), peek containers with range reads.

    python3 verify.py build OUT                 # union of all candidate sources -> OUT/candidates.jsonl
    python3 verify.py list OUT HOSTGROUP        # file lists for candidates routed to HOSTGROUP -> OUT/lists/<group>.jsonl
    python3 verify.py peek OUT HOSTGROUP        # zip central directories / small headers -> OUT/peeks/<group>.jsonl
    python3 verify.py classify OUT              # -> OUT/verified.tsv, OUT/summary.json

Host groups: zenodo, figshare, osf, dryad, dataverse, mendeley, openneuro, dandi, hf, physionet, sciencedb, github, doi.
"""
import csv
import glob
import io
import json
import os
import re
import struct
import sys
import time
import urllib.parse
import zlib

sys.path.insert(0, os.path.dirname(__file__))
from common import http, jget, log, Publisher, fnirs_match, ext_of, strip_html, read_jsonl, STATS, WORK, R5  # noqa: E402

R = '/voyager/ceph/groups/sdp190/bpinto/fnirs-discovery-20261103'
GROUPS = ['zenodo', 'figshare', 'osf', 'dryad', 'dataverse', 'mendeley', 'openneuro', 'dandi', 'hf', 'physionet',
          'sciencedb', 'github', 'doi', 'other']

STRONG = {'snirf', 'nirs', 'oxy3', 'oxy4', 'oxy5', 'oxyproj', 'wl1', 'wl2', 'nirx', 'lufr', 'omm'}
NIRX_SET = {'wl1', 'wl2', 'hdr', 'evt', 'tri', 'inf', 'set', 'dat'}
CONTAINER = {'zip', 'tar', 'tar.gz', 'tgz', 'gz', '7z', 'rar', 'mat', 'csv', 'txt', 'xlsx', 'xls', 'h5', 'hdf5', 'npy', 'npz',
             'pkl', 'pickle', 'tsv', 'dat', 'json', 'edf', 'bdf', 'xdf', 'nwb', 'fif', 'set', 'fdt', 'vhdr', 'eeg', 'parquet',
             'tdms', 'lsl', 'hdr', 'bz2', 'xz', 'zst'}
ARCHIVE = {'zip', 'tar', 'tar.gz', 'tgz', '7z', 'rar', 'gz'}
NONDATA = {'pdf', 'doc', 'docx', 'png', 'jpg', 'jpeg', 'gif', 'tif', 'tiff', 'svg', 'md', 'py', 'm', 'r', 'ipynb', 'html',
           'pptx', 'ppt', 'mp4', 'avi', 'mov', 'wav', 'mp3', 'js', 'css', 'yml', 'yaml', 'cfg', 'sh', 'c', 'cpp', 'h',
           'java', 'rmd', 'log', 'odt', 'rtf', 'sav', 'jasp', 'omv', 'spv'}


# ----------------------------------------------------------------- identities and routing
def norm_id(src, rid, doi=''):
    rid = (rid or '').strip()
    d = (doi or '').lower().replace('https://doi.org/', '')
    if rid.startswith(('zenodo:', 'figshare:', 'figshare_collection:', 'osf:', 'openneuro:', 'dandi:', 'hf:', 'physionet:',
                       'sciencedb:', 'github:', 'mendeley:', 'dryad:', 'dataverse:', 'kaggle:')):
        return rid
    for pat, pre in [(r'10\.5281/zenodo\.(\d+)', 'zenodo:'), (r'10\.6084/m9\.figshare\.c\.(\d+)', 'figshare_collection:'),
                     (r'10\.6084/m9\.figshare\.(\d+)', 'figshare:'), (r'10\.17605/osf\.io/([a-z0-9]{5})', 'osf:'),
                     (r'10\.18112/openneuro\.(ds\d+)', 'openneuro:'), (r'10\.48324/dandi\.(\d+)', 'dandi:'),
                     (r'10\.5061/(dryad\.[a-z0-9]+)', 'dryad:10.5061/'), (r'10\.17632/([a-z0-9]+)', 'mendeley:')]:
        m = re.search(pat, d or rid.lower())
        if m:
            return pre + m.group(1)
    if d:
        return 'doi:' + re.sub(r'\.v\d+$', '', d)
    return f'{src}:{rid}'


def route(cid):
    p = cid.split(':', 1)[0]
    return {'zenodo': 'zenodo', 'figshare': 'figshare', 'figshare_collection': 'figshare', 'osf': 'osf', 'dryad': 'dryad',
            'dataverse': 'dataverse', 'mendeley': 'mendeley', 'openneuro': 'openneuro', 'dandi': 'dandi', 'hf': 'hf',
            'physionet': 'physionet', 'sciencedb': 'sciencedb', 'github': 'github', 'doi': 'doi'}.get(p, 'other')


# ----------------------------------------------------------------- build
def build(out):
    os.makedirs(out, exist_ok=True)
    cands = {}

    def add(cid, origin, **kw):
        c = cands.setdefault(cid, {'cid': cid, 'origins': [], 'title': '', 'description': '', 'doi': '', 'license': '',
                                   'files': None, 'aliases': []})
        if origin not in c['origins']:
            c['origins'].append(origin)
        for k, v in kw.items():
            if v and not c.get(k):
                c[k] = v
        return c

    # gold + REJECTED (fNIRS datasets reviewed by the paper)
    for fn, tag in [(f'{R}/gold.tsv', 'gold'), (f'{R}/negatives.tsv', 'rejected')]:
        for row in csv.DictReader((ln for ln in open(fn) if not ln.startswith('#')), delimiter='\t'):
            for ident in (row.get('identity') or '').split(';'):
                ident = ident.strip()
                if ident:
                    cid = norm_id('', ident, row.get('doi', ''))
                    add(cid, tag + ':' + (row.get('name') or row.get('loader') or ''),
                        title=row.get('dataset') or row.get('name') or '', doi=row.get('doi', ''), url=row.get('source', ''),
                        participants=row.get('participants'))
    # previous lane: all relevant non-gold extra rows + literature candidates
    for row in csv.DictReader(open(f'{R}/qc/extra_interim6.tsv'), delimiter='\t'):
        cid = norm_id(row['source'], row['id'], row.get('doi'))
        add(cid, f"prev:{row['tier']}:{row['label']}", title=row['title'], doi=row.get('doi'), license=row.get('license'),
            participants=row.get('participants'), prev_tier=row['tier'], prev_known=row.get('known'),
            prev_group=row.get('group'))
    for row in csv.DictReader(open(f'{R}/qc/literature_candidates_interim6.tsv'), delimiter='\t'):
        ident = row.get('identity') or ''
        add(norm_id('', ident), 'prevlit', title=row.get('deposit_title') or row.get('paper_title', ''), url=row.get('url', ''),
            paper_titles=[row.get('paper_title', '')])
    # new harvests
    zrecs = read_jsonl(f'{R5}/zenodo/harvest/records.jsonl') + read_jsonl(f'{R5}/zenodo/harvest/records2.jsonl')
    for r in zrecs:
        if 'fnirs_ok' not in r:       # partial file published before the harvest's final prefilter
            r['fnirs_ok'] = fnirs_match(r['title'], r['description'], ' '.join(str(k) for k in r.get('keywords') or []))[0]
            r['signal_files'] = [e for e in r.get('exts') or [] if e in ('snirf', 'nirs', 'oxy3', 'oxy4', 'oxy5', 'wl1', 'wl2', 'nirx', 'xdf')]
        if r.get('fnirs_ok') or r.get('signal_files'):
            add('zenodo:' + r['id'], 'zenodo500', title=r['title'], description=r['description'], doi=r['doi'],
                license=r.get('license'), conceptrecid=r.get('conceptrecid'), access=r.get('access_right'),
                files=[{'name': f['key'], 'size': f['size'], 'checksum': f['checksum']} for f in r['files']],
                keywords=r.get('keywords'), related=r.get('related'), creators=r.get('creators'), rtype=r.get('resource_type'))
    for fn in glob.glob(f'{R5}/harvest/*.records.jsonl'):
        src = os.path.basename(fn).split('.')[0]
        if src.startswith('figshare'):
            src = 'figshare'
        for r in read_jsonl(fn):
            keep = r.get('fnirs_ok') or (src == 'openneuro' and any('nirs' in m for m in r.get('modalities') or []))
            if src in ('hf', 'github') and not keep:
                keep = bool(re.search(r'nirs|snirf', ' '.join([r.get('title') or ''] + (r.get('keywords') or [])), re.I))
            if not keep:
                continue
            cid = norm_id(src, r['id'], r.get('doi'))
            files = r.get('files')
            if files and src == 'figshare':
                files = [{'name': f['name'], 'size': f['size'], 'checksum': f.get('md5'), 'url': f.get('url')} for f in files]
            add(cid, 'h500:' + src, title=r.get('title') or '', description=r.get('description') or '', doi=r.get('doi') or '',
                license=r.get('license') or '', url=r.get('url'), files=files if src in ('figshare', 'hf') else None,
                keywords=r.get('keywords'), n_subjects=r.get('n_subjects'), size_hint=r.get('size'),
                modalities=r.get('modalities'), host=r.get('host'), version=r.get('version'), dataSetId=r.get('dataSetId'),
                embargo=r.get('embargo') or r.get('is_embargoed'), gated=r.get('gated'), species=r.get('species'),
                access=r.get('access'), articles=r.get('articles'))
    # GitHub code search (gh, read-only): repos holding fNIRS signal files
    for fn in glob.glob(f'{R5}/harvest/github_code/*.json'):
        try:
            j = json.load(open(fn))
        except Exception:  # noqa: BLE001
            continue
        for it in j.get('items') or []:
            repo = (it.get('repository') or {}).get('full_name', '').lower()
            if not repo:
                continue
            c = add('github:' + repo, 'ghcode', title=repo, url='https://github.com/' + repo,
                    description=(it.get('repository') or {}).get('description') or '')
            c.setdefault('code_paths', [])
            if len(c['code_paths']) < 200:
                c['code_paths'].append(it.get('path'))
    # literature 500 leads (data-availability URLs of OA fNIRS papers)
    lt = f'{R5}/literature/leads.tsv'
    if os.path.exists(lt):
        for row in csv.DictReader(open(lt), delimiter='\t'):
            ident = row.get('identity') or ''
            if not re.match(r'(zenodo|figshare|osf|openneuro|dandi|mendeley|dryad|doi|hf|physionet|sciencedb|github|gin|url):', ident):
                continue
            if ident.startswith(('url:', 'github:')) and row.get('section') != 'das':
                continue
            if ident.startswith('doi:') and not re.match(r'doi:10\.(5281|6084|17605|18112|48324|5061|17632|7910|57760|5683|'
                                                          r'34973|21979|7302|25384|17026|13026|23668|15131|25392|26180|35092)', ident):
                if row.get('section') != 'das':
                    continue
            cid = norm_id('', ident)
            c = add(cid, 'lit500', url=row.get('url'))
            c.setdefault('papers', [])
            if len(c['papers']) < 10 and row.get('pmcid') not in c['papers']:
                c['papers'].append(row.get('pmcid'))
                c.setdefault('paper_titles', []).append(row.get('title', '')[:150])
    for c in cands.values():
        c['group'] = route(c['cid'])
    with open(os.path.join(out, 'candidates.jsonl'), 'w') as f:
        for c in cands.values():
            f.write(json.dumps(c, ensure_ascii=False) + '\n')
    from collections import Counter
    log('candidates', len(cands), Counter(c['group'] for c in cands.values()))
    log('origins', Counter(o.split(':')[0] for c in cands.values() for o in c['origins']))


# ----------------------------------------------------------------- previous stage-2 file lists
def prev_files():
    out = {}
    for fn in glob.glob(f'{R}/run/2_probe/*.records.jsonl'):
        for line in open(fn):
            try:
                r = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            rec = r.get('record') or {}
            files = rec.get('files')
            if isinstance(files, str):
                try:
                    import ast
                    files = ast.literal_eval(files)
                except Exception:  # noqa: BLE001
                    files = None
            if files:
                cid = norm_id(r.get('source', ''), r.get('id', ''), rec.get('doi'))
                out[cid] = {'files': [{'name': f.get('name'), 'size': f.get('size_bytes'), 'checksum': f.get('checksum'),
                                       'url': f.get('url')} for f in files],
                            'license': rec.get('license'), 'access': rec.get('access'), 'description': rec.get('description', '')}
    return out


# ----------------------------------------------------------------- per-host listers
def L_zenodo(c):
    rid = c['cid'].split(':', 1)[1]
    st, j, d = jget(f'https://zenodo.org/api/records/{rid}', interval=2.1)
    if st != 200 or not isinstance(j, dict):
        return {'status': st, 'error': (d['text'] or '')[:200]}
    md = j.get('metadata') or {}
    files = [{'name': f.get('key'), 'size': f.get('size'), 'checksum': f.get('checksum'),
              'url': (f.get('links') or {}).get('self')} for f in j.get('files') or []]
    return {'status': st, 'files': files, 'title': md.get('title'), 'description': strip_html(md.get('description'))[:6000],
            'license': (md.get('license') or {}).get('id'), 'access': md.get('access_right'), 'resolved_id': str(j.get('id')),
            'conceptrecid': str(j.get('conceptrecid')), 'related': [x.get('identifier') for x in md.get('related_identifiers') or []],
            'creators': [x.get('name') for x in md.get('creators') or []], 'keywords': md.get('keywords') or [],
            'rtype': (md.get('resource_type') or {}).get('type'), 'embargo_date': md.get('embargo_date')}


def L_figshare(c, aid=None, coll=None):
    kind, rid = c['cid'].split(':', 1)
    coll = kind == 'figshare_collection' if coll is None else coll
    rid = aid or rid
    st, j, d = jget(f'https://api.figshare.com/v2/{"collections" if coll else "articles"}/{rid}', interval=2.0)
    if st == 403:
        time.sleep(30)
        st, j, d = jget(f'https://api.figshare.com/v2/{"collections" if coll else "articles"}/{rid}', interval=3.0, cache=False)
    if st != 200 or not isinstance(j, dict):
        return {'status': st, 'error': (d['text'] or '')[:200]}
    out = {'status': st, 'title': j.get('title'), 'description': strip_html(j.get('description'))[:6000],
           'license': (j.get('license') or {}).get('name'), 'access': 'embargoed' if j.get('is_embargoed') else 'open',
           'keywords': j.get('tags') or [], 'creators': [a.get('full_name') for a in j.get('authors') or []],
           'group_id': j.get('group_id'),
           'related': [x if isinstance(x, str) else (x or {}).get('link') for x in (j.get('references') or [])]
           if isinstance(j.get('references'), list) else []}
    if coll:
        st2, j2, _ = jget(f'https://api.figshare.com/v2/collections/{rid}/articles?page_size=1000', interval=2.0)
        arts = [a.get('id') for a in (j2 or [])] if isinstance(j2, list) else []
        files = []
        for a in arts[:200]:
            sub = L_figshare(c, aid=a, coll=False)
            for f in sub.get('files') or []:
                files.append({**f, 'name': f'{a}/{f["name"]}'})
        out['files'], out['articles'] = files, arts
    else:
        out['files'] = [{'name': f.get('name'), 'size': f.get('size'), 'checksum': f.get('computed_md5') or f.get('supplied_md5'),
                         'url': f.get('download_url'), 'is_link_only': f.get('is_link_only')} for f in j.get('files') or []]
    return out


def L_osf(c):
    nid = c['cid'].split(':', 1)[1]
    files, err, n = [], None, 0
    meta, st = {}, None
    # api.osf.io is throttled to ~100 anonymous requests/hour (1103 lane: 36 s/request); metadata comes from
    # DataCite/SHARE, so only the WaterButler file service (files.osf.io) is called here.
    # WaterButler (files.osf.io) folder listing, recursive (osfstorage only)
    stack = [f'https://files.osf.io/v1/resources/{nid}/providers/osfstorage/?meta=']
    while stack and n < 300:
        u = stack.pop()
        n += 1
        st2, j2, d2 = jget(u, interval=1.0, retries=1, max_wait=60)
        st = st if st is not None else st2
        if st2 != 200 or not isinstance(j2, dict):
            err = f'wb {st2}'
            if n == 1 and st2 in (401, 403, 404, 410):
                return {'status': st2, 'error': 'osf_private_gone_or_no_osfstorage', 'files': []}
            break
        for x in j2.get('data') or []:
            a = x.get('attributes') or {}
            if a.get('kind') == 'folder':
                stack.append(f'https://files.osf.io/v1/resources/{nid}/providers/osfstorage{a.get("path")}?meta=')
            else:
                files.append({'name': (a.get('materialized') or a.get('name') or '').lstrip('/'), 'size': a.get('size'),
                              'checksum': 'sha256:' + ((a.get('extra') or {}).get('hashes') or {}).get('sha256', '')
                              if ((a.get('extra') or {}).get('hashes') or {}).get('sha256') else None,
                              'url': f'https://files.osf.io/v1/resources/{nid}/providers/osfstorage{a.get("path")}'})
    return {'status': st, 'files': files, 'error': err, 'listing_calls': n, **meta}


def L_dryad(c):
    doi = c['cid'].split(':', 1)[1]
    st, j, d = jget('https://datadryad.org/api/v2/datasets/' + urllib.parse.quote('doi:' + doi, safe=''), interval=2.0)
    if st != 200 or not isinstance(j, dict):
        return {'status': st, 'error': (d['text'] or '')[:200]}
    ver = ((j.get('_links') or {}).get('stash:version') or {}).get('href')
    files, url = [], ('https://datadryad.org' + ver + '/files') if ver else None
    while url:
        st2, j2, _ = jget(url, interval=2.0)
        if st2 != 200 or not isinstance(j2, dict):
            break
        for f in (j2.get('_embedded') or {}).get('stash:files') or []:
            files.append({'name': f.get('path'), 'size': f.get('size'), 'checksum': f.get('digest'),
                          'url': 'https://datadryad.org' + ((f.get('_links') or {}).get('stash:download') or {}).get('href', '')})
        nxt = (j2.get('_links') or {}).get('next')
        url = 'https://datadryad.org' + nxt['href'] if nxt else None
    return {'status': st, 'files': files, 'title': j.get('title'), 'description': strip_html(j.get('abstract'))[:6000],
            'license': j.get('license'), 'access': 'open' if j.get('versionStatus') == 'submitted' or files else j.get('versionStatus'),
            'keywords': j.get('keywords') or [], 'size_total': j.get('storageSize'),
            'related': [x.get('identifier') for x in j.get('relatedWorks') or []]}


def doi_host(doi):
    d = http('https://doi.org/api/handles/' + doi, interval=0.3, retries=2, timeout=30)
    try:
        j = json.loads(d['text'])
        for v in j.get('values') or []:
            if v.get('type') == 'URL':
                return v['data']['value']
    except Exception:  # noqa: BLE001
        pass
    return None


def L_dataverse(c, host=None):
    pid = c['cid'].split(':', 1)[1]
    if pid.startswith('doi:'):
        pid = pid[4:]
    land = c.get('landing') or doi_host(pid)
    host = host or (urllib.parse.urlparse(land).netloc if land else c.get('host') or 'dataverse.harvard.edu')
    mp = re.search(r'persistentId=(?:doi:)?([^&]+)', urllib.parse.unquote(land or ''))
    if mp:
        pid = mp.group(1)
    elif re.match(r'10\.\d+/', pid):
        pid = pid.split('/', 1)[0] + '/' + pid.split('/', 1)[1].upper()
    st, j, d = jget(f'https://{host}/api/datasets/:persistentId?persistentId=doi:{pid}', interval=1.0)
    if st != 200 or not isinstance(j, dict):
        return {'status': st, 'error': (d['text'] or '')[:200], 'host': host, 'landing': land}
    lv = (j.get('data') or {}).get('latestVersion') or {}
    cit = {f['typeName']: f.get('value') for f in ((lv.get('metadataBlocks') or {}).get('citation') or {}).get('fields', [])}
    desc = ' '.join((x.get('dsDescriptionValue') or {}).get('value', '') for x in cit.get('dsDescription') or [] if isinstance(x, dict))
    files = []
    for f in lv.get('files') or []:
        df = f.get('dataFile') or {}
        files.append({'name': ((f.get('directoryLabel') + '/') if f.get('directoryLabel') else '') + (df.get('originalFileName') or df.get('filename') or ''),
                      'size': df.get('originalFileSize') or df.get('filesize'), 'checksum': (df.get('checksum') or {}).get('value') or df.get('md5'),
                      'restricted': f.get('restricted'), 'url': f'https://{host}/api/access/datafile/{df.get("id")}?format=original'})
    return {'status': st, 'files': files, 'title': cit.get('title'), 'description': strip_html(desc)[:6000], 'host': host,
            'license': (lv.get('license') or {}).get('name') if isinstance(lv.get('license'), dict) else lv.get('license'),
            'access': 'restricted' if files and all(f.get('restricted') for f in files) else ('partly_restricted' if any(f.get('restricted') for f in files) else 'open'),
            'terms_of_access': (lv.get('termsOfAccess') or '')[:300]}


def L_mendeley(c):
    did = c['cid'].split(':', 1)[1].split('.')[0]
    st, j, d = jget(f'https://data.mendeley.com/public-api/datasets/{did}', interval=2.0)
    if st != 200 or not isinstance(j, dict):
        return {'status': st, 'error': (d['text'] or '')[:200]}
    ver = str(j.get('version') or 1)
    fol, files = jget(f'https://data.mendeley.com/public-api/datasets/{did}/folders/{ver}', interval=2.0), []
    folders = fol[1] if isinstance(fol[1], list) else []
    for fid in ['root'] + [str(f['id']) for f in folders]:
        st2, j2, _ = jget(f'https://data.mendeley.com/public-api/datasets/{did}/files?' + urllib.parse.urlencode({'folder_id': fid, 'version': ver}), interval=2.0)
        for f in j2 or [] if isinstance(j2, list) else []:
            cd = f.get('content_details') or {}
            files.append({'name': f.get('filename'), 'size': cd.get('size'), 'checksum': cd.get('sha256_hash'), 'url': cd.get('download_url')})
    return {'status': st, 'files': files, 'title': j.get('name'), 'description': strip_html(j.get('description'))[:6000],
            'license': (j.get('data_licence') or {}).get('short_name'), 'access': 'open', 'version': ver}


def L_openneuro(c):
    ds = c['cid'].split(':', 1)[1]
    files, tok, n = [], None, 0
    while n < 200:
        n += 1
        p = {'list-type': '2', 'prefix': ds + '/'}
        if tok:
            p['continuation-token'] = tok
        d = http('https://s3.amazonaws.com/openneuro.org?' + urllib.parse.urlencode(p), interval=0.2)
        if d['status'] != 200:
            return {'status': d['status'], 'files': files, 'error': (d['text'] or '')[:200]}
        for k, s in re.findall(r'<Key>([^<]+)</Key>.*?<Size>(\d+)</Size>', d['text'], re.S):
            files.append({'name': k[len(ds) + 1:], 'size': int(s), 'url': 'https://s3.amazonaws.com/openneuro.org/' + urllib.parse.quote(k)})
        m = re.search(r'<NextContinuationToken>([^<]+)<', d['text'])
        if not m:
            break
        tok = m.group(1)
    desc = http(f'https://s3.amazonaws.com/openneuro.org/{ds}/dataset_description.json', interval=0.2)
    out = {'status': 200, 'files': files, 'access': 'open'}
    try:
        dj = json.loads(desc['text'])
        out.update({'title': dj.get('Name'), 'license': dj.get('License'), 'creators': dj.get('Authors')})
    except Exception:  # noqa: BLE001
        pass
    return out


def L_dandi(c):
    did = c['cid'].split(':', 1)[1]
    st, j, d = jget(f'https://api.dandiarchive.org/api/dandisets/{did}/', interval=0.5)
    if st != 200 or not isinstance(j, dict):
        return {'status': st, 'error': (d['text'] or '')[:200]}
    v = (j.get('most_recent_published_version') or j.get('draft_version') or {}).get('version', 'draft')
    url, files = f'https://api.dandiarchive.org/api/dandisets/{did}/versions/{v}/assets/?page_size=1000', []
    while url:
        st2, j2, _ = jget(url, interval=0.5)
        if st2 != 200 or not isinstance(j2, dict):
            break
        for a in j2.get('results') or []:
            files.append({'name': a.get('path'), 'size': a.get('size'),
                          'url': f'https://api.dandiarchive.org/api/assets/{a.get("asset_id")}/download/'})
        url = j2.get('next')
    st3, j3, _ = jget(f'https://api.dandiarchive.org/api/dandisets/{did}/versions/{v}/', interval=0.5)
    j3 = j3 if isinstance(j3, dict) else {}
    return {'status': st, 'files': files, 'title': j3.get('name'), 'description': (j3.get('description') or '')[:6000],
            'license': ' '.join(j3.get('license') or []), 'access': j.get('embargo_status'),
            'species': [s.get('name') for s in ((j3.get('assetsSummary') or {}).get('species') or [])]}


def L_hf(c):
    rid = c['cid'].split(':', 1)[1]
    st, j, d = jget(f'https://huggingface.co/api/datasets/{rid}/tree/main?recursive=true', interval=1.0)
    files = [{'name': x.get('path'), 'size': x.get('size'), 'checksum': (x.get('lfs') or {}).get('oid'),
              'url': f'https://huggingface.co/datasets/{rid}/resolve/main/{x.get("path")}'}
             for x in (j or []) if isinstance(j, list) and x.get('type') == 'file']
    st2, j2, _ = jget(f'https://huggingface.co/api/datasets/{rid}', interval=1.0)
    j2 = j2 if isinstance(j2, dict) else {}
    return {'status': st, 'files': files, 'access': 'gated' if j2.get('gated') else ('private' if j2.get('private') else 'open'),
            'license': ' '.join(t for t in j2.get('tags') or [] if t.startswith('license:')),
            'keywords': j2.get('tags') or [], 'error': None if st == 200 else (d['text'] or '')[:200]}


def L_physionet(c):
    slug = c['cid'].split(':', 1)[1]
    m = re.search(r'physionet\.org/(?:content|files)/([^/]+)/([^/]+)/', (c.get('landing') or c.get('url') or '') + '/')
    if m:
        slug, ver = m.group(1), m.group(2)
    else:
        ver = c.get('version')
    st, j, d = jget('https://physionet.org/api/v1/project/published/', interval=1.0)
    out = {'status': st}
    for x in (j if isinstance(j, list) else []):
        if x.get('slug') == slug and (not ver or x.get('version') == ver):
            ver = ver or x.get('version')
            out.update({'title': x.get('title'), 'description': strip_html(x.get('abstract'))[:6000],
                        'access': x.get('access_policy'),
                        'license': (x.get('license') or {}).get('name') if isinstance(x.get('license'), dict) else x.get('license')})
    if ver:
        dd = http(f'https://physionet.org/files/{slug}/{ver}/SHA256SUMS.txt', interval=1.0, max_bytes=30_000_000)
        if dd['status'] == 200:
            out['files'] = [{'name': ln.split(' ', 1)[1].strip(), 'checksum': 'sha256:' + ln.split(' ', 1)[0],
                             'url': f'https://physionet.org/files/{slug}/{ver}/' + ln.split(' ', 1)[1].strip()}
                            for ln in dd['text'].splitlines() if ' ' in ln]
        else:
            out['error'] = f'sha256sums {dd["status"]}'
    return out


def L_github(c):
    repo = c['cid'].split(':', 1)[1]
    st, j, d = jget(f'https://api.github.com/repos/{repo}/git/trees/HEAD?recursive=1', interval=65.0)   # 60/h anonymous
    if st != 200 or not isinstance(j, dict):
        return {'status': st, 'error': (d['text'] or '')[:200], 'files': [{'name': p} for p in c.get('code_paths') or []] or None}
    return {'status': st, 'files': [{'name': x['path'], 'size': x.get('size'),
                                     'url': f'https://raw.githubusercontent.com/{repo}/HEAD/{x["path"]}'}
                                    for x in j.get('tree') or [] if x.get('type') == 'blob'],
            'truncated': j.get('truncated'), 'access': 'open'}


def scidb_access(details):
    """(access, share_status, can_view) from ScienceDB's dataset details JSON (data.canView, data.Content.shareStatus).
    RESTRICTED / EMBARGO, or canView false (e.g. PUBLIC with status -3, psych.00713), mean every file answers 403."""
    d = (details or {}).get('data') if isinstance(details, dict) else None
    if not isinstance(d, dict):
        return 'open', None, None
    ct = d.get('Content') if isinstance(d.get('Content'), dict) else {}
    share, can_view = ct.get('shareStatus'), d.get('canView')
    if share == 'EMBARGO':
        return f"embargo (ScienceDB EMBARGO until {ct.get('protectDay') or '?'})", share, can_view
    if share == 'RESTRICTED':
        return 'restricted (ScienceDB RESTRICTED)', share, can_view
    if can_view is False:
        return f'restricted (ScienceDB {share or "?"}, canView=false)', share, can_view
    return 'open', share, can_view


def L_sciencedb(c):
    dsid = c.get('dataSetId')
    if not dsid and c.get('landing'):
        m = re.search(r'dataSetId=([0-9a-f]+)', c['landing'])
        dsid = m.group(1) if m else None
    if not dsid:
        return {'status': None, 'error': 'no_dataSetId'}
    version = c.get('version') or 'V1'
    files, stack, n = [], [{'path': '/' + version, 'lastIndex': 0}], 0
    while stack and n < 300:
        n += 1
        cur = stack.pop()
        body = {'path': cur['path'], 'lastIndex': cur['lastIndex'], 'dataSetId': dsid, 'version': version, 'pageSize': 100}
        st, j, d = jget('https://www.scidb.cn/api/gin-sdb-filetree/public/file/childrenFileListByPath', method='POST', body=body, interval=1.5)
        if st != 200 or not isinstance(j, dict) or j.get('code') != 20000 or not isinstance(j.get('data'), list):
            if n == 1 and version == 'V1':
                version = 'V2'
                stack = [{'path': '/V2', 'lastIndex': 0}]
                continue
            return {'status': st, 'files': files, 'error': 'scidb ' + str((j or {}).get('code') if isinstance(j, dict) else st), 'dataSetId': dsid}
        items = j['data']
        for f in items:
            if f.get('dir'):
                stack.append({'path': f['path'], 'lastIndex': 0})
            else:
                files.append({'name': f.get('path'), 'size': f.get('size'), 'checksum': f.get('md5'),
                              'url': 'https://download.scidb.cn/download?fileId=' + str(f.get('id')) if f.get('id') else None})
        if len(items) == 100:
            stack.append({'path': cur['path'], 'lastIndex': cur['lastIndex'] + 100})
    st, j, d = jget(f'https://www.scidb.cn/api/sdb-dataset-service/dataset/details/{dsid}?version={version}&mode=front',
                    interval=1.5)
    access, share, can_view = scidb_access(j if st == 200 else None)
    return {'status': 200, 'files': files, 'dataSetId': dsid, 'version': version, 'access': access,
            'share_status': share, 'can_view': can_view}


def L_nemar(land):
    """NEMAR dataset files from the nemarDatasets GitHub tree at the DOI's version tag (?v=v1.0.2), not HEAD: data.nemar.org
    serves /<id>/<version>/<path>, and HEAD sizes belong to later versions (size-mismatch loop, debug 2026-11-04 N1)."""
    nm = re.search(r'(nm\d{6}|on\d{6})', land)
    if not nm:
        return None
    v = re.search(r'[?&]v=(v\d+(?:\.\d+)*)', land)
    ref = v.group(1) if v else 'HEAD'
    st, j, d = jget(f'https://api.github.com/repos/nemarDatasets/{nm.group(1)}/git/trees/{ref}?recursive=1', interval=65.0)
    if st == 200 and isinstance(j, dict):
        return {'status': 200, 'nemar_id': nm.group(1), 'nemar_ref': ref, 'access': 'open',
                'files': [{'name': x['path'], 'size': x.get('size')} for x in j.get('tree') or [] if x.get('type') == 'blob']}
    return {'status': st, 'nemar_id': nm.group(1), 'nemar_ref': ref, 'error': 'nemar github ' + str(st)}


def L_doi(c):
    doi = c['cid'].split(':', 1)[1]
    land = doi_host(doi)
    out = {'landing': land}
    if not land:
        return {**out, 'status': None, 'error': 'doi_unresolved'}
    host = urllib.parse.urlparse(land).netloc
    out['landing_host'] = host
    m = re.search(r'figshare\.com/.*?/(\d{5,})(?:/\d+)?/?$', land) or re.search(r'figshare\.com/articles/(?:[^/]+/)*(\d{5,})', land)
    if 'figshare' in host and m:
        return {**out, **L_figshare({'cid': 'figshare:' + m.group(1)})}
    if 'dataset.xhtml' in land or '/dataverse/' in land or 'citation?persistentId' in land:
        return {**out, **L_dataverse({'cid': 'dataverse:' + doi, 'landing': land})}
    if 'zenodo.org' in host:
        rid = re.search(r'/(\d+)', land)
        if rid:
            return {**out, **L_zenodo({'cid': 'zenodo:' + rid.group(1)})}
    if 'osf.io' in host:
        nid = re.search(r'osf\.io/([a-z0-9]{5})', land)
        if nid:
            return {**out, **L_osf({'cid': 'osf:' + nid.group(1)})}
    if 'data.mendeley.com' in host:
        mid = re.search(r'datasets/([a-z0-9]+)', land)
        if mid:
            return {**out, **L_mendeley({'cid': 'mendeley:' + mid.group(1)})}
    if 'datadryad.org' in host:
        return {**out, **L_dryad({'cid': 'dryad:' + doi})}
    if 'physionet.org' in host:
        return {**out, **L_physionet({'cid': 'physionet:x', 'landing': land})}
    if 'nemar.org' in host:
        r = L_nemar(land)
        if r:
            return {**out, **r}
    if 'ieee-dataport.org' in host:
        return {**out, 'status': 'gated_login', 'access': 'restricted (IEEE DataPort login/subscription)', 'files': None}
    rm = re.search(r'/records/([a-z0-9]{5}-[a-z0-9]{5}|\d+)', land)
    if rm and host not in ('zenodo.org',):
        st, j, d = jget(f'https://{host}/api/records/{rm.group(1)}', interval=1.5)
        if st == 200 and isinstance(j, dict):
            md = j.get('metadata') or {}
            st2, j2, _ = jget(f'https://{host}/api/records/{rm.group(1)}/files', interval=1.5)
            ents = (j2 or {}).get('entries') or [] if isinstance(j2, dict) else []
            return {**out, 'status': 200, 'invenio': host, 'title': md.get('title'),
                    'description': strip_html(md.get('description'))[:6000],
                    'access': ((j.get('access') or {}).get('files')) or 'open',
                    'license': ' '.join((x.get('id') or '') for x in md.get('rights') or []),
                    'files': [{'name': e.get('key'), 'size': e.get('size'), 'checksum': e.get('checksum'),
                               'url': ((e.get('links') or {}).get('content'))} for e in ents]}
    if 'scidb.cn' in host:
        return {**out, **L_sciencedb({'cid': 'sciencedb:' + doi, 'landing': land})}
    return {**out, **landing_scrape(land, host)}


DATA_NAME = re.compile(r'([\w\-. %()]+\.(?:snirf|nirs|oxy3|oxy4|oxy5|oxyproj|wl1|wl2|nirx|hdr|evt|tri|xdf|fif|edf|bdf|set|mat|csv|tsv|txt|'
                       r'xlsx|zip|rar|7z|tar|tgz|gz|h5|hdf5|nwb|npy|npz|json))(?=["<\s?&#/]|$)', re.I)


BAD_HOSTS = {}


def landing_scrape(land, host):
    """No file API: read the public landing HTML (<= 5 MB) and keep file names that appear in links/text.
    Unreachable hosts are skipped after 2 failures (timeouts must not stall the lister)."""
    if BAD_HOSTS.get(host, 0) >= 2:
        return {'status': 'landing_only', 'error': f'host_unreachable_skipped:{host}'}
    d = http(land, interval=2.0, max_bytes=5_000_000, retries=1, timeout=30, max_wait=30)
    if d['status'] is None or d['status'] >= 500:
        BAD_HOSTS[host] = BAD_HOSTS.get(host, 0) + 1
    if d['status'] != 200:
        return {'status': 'landing_only', 'error': f'no_public_file_api:{host} landing {d["status"]}'}
    names = []
    for m in DATA_NAME.finditer(urllib.parse.unquote(d['text'] or '')):
        n = m.group(1).strip().split('/')[-1]
        if n.lower().endswith('.json') and 'ld+json' in n.lower():
            continue
        if n not in names and not re.match(r'(?i)(jquery|bootstrap|app|main|bundle|vendor|manifest|config|package)', n):
            names.append(n)
    gated = bool(re.search(r'(?i)(log ?in to download|sign in to download|request access|restricted access|access request|'
                           r'subscribe|embargoed|data use agreement)', d['text'] or ''))
    return {'status': 'landing_html', 'files': [{'name': n} for n in names[:2000]], 'landing_gated_words': gated,
            'error': None if names else f'no_file_names_in_landing:{host}'}


def L_other(c):
    cid = c['cid']
    kind, rest = cid.split(':', 1) if ':' in cid else ('', cid)
    rest = rest.lstrip(':')
    if cid.startswith('kaggle:'):
        st, j, d = jget('https://www.kaggle.com/api/v1/datasets/list/' + cid.split(':', 1)[1], interval=3.0)
        fl = (j or {}).get('datasetFiles') if isinstance(j, dict) else None
        if st == 200 and fl is not None:
            return {'status': 200, 'files': [{'name': f.get('name'), 'size': f.get('totalBytes')} for f in fl], 'access': 'open'}
        return {'status': st, 'error': 'kaggle files ' + str(st) + ' ' + (d['text'] or '')[:100]}
    url = c.get('url') or ''
    if not url.startswith('http'):
        m = re.match(r':?(url|gin|nitrc|figshare_private):(.+)', cid.lstrip(':'))
        if m and m.group(1) == 'url':
            url = 'https://' + m.group(2)
        elif m and m.group(1) == 'gin':
            url = 'https://gin.g-node.org/' + m.group(2)
        elif m and m.group(1) == 'nitrc':
            url = 'https://www.nitrc.org/frs/?group_id=' + m.group(2)
        elif m and m.group(1) == 'figshare_private':
            url = 'https://figshare.com/s/' + m.group(2)
    if not url:
        return {'status': None, 'error': 'no_url'}
    return {'landing': url, **landing_scrape(url, urllib.parse.urlparse(url).netloc)}


LISTERS = {'zenodo': L_zenodo, 'figshare': L_figshare, 'osf': L_osf, 'dryad': L_dryad, 'dataverse': L_dataverse,
           'mendeley': L_mendeley, 'openneuro': L_openneuro, 'dandi': L_dandi, 'hf': L_hf, 'physionet': L_physionet,
           'github': L_github, 'sciencedb': L_sciencedb, 'doi': L_doi, 'other': L_other}


def do_list(out, group):
    cands = [c for c in read_jsonl(os.path.join(out, 'candidates.jsonl')) if c['group'] == group]
    local = os.path.join(WORK, 'out')
    pub = Publisher(local, os.path.join(out, 'lists'), every=180)
    prev = prev_files()
    def _lists_all():
        rows_ = []
        for lf in glob.glob(os.path.join(out, 'lists', f'{group}.jsonl')) + glob.glob(os.path.join(out, 'lists', f'{group}-*.jsonl')):
            rows_ += read_jsonl(lf)
        return rows_
    done = {r['cid'] for r in _lists_all()
            if r.get('status') is not None and not str(r.get('error') or '').startswith('exception')
            and str(r.get('status')) not in os.environ.get('REDO_STATUS', '').split(',')}
    suffix = os.environ.get('LIST_SUFFIX', '')
    fn = os.path.join(local, f'{group}{suffix}.jsonl')
    if not suffix and os.path.exists(os.path.join(out, 'lists', f'{group}.jsonl')):
        import shutil
        shutil.copyfile(os.path.join(out, 'lists', f'{group}.jsonl'), fn)
    # fNIRS-worded titles first (OSF budget), then the rest
    cands.sort(key=lambda c: (0 if re.search(r'nirs|near.?infrared|hyperscan|optical|hemodynam', c.get('title') or '', re.I) else 1))
    if os.environ.get('ORDER') == 'reverse':
        cands = cands[::-1]
    log('list', group, len(cands), 'already', len(done))
    for i, c in enumerate(cands):
        if i % 25 == 0 and i:
            done |= {r['cid'] for r in _lists_all()}
        if c['cid'] in done:
            continue
        res = None
        if group == 'github' and 'ghcode' not in c['origins'] and not re.search(
                r'(?i)\bdata(set)?s?\b|recordings?|corpus', (c.get('title') or '') + ' ' + (c.get('description') or '')):
            res = {'status': 'skipped_code_repo', 'files': None}
        elif c.get('files'):
            res = {'status': 'from_harvest', 'files': c['files']}
        elif c['cid'] in prev and group not in ('openneuro',):
            res = {'status': 'from_prev_stage2', **prev[c['cid']]}
        if res is None or group in ('figshare',) and res.get('status') == 'from_harvest' and not res.get('files'):
            try:
                res = LISTERS[group](c)
            except Exception as e:  # noqa: BLE001
                res = {'status': None, 'error': 'exception:' + repr(e)[:200]}
        res['cid'] = c['cid']
        with open(fn, 'a') as f:
            f.write(json.dumps(res, ensure_ascii=False) + '\n')
        if i % 20 == 0:
            log(group, i, '/', len(cands), c['cid'], res.get('status'), len(res.get('files') or []), STATS['requests'])
        pub.maybe()
    pub.maybe(force=True)
    log('DONE list', group, STATS)


# ----------------------------------------------------------------- peeks (range reads)
def range_get(url, start, end, interval=1.0):
    return http(url, headers={'Range': f'bytes={start}-{end}'}, interval=interval, max_bytes=end - start + 2, cache=True)


def head_len(url, interval=1.0):
    d = http(url, method='HEAD', interval=interval, cache=True)
    try:
        return int(d['headers'].get('Content-Length') or d['headers'].get('content-length') or 0), d
    except ValueError:
        return 0, d


def raw_range(url, start, end, interval=1.0):
    import urllib.request
    import urllib.error
    from common import UA, _host, _last, _lock
    h = _host(url)
    with _lock:
        w = _last.get(h, 0) + interval - time.time()
        if w > 0:
            time.sleep(w)
        _last[h] = time.time()
    STATS['requests'] += 1
    if end - start + 1 > 64_000_000:
        return None, b'', {'error': 'refused_read_over_64MB'}
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Range': f'bytes={start}-{end}'})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read(min(end - start + 1, 64_000_000) if end >= start else 65536)
                return r.status, data, dict(r.headers)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                ra = (e.headers or {}).get('Retry-After')
                time.sleep(float(ra) if ra and str(ra).isdigit() else 10 * 2 ** attempt)
                continue
            return e.code, b'', dict(e.headers or {})
        except Exception as e:  # noqa: BLE001
            if attempt < 3:
                time.sleep(10 * 2 ** attempt)
                continue
            return None, repr(e).encode(), {}


def total_size(headers):
    cr = headers.get('Content-Range') or headers.get('content-range') or ''
    m = re.search(r'/(\d+)$', cr)
    return int(m.group(1)) if m else None


def zip_list(url, size=None, interval=1.0):
    st, data, hdr = raw_range(url, 0, 0, interval)   # learn total size + range support
    if st not in (200, 206):
        return None, f'range_status {st}'
    size = size or total_size(hdr)
    if st == 200 or not size:
        return None, 'no_range_support'
    tail = min(size, (1 << 16) + 22)
    st, data, _ = raw_range(url, size - tail, size - 1, interval)
    i = data.rfind(b'PK\x05\x06')
    if i < 0:
        return None, 'no_eocd'
    n_entries, cd_size, cd_off = struct.unpack('<HII', data[i + 10:i + 20])
    if cd_off == 0xFFFFFFFF or n_entries == 0xFFFF:
        j = data.rfind(b'PK\x06\x06')
        if j >= 0:
            n_entries, cd_size, cd_off = struct.unpack('<QQQ', data[j + 32:j + 56])
    if cd_size > 64_000_000:
        return None, 'cd_too_big'
    if size - tail <= cd_off:
        cd = data[cd_off - (size - tail): cd_off - (size - tail) + cd_size]
    else:
        st, cd, _ = raw_range(url, cd_off, cd_off + cd_size - 1, interval)
    names, p = [], 0
    while p + 46 <= len(cd) and cd[p:p + 4] == b'PK\x01\x02':
        csize, usize = struct.unpack('<II', cd[p + 20:p + 28])
        nlen, elen, clen = struct.unpack('<HHH', cd[p + 28:p + 34])
        name = cd[p + 46:p + 46 + nlen].decode('utf-8', 'replace')
        names.append({'name': name, 'size': usize})
        p += 46 + nlen + elen + clen
    return names, None


HB_TOKENS = re.compile(r'(?i)\b(hbo2?|hbr|hhb|hbt|o2hb|oxy[-_ ]?h|deoxy|oxyhemo|oxyhaemo|totalhb|hb[_ ]?oxy|hb[_ ]?deoxy|'
                       r'probe\s*\d|ch\s*\d+|channel|wavelength|780|830|850|760|optode|sampling period|mes_|abs\s*\d|'
                       r'od\b|optical density|raw intensity|intensity|source|detector|s\d+[-_]?d\d+)')
DERIV_TOKENS = re.compile(r'(?i)(beta|glm|t[-_ ]?value|tstat|p[-_ ]?value|block[-_ ]?aver|average|mean[_ ]|feature|connectivity|'
                          r'coherence|statistic|summary|results?|anova|correlation matrix)')


def peek_text(url, interval=1.0):
    st, data, hdr = raw_range(url, 0, 65535, interval)
    if st not in (200, 206):
        return {'status': st}
    txt = data[:65536].decode('utf-8', 'replace')
    lines = txt.splitlines()
    numeric = sum(1 for ln in lines if re.match(r'^\s*[-+]?\d', ln) and len(re.findall(r'[-+]?\d+\.?\d*(?:e[-+]?\d+)?', ln)) >= 3)
    return {'status': st, 'size': total_size(hdr), 'head': txt[:600], 'n_lines_64k': len(lines), 'numeric_lines': numeric,
            'hb_tokens': sorted({m.lower() for m in HB_TOKENS.findall(txt[:20000])})[:20],
            'deriv_tokens': sorted({m.lower() for m in DERIV_TOKENS.findall(txt[:5000])})[:10],
            'nirs_in_head': sorted({m.lower() for m in re.findall(r'(?i)fnirs_cw_amplitude|fnirs_od|fnirs|\bnirs\b|\bhbo\b|\bhbr\b|'
                                                                    r'S\d+_D\d+ \d{3}|nirx|nirstar|aurora|oxysoft|wavelength', data[:65536].decode('latin-1'))})[:10],
            'magic': data[:8].hex()}


def peek_mat(url, size, interval=1.0):
    if size and size > 40_000_000:
        st, data, hdr = raw_range(url, 0, 4095, interval)
        return {'status': st, 'magic': data[:128].decode('latin-1', 'replace'), 'note': 'header_only_large'}
    st, data, hdr = raw_range(url, 0, (size or 40_000_000) - 1, interval)
    if st not in (200, 206):
        return {'status': st}
    out = {'status': st, 'magic': data[:116].decode('latin-1', 'replace')}
    try:
        import scipy.io
        vs = scipy.io.whosmat(io.BytesIO(data))
        out['vars'] = [[n, list(s), t] for n, s, t in vs][:40]
    except Exception as e:  # noqa: BLE001
        out['vars_error'] = repr(e)[:150]
        if data[:8] == b'\x89HDF\r\n\x1a\n' or b'HDF' in data[512:520]:
            try:
                import h5py
                with h5py.File(io.BytesIO(data), 'r') as h:
                    out['vars'] = [[k, list(getattr(h[k], 'shape', []) or []), type(h[k]).__name__] for k in list(h.keys())[:40]]
            except Exception as e2:  # noqa: BLE001
                out['h5_error'] = repr(e2)[:150]
    return out


def classify_files(files):
    exts = {}
    for f in files or []:
        e = ext_of(f.get('name') or '')
        exts[e] = exts.get(e, 0) + 1
    strong = sorted(e for e in exts if e in STRONG)
    nirx = {'wl1', 'wl2'} <= set(exts) or ('hdr' in exts and ('wl1' in exts or 'evt' in exts and 'inf' in exts))
    bids_nirs = any(re.search(r'_nirs\.(snirf|json|tsv)$', f.get('name') or '') for f in files or [])
    cont = sorted(e for e in exts if e in CONTAINER)
    return exts, strong, nirx, bids_nirs, cont


def pick_peeks(c, files):
    """Small number of files per candidate: every archive (members), plus the 3 smallest data files per ext."""
    picks, byext = [], {}
    for f in files or []:
        e = ext_of(f.get('name') or '')
        if not f.get('url'):
            continue
        if e in ('zip',):
            picks.append(('zip', f))
        elif e in ('rar', 'tar', '7z'):
            picks.append(('archhead', f))
        elif e in ('csv', 'txt', 'tsv', 'dat', 'mat', 'json', 'xdf', 'hdr', 'set', 'fif', 'edf', 'nwb', 'h5', 'hdf5'):
            byext.setdefault(e, []).append(f)
    picks = sorted(picks, key=lambda x: x[1].get('size') or 0)[:6]
    for e, fs in byext.items():
        for f in sorted(fs, key=lambda x: x.get('size') or 0)[:2]:
            picks.append((e, f))
    return picks[:14]


def do_peek(out, group):
    lists = {}
    for lf in sorted(glob.glob(os.path.join(out, 'lists', f'{group}.jsonl')) + glob.glob(os.path.join(out, 'lists', f'{group}-*.jsonl'))):
        for r in read_jsonl(lf):
            lists[r['cid']] = r
    cands = {c['cid']: c for c in read_jsonl(os.path.join(out, 'candidates.jsonl')) if c['group'] == group}
    local = os.path.join(WORK, 'out')
    pub = Publisher(local, os.path.join(out, 'peeks'), every=180)
    fn = os.path.join(local, f'{group}{os.environ.get("PEEK_SUFFIX", "")}.jsonl')
    prevp = os.path.join(out, 'peeks', f'{group}{os.environ.get("PEEK_SUFFIX", "")}.jsonl')
    _prows = []
    for pf in glob.glob(os.path.join(out, 'peeks', f'{group}.jsonl')) + glob.glob(os.path.join(out, 'peeks', f'{group}-*.jsonl')):
        if os.environ.get('PEEK_ONLY_ARCH') and not pf.endswith('-arch.jsonl'):
            continue
        _prows += read_jsonl(pf)
    pdone = {r['cid'] for r in _prows
             if not any(str(x.get('error') or '').startswith('exception') or x.get('status') in (None, 429, 500, 502, 503, 504)
                        and x.get('kind') != 'zip' for x in r.get('peeks') or [])}
    if os.path.exists(prevp):
        import shutil
        shutil.copyfile(prevp, fn)
    iv = {'zenodo': 2.1, 'figshare': 1.5, 'osf': 2.0, 'github': 1.0}.get(group, 1.0)
    todo = []
    for cid, r in lists.items():
        files = r.get('files') or []
        c = cands.get(cid, {})
        title = (r.get('title') or c.get('title') or '') + ' ' + (r.get('description') or c.get('description') or '')[:3000]
        ok, fam, reason = fnirs_match(title, '', ' '.join(r.get('keywords') or c.get('keywords') or []))
        exts, strong, nirx, bids, cont = classify_files(files)
        if os.environ.get('PEEK_ONLY_ARCH'):
            if strong or nirx or bids or not any(ext_of(f.get('name') or '') in ('rar', 'tar', '7z') for f in files):
                continue
            files = [f for f in files if ext_of(f.get('name') or '') in ('rar', 'tar', '7z')]
        elif (strong or nirx or bids) or not cont or cid in pdone:
            continue
        todo.append((cid, files, ok))
    todo.sort(key=lambda x: not x[2])
    log('peek', group, len(todo))
    for i, (cid, files, ok) in enumerate(todo):
        res = {'cid': cid, 'peeks': []}
        for kind, f in pick_peeks(None, files):
            url = f['url']
            if group == 'figshare' and 'ndownloader' in url:
                pass
            try:
                if kind == 'zip':
                    names, err = zip_list(url, f.get('size'), iv)
                    res['peeks'].append({'file': f['name'], 'kind': 'zip', 'error': err, 'n_members': len(names or []),
                                         'members': (names or [])[:3000]})
                elif kind == 'archhead':
                    st_, data_, hdr_ = raw_range(url, 0, 262143, iv)
                    txt_ = data_.decode('latin-1', 'replace') if st_ in (200, 206) else ''
                    names_ = sorted({m.group(1) for m in DATA_NAME.finditer(txt_)})[:300]
                    res['peeks'].append({'file': f['name'], 'kind': 'archhead', 'status': st_, 'members': [{'name': n} for n in names_],
                                         'n_members': len(names_), 'note': 'names found in the first 256 KB (rar/tar headers)'})
                elif kind == 'mat':
                    res['peeks'].append({'file': f['name'], 'kind': 'mat', **peek_mat(url, f.get('size'), iv)})
                else:
                    res['peeks'].append({'file': f['name'], 'kind': kind, **peek_text(url, iv)})
            except Exception as e:  # noqa: BLE001
                res['peeks'].append({'file': f.get('name'), 'kind': kind, 'error': 'exception:' + repr(e)[:150]})
        with open(fn, 'a') as fh:
            fh.write(json.dumps(res, ensure_ascii=False) + '\n')
        if i % 10 == 0:
            log(group, 'peek', i, '/', len(todo), cid, STATS['requests'])
        pub.maybe()
    pub.maybe(force=True)
    log('DONE peek', group)


if __name__ == '__main__':
    cmd = sys.argv[1]
    if cmd == 'build':
        build(sys.argv[2])
    elif cmd == 'list':
        do_list(sys.argv[2], sys.argv[3])
    elif cmd == 'peek':
        do_peek(sys.argv[2], sys.argv[3])
