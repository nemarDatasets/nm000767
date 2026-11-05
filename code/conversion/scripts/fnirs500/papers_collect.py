"""fNIRS dataset -> paper linking, collection routes (Voyager Job; stdlib only; polite per-host pacing via common.http).

    python3 papers_collect.py repo      -> R5/papers/r1_repo.jsonl      (route 1: repository metadata + files on disk)
    python3 papers_collect.py reverse   -> R5/papers/r2_reverse.jsonl   (route 2: Europe PMC full text / Crossref
                                                                         relation / DataCite citations)
    python3 papers_collect.py title     -> R5/papers/r3_title.jsonl     (route 3: Crossref + Europe PMC title/author/year)

One JSON line per (cid, reference): {cid, route, kind (doi/pmcid/pmid/url), value, relation, source, evidence}.
Each route also writes <route>.done with request statistics. HTTP cache: /work/cache, saved as R5/papers/cache/<job>.tar.
OpenAlex is NOT called here (shared no-key budget is $0.10/day per IP); candidate DOIs are resolved in papers_link.py
with free singleton gets.
"""
import json
import os
import re
import sys
import tarfile
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from common import CACHE, STATS, WORK, jget, http, log  # noqa: E402
from papers_lib import read_rows as _read_rows
from papers_lib import (P, R5, CITE_CUE, clean_doi, extract_ids, is_data_doi, jl, read_rows, split_creators,  # noqa: E402
                        surname_of, title_tokens)

os.makedirs(P, exist_ok=True)


def read_rows():  # noqa: F811
    rows = _read_rows()
    only = os.environ.get('ONLY')
    if only:
        rows = [r for r in rows if r['cid'] in only.split(',')]
    lim = int(os.environ.get('LIMIT') or 0)
    return rows[:lim] if lim else rows
JOB = os.environ.get('JOB_NAME', 'local')
MAILTO = 'b.aristimunha@gmail.com'


def restore():
    d = os.path.join(P, 'cache')
    n = 0
    if os.path.isdir(d):
        for fn in sorted(os.listdir(d)):
            if fn.endswith('.tar'):
                try:
                    with tarfile.open(os.path.join(d, fn)) as t:
                        t.extractall(CACHE)
                    n += 1
                except Exception as e:  # noqa: BLE001
                    log('cache tar fail', fn, e)
    log('restored cache tars', n)


def save_cache():
    d = os.path.join(P, 'cache')
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, f'{JOB}.tar')
    with tarfile.open(dst + '.part', 'w') as t:
        t.add(CACHE, arcname='.')
    os.replace(dst + '.part', dst)


def candidates():
    c = {}
    for x in jl(os.path.join(R5, 'verify', 'candidates.jsonl')):
        c[x.get('cid')] = x
    return c


def meta_by_cid():
    m = {}
    for fn in ('meta.jsonl', 'meta2.jsonl'):
        for x in jl(os.path.join(R5, 'census', fn)):
            m.setdefault(x.get('cid'), {}).update(x)
    return m


def dataset_dois(r, cand):
    ds = set()
    for s in (r.get('doi'), r.get('mirrors'), ' '.join(cand.get('aliases') or []), cand.get('doi')):
        for k, v, _ in extract_ids(s or ''):
            if k == 'doi' and is_data_doi(v):
                ds.add(v)
    cid = r['cid']
    m = re.match(r'^(?:doi|dataverse|dryad):(?:doi:)?(10\..*)$', cid)
    if m:
        ds.add(m.group(1).lower())
    if cid.startswith('zenodo:'):
        ds.add('10.5281/zenodo.' + cid.split(':', 1)[1])
    if cid.startswith('osf:'):
        ds.add('10.17605/osf.io/' + cid.split(':', 1)[1])
    if cid.startswith('mendeley:'):
        ds.add('10.17632/' + cid.split(':', 1)[1])
    return sorted(ds)


class Out:
    def __init__(self, name):
        self.path = os.path.join(WORK, name + '.jsonl')
        self.name = name
        self.f = open(self.path, 'w')
        self.n = 0

    def add(self, **kw):
        self.f.write(json.dumps(kw, ensure_ascii=False) + '\n')
        self.n += 1

    def close(self):
        self.f.close()
        dst = os.path.join(P, self.name + '.jsonl')
        os.system(f'cp {self.path} {dst}.part && mv {dst}.part {dst}')


def text_refs(out, cid, route, source, text, relation='text'):
    """Every DOI/PMID/PMCID in a text; relation 'text-cite-cue' when a citation cue sits in the 120 chars before."""
    seen = set()
    for k, v, snip in extract_ids(text):
        if (k, v) in seen:
            continue
        seen.add((k, v))
        rel = relation + ('-cue' if CITE_CUE.search(snip) else '')
        out.add(cid=cid, route=route, kind=k, value=v, relation=rel, source=source,
                evidence=re.sub(r'\s+', ' ', snip)[:300])


# ---------------------------------------------------------------- route 1
def datacite(out, cid, doi, extra):
    st, js, _ = jget('https://api.datacite.org/dois/' + urllib.parse.quote(doi, safe='') + '?affiliation=false')
    if st != 200 or not js:
        return None
    a = js['data']['attributes']
    for rel in a.get('relatedIdentifiers') or []:
        t, v = rel.get('relatedIdentifierType'), rel.get('relatedIdentifier') or ''
        kind = {'DOI': 'doi', 'PMID': 'pmid', 'URL': 'url', 'arXiv': 'doi'}.get(t)
        if not kind:
            continue
        if t == 'arXiv':
            v = '10.48550/arxiv.' + re.sub(r'^arxiv:', '', v, flags=re.I)
        if kind == 'url':
            ids = extract_ids(v)
            if ids:
                kind, v = ids[0][0], ids[0][1]
        else:
            v = clean_doi(v) if kind == 'doi' else v
        out.add(cid=cid, route='repo', kind=kind, value=v, relation=rel.get('relationType'), source='datacite:' + doi,
                evidence=f"DataCite relatedIdentifiers {rel.get('relationType')} {rel.get('relatedIdentifier')}")
    for dsc in a.get('descriptions') or []:
        text_refs(out, cid, 'repo', 'datacite-description:' + doi, dsc.get('description'))
    rels = js['data'].get('relationships') or {}
    for c in ((rels.get('citations') or {}).get('data') or []):
        out.add(cid=cid, route='reverse', kind='doi', value=clean_doi(c.get('id')), relation='DataCiteCitation',
                source='datacite-citations:' + doi, evidence=f'DataCite/Event Data citation of {doi}')
    extra['datacite_url'] = a.get('url')
    extra['datacite_title'] = ((a.get('titles') or [{}])[0]).get('title')
    return a


def zenodo(out, cid, rid, extra):
    st, js, _ = jget(f'https://zenodo.org/api/records/{rid}')
    if st != 200 or not js:
        return
    md = js.get('metadata') or {}
    extra['zenodo_conceptdoi'] = js.get('conceptdoi')
    for rel in md.get('related_identifiers') or []:
        v = rel.get('identifier') or ''
        sch = (rel.get('scheme') or '').lower()
        kind = 'doi' if sch == 'doi' else ('pmid' if sch == 'pmid' else ('doi' if sch == 'arxiv' else 'url'))
        if sch == 'arxiv':
            v = '10.48550/arxiv.' + re.sub(r'^arxiv:', '', v, flags=re.I)
        elif kind == 'url':
            ids = extract_ids(v)
            if ids:
                kind, v = ids[0][0], ids[0][1]
        else:
            v = clean_doi(v) if kind == 'doi' else v
        out.add(cid=cid, route='repo', kind=kind, value=v, relation=rel.get('relation') or rel.get('relation_type', {}).get('id'),
                source=f'zenodo:{rid}', evidence=f"Zenodo related_identifiers {rel.get('relation')} {rel.get('identifier')}")
    for ref in md.get('references') or []:
        text_refs(out, cid, 'repo', f'zenodo-references:{rid}', ref if isinstance(ref, str) else json.dumps(ref),
                  relation='References')
    text_refs(out, cid, 'repo', f'zenodo-description:{rid}', md.get('description'))
    text_refs(out, cid, 'repo', f'zenodo-notes:{rid}', md.get('notes'))


def osf(out, cid, nid, extra, depth=0):
    st, js, _ = jget(f'https://api.osf.io/v2/nodes/{nid}/')
    kind = 'nodes'
    if st != 200 or not js:
        st, js, _ = jget(f'https://api.osf.io/v2/registrations/{nid}/')
        kind = 'registrations'
        if st != 200 or not js:
            return
    a = js['data']['attributes']
    if a.get('article_doi'):
        out.add(cid=cid, route='repo', kind='doi', value=clean_doi(a['article_doi']), relation='OSF article_doi',
                source=f'osf:{nid}', evidence=f"OSF {kind} article_doi {a['article_doi']}")
    text_refs(out, cid, 'repo', f'osf-description:{nid}', a.get('description'))
    text_refs(out, cid, 'repo', f'osf-citation:{nid}', a.get('custom_citation'), relation='custom_citation')
    st, pj, _ = jget(f'https://api.osf.io/v2/{kind}/{nid}/preprints/')
    for p in (pj or {}).get('data') or []:
        pa = p.get('attributes') or {}
        links = p.get('links') or {}
        d = clean_doi(pa.get('doi') or links.get('preprint_doi') or '')
        if d:
            out.add(cid=cid, route='repo', kind='doi', value=d, relation='OSF preprint (supplemental node)',
                    source=f'osf:{nid}', evidence=f"OSF preprint {pa.get('title')} {d}")
        if pa.get('article_doi'):
            out.add(cid=cid, route='repo', kind='doi', value=clean_doi(pa['article_doi']),
                    relation='OSF preprint article_doi (published version)', source=f'osf:{nid}',
                    evidence=f"OSF preprint {pa.get('title')} -> article_doi {pa['article_doi']}")
    st, wj, _ = jget(f'https://api.osf.io/v2/{kind}/{nid}/wikis/')
    for w in ((wj or {}).get('data') or [])[:5]:
        u = ((w.get('links') or {}).get('download'))
        if u:
            d = http(u)
            if d['status'] == 200:
                text_refs(out, cid, 'repo', f'osf-wiki:{nid}', d['text'][:200000])
    # parent project (component datasets often have the paper on the parent)
    par = (((js['data'].get('relationships') or {}).get('parent') or {}).get('links') or {}).get('related', {})
    href = par.get('href') if isinstance(par, dict) else None
    if href and depth < 2:
        m = re.search(r'/nodes/([a-z0-9]{5})/', href)
        if m:
            osf(out, cid, m.group(1), extra, depth + 1)


def figshare(out, cid, fid, collection=False, extra=None):
    st, js, _ = jget(f"https://api.figshare.com/v2/{'collections' if collection else 'articles'}/{fid}")
    if st != 200 or not js:
        return
    for u in js.get('references') or []:
        ids = extract_ids(u)
        if ids:
            for k, v, s in ids:
                out.add(cid=cid, route='repo', kind=k, value=v, relation='figshare references', source=f'figshare:{fid}',
                        evidence=f'figshare references {u}'[:300])
        else:
            out.add(cid=cid, route='repo', kind='url', value=u, relation='figshare references', source=f'figshare:{fid}',
                    evidence=f'figshare references {u}'[:300])
    if js.get('resource_doi'):
        out.add(cid=cid, route='repo', kind='doi', value=clean_doi(js['resource_doi']), relation='figshare resource_doi',
                source=f'figshare:{fid}', evidence=f"figshare resource_doi {js['resource_doi']} {js.get('resource_title') or ''}"[:300])
    text_refs(out, cid, 'repo', f'figshare-description:{fid}', js.get('description'))
    for cf in js.get('custom_fields') or []:
        text_refs(out, cid, 'repo', f'figshare-custom:{fid}', json.dumps(cf))


def mendeley(out, cid, mid):
    st, js, _ = jget(f'https://data.mendeley.com/public-api/datasets/{mid}')
    if st != 200 or not js:
        return
    for a in js.get('articles') or []:
        d = clean_doi(a.get('doi') or (a.get('identifier') or ''))
        out.add(cid=cid, route='repo', kind='doi' if d else 'url', value=d or a.get('url') or json.dumps(a)[:200],
                relation='Mendeley articles', source=f'mendeley:{mid}', evidence=('Mendeley related article ' + json.dumps(a))[:300])
    for rl in js.get('related_links') or []:
        s = json.dumps(rl)
        ids = extract_ids(s)
        for k, v, _ in ids:
            out.add(cid=cid, route='repo', kind=k, value=v, relation='Mendeley related_links ' + str(rl.get('relation_type') or rl.get('type') or ''),
                    source=f'mendeley:{mid}', evidence=('Mendeley related link ' + s)[:300])
        if not ids and rl.get('href'):
            out.add(cid=cid, route='repo', kind='url', value=rl.get('href'), relation='Mendeley related_links',
                    source=f'mendeley:{mid}', evidence=('Mendeley related link ' + s)[:300])
    text_refs(out, cid, 'repo', f'mendeley-description:{mid}', js.get('description'))


def dryad(out, cid, doi):
    st, js, _ = jget('https://datadryad.org/api/v2/datasets/' + urllib.parse.quote('doi:' + doi, safe=''))
    if st != 200 or not js:
        return
    for rw in js.get('relatedWorks') or []:
        v = rw.get('identifier') or ''
        ids = extract_ids(v)
        k, vv = (ids[0][0], ids[0][1]) if ids else ('url', v)
        out.add(cid=cid, route='repo', kind=k, value=vv, relation='Dryad relatedWorks ' + str(rw.get('relationship')),
                source=f'dryad:{doi}', evidence=f"Dryad relatedWorks {rw.get('relationship')} {v}")
    for f in ('abstract', 'methods', 'usageNotes'):
        text_refs(out, cid, 'repo', f'dryad-{f}:{doi}', js.get(f))


def dataverse(out, cid, doi, host):
    st, js, _ = jget(f'https://{host}/api/datasets/:persistentId/?persistentId=doi:{doi}')
    if st != 200 or not js:
        return
    fields = (((js.get('data') or {}).get('latestVersion') or {}).get('metadataBlocks') or {}).get('citation', {}).get('fields') or []
    for f in fields:
        tn = f.get('typeName')
        if tn == 'publication':
            for pub in f.get('value') or []:
                s = json.dumps(pub)
                ids = extract_ids(s)
                for k, v, _ in ids:
                    out.add(cid=cid, route='repo', kind=k, value=v, relation='Dataverse publication (IsSupplementTo)',
                            source=f'dataverse:{host}:{doi}', evidence=('Dataverse publication ' + s)[:300])
                if not ids:
                    out.add(cid=cid, route='repo', kind='citation', value=s[:400], relation='Dataverse publication (IsSupplementTo)',
                            source=f'dataverse:{host}:{doi}', evidence=('Dataverse publication ' + s)[:300])
        elif tn in ('dsDescription', 'relatedMaterial', 'otherReferences', 'relatedDatasets', 'notesText'):
            text_refs(out, cid, 'repo', f'dataverse-{tn}:{host}', json.dumps(f.get('value')), relation=tn)


def openneuro(out, cid, ds):
    q = {'query': 'query($id: ID!){ dataset(id:$id){ latestSnapshot{ description{ ReferencesAndLinks HowToAcknowledge DatasetDOI } readme } } }',
         'variables': {'id': ds}}
    st, js, _ = jget('https://openneuro.org/crn/graphql', method='POST', body=q)
    snap = ((((js or {}).get('data') or {}).get('dataset') or {}).get('latestSnapshot') or {})
    d = snap.get('description') or {}
    for rl in d.get('ReferencesAndLinks') or []:
        text_refs(out, cid, 'repo', f'openneuro-ReferencesAndLinks:{ds}', rl, relation='ReferencesAndLinks')
    text_refs(out, cid, 'repo', f'openneuro-HowToAcknowledge:{ds}', d.get('HowToAcknowledge'), relation='HowToAcknowledge')
    text_refs(out, cid, 'repo', f'openneuro-README:{ds}', snap.get('readme'))


def dandi(out, cid, did):
    st, js, _ = jget(f'https://api.dandiarchive.org/api/dandisets/{did}/versions/draft/info/')
    md = (js or {}).get('metadata') or {}
    for rr in md.get('relatedResource') or []:
        s = json.dumps(rr)
        for k, v, _ in extract_ids(s):
            out.add(cid=cid, route='repo', kind=k, value=v, relation='DANDI relatedResource ' + str(rr.get('relation')),
                    source=f'dandi:{did}', evidence=s[:300])
    text_refs(out, cid, 'repo', f'dandi-description:{did}', md.get('description'))


def landing(out, cid, url, tag):
    d = http(url, max_bytes=3_000_000)
    if d['status'] == 200:
        t = d['text']
        text_refs(out, cid, 'repo', f'{tag}-landing', re.sub(r'<script.*?</script>', ' ', t, flags=re.S)[:400000])


TEXT_NAMES = re.compile(r'(readme|citation|dataset_description|description|about|info|reference|license|notes?)[^/]*\.(md|txt|json|cff|rst|yml|yaml)$|/readme$|/README[^/]*$', re.I)


def disk(out, cid, path):
    if not path or not os.path.isdir(path):
        return 0
    n = 0
    for root, dirs, files in os.walk(path):
        depth = root[len(path):].count('/')
        if depth > 3:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if not d.startswith(('sub-', '.git', 'derivatives', 'sourcedata'))][:40]
        for fn in files:
            fp = os.path.join(root, fn)
            if not TEXT_NAMES.search('/' + fn):
                continue
            try:
                if os.path.getsize(fp) > 2_000_000:
                    continue
                t = open(fp, errors='replace').read()
            except Exception:  # noqa: BLE001
                continue
            n += 1
            rel = os.path.relpath(fp, path)
            if fn == 'dataset_description.json':
                try:
                    dd = json.loads(t)
                    for x in dd.get('ReferencesAndLinks') or []:
                        text_refs(out, cid, 'repo', f'disk:{rel}:ReferencesAndLinks', x, relation='ReferencesAndLinks')
                    text_refs(out, cid, 'repo', f'disk:{rel}:HowToAcknowledge', dd.get('HowToAcknowledge'), relation='HowToAcknowledge')
                    continue
                except Exception:  # noqa: BLE001
                    pass
            text_refs(out, cid, 'repo', f'disk:{rel}', t, relation='README')
    return n


def cmd_repo():
    rows = read_rows()
    cand = candidates()
    meta = meta_by_cid()
    out = Out('r1_repo')
    side = open(os.path.join(WORK, 'r1_side.jsonl'), 'w')
    for i, r in enumerate(rows):
        cid = r['cid']
        c = cand.get(cid) or {}
        extra = {'cid': cid, 'dataset_dois': dataset_dois(r, c)}
        try:
            # texts we already hold
            text_refs(out, cid, 'repo', 'candidate-description', c.get('description'))
            mm = meta.get(cid) or {}
            text_refs(out, cid, 'repo', 'meta-dc_description', mm.get('dc_description'))
            for rt, d in mm.get('related') or []:
                pass   # DataCite related is re-fetched below with relation types
            for doi in extra['dataset_dois']:
                datacite(out, cid, doi, extra)
            rep, key = cid.split(':', 1) if not cid.startswith(':') else cid[1:].split(':', 1)
            if rep == 'zenodo':
                zenodo(out, cid, key, extra)
            elif rep == 'osf':
                osf(out, cid, key, extra)
            elif rep == 'figshare':
                figshare(out, cid, key, extra=extra)
            elif rep == 'figshare_collection':
                figshare(out, cid, key, collection=True, extra=extra)
            elif rep == 'mendeley':
                mendeley(out, cid, key)
            elif rep == 'dryad':
                dryad(out, cid, re.sub(r'^doi:', '', key))
            elif rep == 'openneuro':
                openneuro(out, cid, key)
            elif rep == 'dandi':
                dandi(out, cid, key)
            if rep in ('dataverse', 'doi') or 'dataset.xhtml' in (r.get('url') or '') or 'persistentId' in (r.get('url') or ''):
                u = extra.get('datacite_url') or r.get('url') or ''
                host = urllib.parse.urlparse(u).netloc
                doi = re.sub(r'^(?:doi:)', '', key) if rep in ('dataverse', 'doi') else ''
                if host and doi and host not in ('doi.org', 'dx.doi.org'):
                    dataverse(out, cid, doi.lower(), host)
            if rep in ('physionet', 'url', 'nitrc', 'gin', 'github', 'kaggle', 'sciencedb') and r.get('url', '').startswith('http'):
                landing(out, cid, r['url'], rep)
            if rep == 'gin':
                for fn in ('datacite.yml', 'README.md'):
                    d = http(f"https://gin.g-node.org/{key}/raw/master/{fn}")
                    if d['status'] == 200:
                        text_refs(out, cid, 'repo', f'gin-{fn}', d['text'], relation='datacite.yml' if fn.endswith('yml') else 'README')
            if rep == 'github' and not os.path.isdir(r.get('local_path') or ''):
                d = http(f'https://raw.githubusercontent.com/{key}/HEAD/README.md')
                if d['status'] == 200:
                    text_refs(out, cid, 'repo', 'github-README', d['text'], relation='README')
            extra['disk_text_files'] = disk(out, cid, r.get('local_path'))
        except Exception as e:  # noqa: BLE001
            extra['error'] = repr(e)[:200]
            log('ERR', cid, e)
        side.write(json.dumps(extra) + '\n')
        if i % 20 == 0:
            log('repo', i, cid, 'refs', out.n, STATS['requests'])
    out.close()
    side.close()
    os.system(f"cp {WORK}/r1_side.jsonl {P}/r1_side.jsonl")


# ---------------------------------------------------------------- route 2
def epmc_search(q, n=100):
    url = ('https://www.ebi.ac.uk/europepmc/webservices/rest/search?format=json&resultType=core&pageSize=' + str(n) +
           '&query=' + urllib.parse.quote(f'({q}) AND OPEN_ACCESS:y'))
    st, js, _ = jget(url)
    return (js or {}).get('resultList', {}).get('result', []) if st == 200 else None, (js or {}).get('hitCount')


def epmc_rec(x):
    return {'pmid': x.get('pmid'), 'pmcid': x.get('pmcid'), 'doi': (x.get('doi') or '').lower(), 'title': x.get('title'),
            'year': x.get('pubYear'), 'journal': (x.get('journalInfo') or {}).get('journal', {}).get('title') or x.get('journalTitle'),
            'authors': [a.get('fullName') or '' for a in ((x.get('authorList') or {}).get('author') or [])][:40],
            'pubtype': ((x.get('pubTypeList') or {}).get('pubType') or [])[:4], 'source': x.get('source')}


def reverse_strings(r, side):
    cid = r['cid']
    ss = set(side.get('dataset_dois') or [])
    if side.get('zenodo_conceptdoi'):
        ss.add(side['zenodo_conceptdoi'].lower())
    rep, key = cid.split(':', 1) if not cid.startswith(':') else cid[1:].split(':', 1)
    if rep == 'zenodo':
        ss |= {f'zenodo.org/record/{key}', f'zenodo.org/records/{key}'}
    elif rep == 'osf':
        ss.add(f'osf.io/{key}')
    elif rep in ('figshare', 'figshare_collection'):
        ss.add(f'figshare.{key}' if rep == 'figshare' else f'figshare.c.{key}')
    elif rep == 'mendeley':
        ss.add(f'data.mendeley.com/datasets/{key}')
    elif rep == 'openneuro':
        ss.add(key)
    elif rep == 'github':
        ss.add(f'github.com/{key}')
    elif rep == 'physionet':
        ss.add(f'physionet.org/content/{key}')
    elif rep == 'dandi':
        ss.add(f'dandiarchive.org/dandiset/{key}')
    elif rep == 'nitrc':
        ss.add(f'nitrc.org/frs/?group_id={key}')
        ss.add(f'nitrc.org/projects/')  # too generic: dropped below
    elif rep == 'kaggle':
        ss.add(f'kaggle.com/datasets/{key}')
    elif rep == 'gin':
        ss.add(f'gin.g-node.org/{key}')
    elif rep == 'url':
        ss.add(key.rstrip('/'))
    ss = {s for s in ss if len(s) > 8 and not s.endswith('/projects/')}
    # drop doi versions that are just the record id duplicates
    return sorted(ss)


def cmd_reverse():
    rows = read_rows()
    sides = {x['cid']: x for x in jl(os.path.join(P, 'r1_side.jsonl'))}
    cand = candidates()
    out = Out('r2_reverse')
    for i, r in enumerate(rows):
        cid = r['cid']
        side = sides.get(cid) or {'dataset_dois': dataset_dois(r, cand.get(cid) or {})}
        if cid.startswith('zenodo:') and not side.get('zenodo_conceptdoi'):
            st, js, _ = jget('https://zenodo.org/api/records/' + cid.split(':', 1)[1])
            if st == 200 and js and js.get('conceptdoi'):
                side['zenodo_conceptdoi'] = js['conceptdoi']
        for s in reverse_strings(r, side):
            q = f'"{s}"'
            if re.fullmatch(r'ds\d{6}', s):
                q = f'"{s}" AND (openneuro)'
            res, hc = epmc_search(q)
            if res is None:
                out.add(cid=cid, route='reverse', kind='error', value=s, relation='epmc-error', source='europepmc', evidence=q)
                continue
            for x in res:
                rec = epmc_rec(x)
                out.add(cid=cid, route='reverse', kind='epmc', value=rec.get('doi') or rec.get('pmcid') or rec.get('pmid'),
                        relation='mentions dataset id in full text', source='europepmc-fulltext', query=s, hitcount=hc,
                        paper=rec, evidence=f'Europe PMC full-text search {q} (hitCount {hc})')
        for doi in side.get('dataset_dois') or []:
            st, js, _ = jget('https://api.crossref.org/works?rows=50&mailto=' + MAILTO + '&filter=relation.object:' + urllib.parse.quote(doi, safe=''))
            for it in ((js or {}).get('message') or {}).get('items') or []:
                rel = it.get('relation') or {}
                rtypes = [k for k, v in rel.items() if any(clean_doi(x.get('id')) == doi for x in v)]
                out.add(cid=cid, route='reverse', kind='doi', value=clean_doi(it.get('DOI')), relation='Crossref relation ' + ','.join(rtypes),
                        source='crossref-relation', evidence=f"Crossref work {it.get('DOI')} relation {rtypes} -> {doi}")
        if i % 20 == 0:
            log('reverse', i, cid, out.n, STATS['requests'])
    out.close()


# ---------------------------------------------------------------- route 3
def first_surnames(r, n=3):
    out = []
    for c in split_creators(r.get('creators')):
        s = surname_of(c)
        if s:
            out.append(s[0])
    return out[:n]


def cmd_title():
    rows = read_rows()
    sides = {x['cid']: x for x in jl(os.path.join(P, 'r1_side.jsonl'))}
    out = Out('r3_title')
    for i, r in enumerate(rows):
        cid = r['cid']
        title = r.get('dataset_title') if r.get('dataset_title') not in (None, '', 'unknown') else (sides.get(cid) or {}).get('datacite_title') or r.get('dataset')
        if not title or title == 'unknown':
            continue
        try:
            y = int(r.get('publication_year'))
        except (TypeError, ValueError):
            y = None
        sn = first_surnames(r)
        base = 'https://api.crossref.org/works?rows=8&mailto=' + MAILTO + '&select=DOI,title,author,issued,type,container-title,relation'
        qs = []
        tq = urllib.parse.quote(title[:300])
        flt = ''
        if y:
            flt = f'&filter=from-pub-date:{y - 3},until-pub-date:{y + 2}'
        if sn:
            qs.append(('crossref title+author+year', base + '&query.bibliographic=' + tq + '&query.author=' + urllib.parse.quote(' '.join(sn)) + flt))
        qs.append(('crossref title+year', base + '&query.bibliographic=' + tq + flt))
        for tag, u in qs:
            st, js, _ = jget(u)
            for it in ((js or {}).get('message') or {}).get('items') or []:
                if it.get('type') in ('dataset', 'component', 'peer-review', 'grant'):
                    continue
                paper = {'doi': clean_doi(it.get('DOI')), 'title': ' '.join(it.get('title') or []),
                         'year': ((it.get('issued') or {}).get('date-parts') or [[None]])[0][0],
                         'authors': [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in it.get('author') or []][:40],
                         'journal': ' '.join(it.get('container-title') or []), 'type': it.get('type')}
                out.add(cid=cid, route='title', kind='doi', value=paper['doi'], relation=tag, source='crossref',
                        query=title[:200], paper=paper, evidence=f'{tag}: "{title[:120]}" ~ "{paper["title"][:120]}"')
        # Europe PMC: title words + first author
        toks = [w for w in title_tokens(title) if len(w) > 3][:8]
        if toks:
            q = ' AND '.join(f'TITLE:"{w}"' for w in toks[:6])
            if sn:
                q += f' AND AUTH:"{sn[0]}"'
            res, hc = epmc_search(q, n=10)
            if not res and sn and len(toks) > 3:
                q = ' AND '.join(f'TITLE:"{w}"' for w in toks[:3]) + f' AND AUTH:"{sn[0]}"'
                res, hc = epmc_search(q, n=10)
            for x in res or []:
                rec = epmc_rec(x)
                out.add(cid=cid, route='title', kind='epmc', value=rec.get('doi') or rec.get('pmcid') or rec.get('pmid'),
                        relation='europepmc title words+author', source='europepmc', query=q, paper=rec,
                        evidence=f'Europe PMC {q} ~ "{(rec.get("title") or "")[:120]}"')
        if i % 20 == 0:
            log('title', i, cid, out.n, STATS['requests'])
    out.close()


if __name__ == '__main__':
    restore()
    t0 = time.time()
    stage = sys.argv[1]
    {'repo': cmd_repo, 'reverse': cmd_reverse, 'title': cmd_title}[stage]()
    save_cache()
    with open(os.path.join(P, f'{stage}.done'), 'w') as f:
        json.dump({**STATS, 'job': JOB, 'seconds': round(time.time() - t0), 'time': time.strftime('%FT%TZ', time.gmtime())}, f, indent=1)
    log('DONE', stage, STATS)
