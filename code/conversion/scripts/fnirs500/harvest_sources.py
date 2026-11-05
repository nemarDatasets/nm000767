"""Part B: harvest beyond Zenodo, one source per Job (anonymous, public endpoints only).

    python3 harvest_sources.py SOURCE OUT_DIR

SOURCE in openneuro, figshare, osf, dryad, mendeley, dataverse, sciencedb, dandi, physionet, hf, kaggle, github,
datacite. Writes OUT_DIR/<source>.records.jsonl (one row per identity: source, id, title, description, doi, license,
url, files when the search returns them, queries that hit it, fnirs_ok) and OUT_DIR/<source>.queries.jsonl.
"""
import json
import os
import re
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(__file__))
from common import http, jget, log, Publisher, fnirs_match, strip_html, STATS, WORK  # noqa: E402

SRC, OUT = sys.argv[1], sys.argv[2]
LOCAL = os.path.join(WORK, 'out')
pub = Publisher(LOCAL, OUT, every=240)
recs, qrows = {}, []

TERMS = ['fNIRS', 'NIRS', 'functional near-infrared spectroscopy', 'near-infrared spectroscopy',
         'near infrared spectroscopy', 'diffuse optical tomography', 'HD-DOT', 'optical topography', 'hyperscanning',
         'snirf', 'NIRx', 'NIRSport', 'NIRScout', 'Artinis', 'OxyMon', 'Brite', 'OctaMon', 'NIRSIT', 'ETG-4000',
         'LABNIRS', 'Kernel Flow', 'oxyhemoglobin', 'EEG-fNIRS', 'fNIRS-EEG',
         'cerebral oxygenation', 'prefrontal oxygenation', 'Homer2', 'Homer3', 'MNE-NIRS', 'oxy4', 'oxy3']
SPECIFIC = ['fNIRS', 'functional near-infrared spectroscopy', 'snirf', 'NIRx', 'NIRSport', 'hyperscanning',
            'diffuse optical tomography', 'EEG-fNIRS', 'optical topography', 'oxy4', 'oxy3', 'Artinis', 'NIRS']


def add(rid, q, **kw):
    r = recs.get(rid)
    if r is None:
        r = recs[rid] = {'source': SRC, 'id': rid, 'queries': [], **kw}
    else:
        for k, v in kw.items():
            if v and not r.get(k):
                r[k] = v
    if q not in r['queries']:
        r['queries'].append(q)
    return r


def qlog(q, status, total, n, **kw):
    row = {'query': q, 'status': status, 'total': total, 'read': n, **kw}
    qrows.append(row)
    log('Q', SRC, q, status, total, n)


def save(final=False):
    if final:
        for r in recs.values():
            ok, fam, reason = fnirs_match(r.get('title', ''), r.get('description', ''), ' '.join(r.get('keywords') or []))
            r['fnirs_ok'], r['fnirs_families'], r['fnirs_reason'] = ok, fam, reason
    with open(os.path.join(LOCAL, f'{SRC}.records.jsonl'), 'w') as f:
        for r in recs.values():
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    with open(os.path.join(LOCAL, f'{SRC}.queries.jsonl'), 'w') as f:
        for r in qrows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    pub.maybe(force=final)


# ---------------------------------------------------------------- OpenNeuro: every dataset's snapshot modalities
def openneuro():
    gql = 'https://openneuro.org/crn/graphql'
    q = ('query($after:String){datasets(first:100, after:$after){edges{node{id created latestSnapshot{tag '
         'summary{modalities secondaryModalities subjects totalFiles size} description{Name License Authors DatasetDOI}}}}'
         ' pageInfo{hasNextPage endCursor}}}')
    after, n, pages = None, 0, 0
    while pages < 100:
        pages += 1
        st, j, d = jget(gql, method='POST', body={'query': q, 'variables': {'after': after}}, interval=1.0, cache=False)
        if st != 200 or not isinstance(j, dict) or not j.get('data'):
            qlog('graphql_all', st, None, n, error=(d['text'] or '')[:300])
            break
        ds = j['data']['datasets']
        for e in ds['edges'] or []:
            if not e or not e.get('node'):
                continue
            nd = e['node']
            s = nd.get('latestSnapshot') or {}
            summ = s.get('summary') or {}
            mods = [m.lower() for m in (summ.get('modalities') or []) + (summ.get('secondaryModalities') or [])]
            desc = s.get('description') or {}
            n += 1
            name = desc.get('Name') or ''
            if any('nirs' in m for m in mods) or re.search(r'nirs|near.?infrared|optical|\bDOT\b|hyperscan', name, re.I):
                add('openneuro:' + nd['id'], 'graphql_all', title=name, modalities=mods, tag=s.get('tag'),
                    license=desc.get('License'), n_subjects=len(summ.get('subjects') or []), n_files=summ.get('totalFiles'),
                    size=summ.get('size'), doi=desc.get('DatasetDOI'), url='https://openneuro.org/datasets/' + nd['id'],
                    description=' '.join(mods))
        if not ds['pageInfo']['hasNextPage']:
            break
        after = ds['pageInfo']['endCursor']
        save()
    qlog('graphql_all', 200, n, len(recs))


# ---------------------------------------------------------------- figshare: POST search (articles + collections)
def figshare():
    for coll in (False, True):
        url = 'https://api.figshare.com/v2/' + ('collections' if coll else 'articles') + '/search'
        for t in TERMS + [':keyword: fNIRS', ':keyword: NIRS', ':keyword: "near-infrared spectroscopy"', ':tag: fNIRS',
                          ':title: fNIRS', ':description: fNIRS', ':description: snirf', ':description: NIRx']:
            for itype in ((3, None) if not coll else (None,)):
                if itype is None and not coll and t not in SPECIFIC and not t.startswith(':'):
                    continue
                n, page = 0, 1
                while page <= 50:
                    body = {'search_for': t if t.startswith(':') else f'"{t}"', 'page': page, 'page_size': 100}
                    if itype:
                        body['item_type'] = itype
                    st, j, d = jget(url, method='POST', body=body, interval=2.0)
                    if st != 200 or not isinstance(j, list):
                        if st != 200:
                            qlog(f'{"coll" if coll else "art"}:{t}:{itype}', st, None, n, error=(d['text'] or '')[:200])
                        break
                    for a in j:
                        rid = ('figshare_collection:' if coll else 'figshare:') + str(a.get('id'))
                        add(rid, f'{t}|{itype}', title=a.get('title'), doi=a.get('doi'), url=a.get('url_public_html'),
                            published=a.get('published_date'), defined_type=a.get('defined_type_name'))
                        n += 1
                    if len(j) < 100:
                        break
                    page += 1
                qlog(f'{"coll" if coll else "art"}:{t}:{itype}', 200, None, n)
                save()
    # detail call (description, licence, files) for every article/collection hit whose title is not clearly off-topic
    n = 0
    for rid, r in list(recs.items()):
        coll = rid.startswith('figshare_collection:')
        aid = rid.split(':', 1)[1]
        st, j, d = jget(f'https://api.figshare.com/v2/{"collections" if coll else "articles"}/{aid}', interval=1.5)
        n += 1
        if st == 200 and isinstance(j, dict):
            r['description'] = strip_html(j.get('description'))[:6000]
            r['keywords'] = j.get('tags') or []
            r['license'] = (j.get('license') or {}).get('name')
            r['files'] = [{'name': f.get('name'), 'size': f.get('size'), 'md5': f.get('computed_md5') or f.get('supplied_md5'),
                           'url': f.get('download_url')} for f in (j.get('files') or [])]
            r['is_embargoed'] = j.get('is_embargoed')
            r['group_id'] = j.get('group_id')
            if coll:
                st2, j2, _ = jget(f'https://api.figshare.com/v2/collections/{aid}/articles?page_size=1000', interval=1.5)
                r['articles'] = [a.get('id') for a in (j2 or [])] if st2 == 200 and isinstance(j2, list) else None
        else:
            r['detail_status'] = st
        if n % 50 == 0:
            save()
            log('figshare details', n, len(recs))


# ---------------------------------------------------------------- OSF: SHARE/trove index-card search + DataCite cos.osf
def osf():
    for t in TERMS:
        n, url = 0, 'https://share.osf.io/trove/index-card-search?' + urllib.parse.urlencode(
            {'cardSearchText': t, 'page[size]': 100, 'acceptMediatype': 'application/vnd.api+json'})
        pages = 0
        while url and pages < 20:
            pages += 1
            st, j, d = jget(url, interval=1.5, accept='application/vnd.api+json')
            if st != 200 or not isinstance(j, dict):
                qlog('trove:' + t, st, None, n, error=(d['text'] or '')[:200])
                break
            inc = {x.get('id'): x for x in j.get('included') or []}
            for x in j.get('included') or []:
                if x.get('type') != 'index-card':
                    continue
                md = (x.get('attributes') or {}).get('resourceMetadata') or {}
                iri = md.get('@id') or ''
                m = re.search(r'osf\.io/([a-z0-9]{5})', iri)
                if not m:
                    continue
                title = ' '.join(v.get('@value', '') for v in md.get('title') or [] if isinstance(v, dict))
                desc = ' '.join(v.get('@value', '') for v in md.get('description') or [] if isinstance(v, dict))
                kw = [v.get('@value', '') for v in md.get('keyword') or [] if isinstance(v, dict)]
                rtype = ' '.join(str(v.get('@id', '')) for v in md.get('resourceType') or [] if isinstance(v, dict))
                add('osf:' + m.group(1), 'trove:' + t, title=title, description=desc[:6000], keywords=kw, rtype=rtype,
                    url=iri)
                n += 1
            nxt = ((j.get('data') or {}).get('relationships') or {}).get('searchResultPage', {}).get('links', {}).get('next')
            url = (nxt.get('href') if isinstance(nxt, dict) else nxt) or (j.get('links') or {}).get('next')
            if isinstance(url, dict):
                url = url.get('href')
        qlog('trove:' + t, 200, None, n)
        save()
    datacite(client='cos.osf', prefix='osf')


# ---------------------------------------------------------------- DataCite (all types) incl. client-scoped passes
def datacite(client=None, prefix='datacite'):
    terms = TERMS + ['subjects.subject:fNIRS', 'subjects.subject:NIRS', 'formats:*snirf*', 'formats:*nirs*',
                     'titles.title:*fNIRS*', 'descriptions.description:snirf']
    for t in terms:
        p = {'query': t if ':' in t else (f'"{t}"' if ' ' in t else t), 'page[size]': 1000, 'page[cursor]': 1,
             'disable-facets': 'true', 'affiliation': 'false'}
        if client:
            p['client-id'] = client
        url, n, pages, tot = 'https://api.datacite.org/dois?' + urllib.parse.urlencode(p), 0, 0, None
        while url and pages < 20:
            pages += 1
            st, j, d = jget(url, interval=0.5)
            if st != 200 or not isinstance(j, dict):
                qlog(f'{prefix}:{t}', st, None, n, error=(d['text'] or '')[:200])
                break
            for x in j.get('data') or []:
                a = x.get('attributes') or {}
                doi = (a.get('doi') or x.get('id') or '').lower()
                title = ' '.join(tt.get('title', '') for tt in a.get('titles') or [])
                desc = ' '.join(dd.get('description', '') or '' for dd in a.get('descriptions') or [])
                kw = [s.get('subject', '') for s in a.get('subjects') or []]
                rid = ('osf:' + doi.split('osf.io/')[-1].split('/')[0]) if (client == 'cos.osf' and 'osf.io/' in doi) else 'doi:' + doi
                add(rid, f'{prefix}:{t}', title=title, description=strip_html(desc)[:6000], keywords=kw, doi=doi,
                    url=a.get('url'), license=' '.join(r_.get('rightsIdentifier') or r_.get('rights', '') for r_ in a.get('rightsList') or []),
                    rtype=(a.get('types') or {}).get('resourceTypeGeneral'), publisher=a.get('publisher'),
                    client=((x.get('relationships') or {}).get('client') or {}).get('data', {}).get('id'),
                    year=a.get('publicationYear'), formats=a.get('formats'), sizes=a.get('sizes'))
                n += 1
            url = (j.get('links') or {}).get('next')
            tot = (j.get('meta') or {}).get('total')
        qlog(f'{prefix}:{t}', 200, tot, n)
        save()


# ---------------------------------------------------------------- Dryad
def dryad():
    for t in TERMS:
        page, n = 1, 0
        while page <= 30:
            st, j, d = jget('https://datadryad.org/api/v2/search?' + urllib.parse.urlencode({'q': t, 'per_page': 100, 'page': page}), interval=2.0)
            if st != 200 or not isinstance(j, dict):
                qlog('dryad:' + t, st, None, n, error=(d['text'] or '')[:200])
                break
            items = ((j.get('_embedded') or {}).get('stash:datasets')) or []
            for x in items:
                doi = (x.get('identifier') or '').replace('doi:', '').lower()
                add('dryad:' + doi, t, title=x.get('title'), description=strip_html(x.get('abstract'))[:6000],
                    keywords=x.get('keywords') or [], doi=doi, license=x.get('license'), size=x.get('storageSize'),
                    published=x.get('publicationDate'), url='https://datadryad.org/stash/dataset/doi:' + doi)
                n += 1
            if len(items) < 100:
                break
            page += 1
        qlog('dryad:' + t, 200, j.get('total') if isinstance(j, dict) else None, n)
        save()


# ---------------------------------------------------------------- Mendeley Data public API
def mendeley():
    for t in TERMS:
        n = 0
        for page in range(0, 10):
            st, j, d = jget('https://data.mendeley.com/public-api/datasets?' + urllib.parse.urlencode({'search': t, 'limit': 100, 'page': page}), interval=2.0)
            items = j if isinstance(j, list) else ((j or {}).get('results') or (j or {}).get('items') or []) if isinstance(j, dict) else []
            if st != 200:
                qlog('mendeley:' + t, st, None, n, error=(d['text'] or '')[:200])
                break
            for x in items:
                rid = 'mendeley:' + str(x.get('id'))
                add(rid, t, title=x.get('name'), description=strip_html(x.get('description'))[:6000],
                    doi=(x.get('doi') or {}).get('id') if isinstance(x.get('doi'), dict) else x.get('doi'),
                    version=x.get('version'), license=(x.get('data_licence') or {}).get('short_name'))
                n += 1
            if len(items) < 100:
                break
        qlog('mendeley:' + t, st, None, n)
        save()


# ---------------------------------------------------------------- Dataverse installations (search API)
DV = ['https://dataverse.harvard.edu', 'https://dataverse.nl', 'https://borealisdata.ca', 'https://dataverse.no',
      'https://researchdata.ntu.edu.sg', 'https://darus.uni-stuttgart.de', 'https://edmond.mpg.de',
      'https://entrepot.recherche.data.gouv.fr', 'https://rdr.kuleuven.be', 'https://data.inrae.fr',
      'https://dataverse.unc.edu', 'https://heidata.uni-heidelberg.de', 'https://dataverse.tdl.org',
      'https://data.cimmyt.org', 'https://dataverse.ird.fr', 'https://datos.uchile.cl', 'https://repod.icm.edu.pl',
      'https://dorel.univ-lorraine.fr', 'https://dataverse.csuc.cat', 'https://data.goettingen-research-online.de',
      'https://dataverse.asu.edu', 'https://dataverse.lib.virginia.edu', 'https://archive.data.jhu.edu',
      'https://dataverse.uclouvain.be', 'https://opendata.pku.edu.cn', 'https://dataverse.rhi.hi.is']


def dataverse():
    for base in DV:
        host = urllib.parse.urlparse(base).netloc
        for t in TERMS:
            start, n = 0, 0
            while start < 1000:
                st, j, d = jget(f'{base}/api/search?' + urllib.parse.urlencode({'q': f'"{t}"' if ' ' in t else t, 'type': 'dataset',
                                                                                  'per_page': 100, 'start': start}), interval=1.0, timeout=60, retries=2)
                if st != 200 or not isinstance(j, dict) or j.get('status') != 'OK':
                    qlog(f'{host}:{t}', st, None, n, error=(d['text'] or '')[:150])
                    break
                items = (j.get('data') or {}).get('items') or []
                for x in items:
                    pid = (x.get('global_id') or '').replace('doi:', '').lower()
                    add('dataverse:' + pid, f'{host}:{t}', title=x.get('name'), description=strip_html(x.get('description'))[:6000],
                        keywords=x.get('keywords') or x.get('subjects') or [], doi=pid, url=x.get('url'), host=host,
                        published=x.get('published_at'), n_files=x.get('fileCount'))
                    n += 1
                if len(items) < 100:
                    break
                start += 100
            qlog(f'{host}:{t}', 200, (j or {}).get('data', {}).get('total_count') if isinstance(j, dict) else None, n)
            if t == TERMS[0] and n == 0 and st != 200:
                break   # installation unreachable: skip its other terms
        save()


# ---------------------------------------------------------------- ScienceDB
def sciencedb():
    for t in TERMS:
        n = 0
        for page in range(1, 21):
            body = {'fileType': ['001'], 'dataSetStatus': ['PUBLIC'], 'copyrightCode': [], 'publishDate': [], 'ordernum': '6',
                    'rorId': [], 'ror': '', 'taxonomyEn': [], 'journalNameEn': [], 'page': page, 'size': 50}
            st, j, d = jget('https://www.scidb.cn/api/sdb-query-service/query?' + urllib.parse.urlencode({'queryCode': '', 'q': t}),
                            method='POST', body=body, interval=1.5)
            if st != 200 or not isinstance(j, dict) or j.get('code') != 20000:
                qlog('scidb:' + t, st, None, n, error=(d['text'] or '')[:200])
                break
            items = j['data']['data'] or []
            for x in items:
                add('sciencedb:' + str(x.get('id')), t, title=x.get('titleEn') or x.get('titleZh'),
                    description=strip_html(x.get('introductionEn') or x.get('introductionZh'))[:6000],
                    keywords=(x.get('keywordEn') or []) + (x.get('keywordZh') or []), doi=x.get('doi'),
                    dataSetId=x.get('dataSetId'), license=(x.get('copyRight') or {}).get('code'), size=x.get('size'),
                    version=x.get('version'), url='https://www.scidb.cn/en/detail?dataSetId=' + str(x.get('dataSetId')))
                n += 1
            if len(items) < 50:
                break
        qlog('scidb:' + t, 200, None, n)
        save()


# ---------------------------------------------------------------- DANDI
def dandi():
    for t in TERMS:
        url, n = 'https://api.dandiarchive.org/api/dandisets/?' + urllib.parse.urlencode({'search': t, 'page_size': 100, 'draft': 'true', 'empty': 'false'}), 0
        while url:
            st, j, d = jget(url, interval=0.5)
            if st != 200 or not isinstance(j, dict):
                qlog('dandi:' + t, st, None, n)
                break
            for x in j.get('results') or []:
                v = x.get('most_recent_published_version') or x.get('draft_version') or {}
                add('dandi:' + str(x.get('identifier')), t, title=v.get('name'), version=v.get('version'), size=v.get('size'),
                    n_files=v.get('asset_count'), embargo=x.get('embargo_status'), url='https://dandiarchive.org/dandiset/' + str(x.get('identifier')))
                n += 1
            url = j.get('next')
        qlog('dandi:' + t, 200, None, n)
    for rid, r in recs.items():   # description from the version metadata
        did = rid.split(':')[1]
        st, j, d = jget(f'https://api.dandiarchive.org/api/dandisets/{did}/versions/{r.get("version") or "draft"}/', interval=0.5)
        if st == 200 and isinstance(j, dict):
            r['description'] = (j.get('description') or '')[:6000]
            r['keywords'] = j.get('keywords') or []
            r['license'] = ' '.join(j.get('license') or [])
            r['species'] = [s.get('name') for s in ((j.get('assetsSummary') or {}).get('species') or [])]
            r['approach'] = [s.get('name') for s in ((j.get('assetsSummary') or {}).get('approach') or [])]
            r['measurement'] = [s.get('name') for s in ((j.get('assetsSummary') or {}).get('measurementTechnique') or [])]
    save()


# ---------------------------------------------------------------- PhysioNet: all published projects, filter text
def physionet():
    st, j, d = jget('https://physionet.org/api/v1/project/published/', interval=1.0)
    items = j if isinstance(j, list) else []
    for x in items:
        txt = f"{x.get('title')} {x.get('abstract') or ''}"
        if re.search(r'nirs|near.?infrared|optical|hemodynamic|oxygenation|hyperscan', txt, re.I):
            add('physionet:' + str(x.get('slug')), 'published_all', title=x.get('title'),
                description=strip_html(x.get('abstract'))[:6000], version=x.get('version'), doi=x.get('doi'),
                license=(x.get('license') or {}).get('name') if isinstance(x.get('license'), dict) else x.get('license'),
                access=x.get('access_policy'), size=x.get('main_storage_size'),
                url=f"https://physionet.org/content/{x.get('slug')}/{x.get('version')}/")
    qlog('published_all', st, len(items), len(recs))
    save()


# ---------------------------------------------------------------- Hugging Face datasets
def hf():
    for t in ['fnirs', 'nirs', 'fNIRS', 'near-infrared', 'near_infrared', 'hyperscanning', 'snirf', 'hemodynamic', 'optical-brain',
              'eeg-fnirs', 'eeg_fnirs', 'brain-optical', 'nirx', 'hbo']:
        st, j, d = jget('https://huggingface.co/api/datasets?' + urllib.parse.urlencode({'search': t, 'limit': 1000, 'full': 'true'}), interval=1.0)
        n = 0
        for x in j or []:
            add('hf:' + x.get('id'), 'search:' + t, title=x.get('id'), description=strip_html((x.get('cardData') or {}).get('pretty_name') or x.get('description') or ''),
                keywords=x.get('tags') or [], gated=x.get('gated'), private=x.get('private'), url='https://huggingface.co/datasets/' + x.get('id'),
                n_files=len(x.get('siblings') or []), files=[{'name': s.get('rfilename')} for s in (x.get('siblings') or [])][:3000])
            n += 1
        qlog('search:' + t, st, None, n)
    for tag in ['fNIRS', 'fnirs', 'NIRS', 'EEG-fNIRS', 'modality:fnirs', 'neuroscience', 'brain-computer-interface']:
        st, j, d = jget('https://huggingface.co/api/datasets?' + urllib.parse.urlencode({'filter': tag, 'limit': 1000, 'full': 'true'}), interval=1.0)
        n = 0
        for x in j or []:
            txt = ' '.join([x.get('id', '')] + (x.get('tags') or []))
            if tag in ('neuroscience', 'brain-computer-interface') and not re.search(r'nirs|near.?infrared|hemodynamic', txt, re.I):
                continue
            add('hf:' + x.get('id'), 'tag:' + tag, title=x.get('id'), keywords=x.get('tags') or [], gated=x.get('gated'),
                url='https://huggingface.co/datasets/' + x.get('id'), n_files=len(x.get('siblings') or []),
                files=[{'name': s.get('rfilename')} for s in (x.get('siblings') or [])][:3000])
            n += 1
        qlog('tag:' + tag, st, None, n)
    for rid, r in recs.items():   # README text for the prefilter (first 6k chars)
        dd = http(f"https://huggingface.co/datasets/{rid[3:]}/raw/main/README.md", interval=1.0, max_bytes=60000)
        if dd['status'] == 200:
            r['description'] = (r.get('description') or '') + ' ' + dd['text'][:6000]
        r['readme_status'] = dd['status']
    save()


# ---------------------------------------------------------------- Kaggle public (anonymous) pages / API
def kaggle():
    for t in ['fnirs', 'nirs', 'near infrared spectroscopy brain', 'hyperscanning', 'eeg fnirs']:
        d = http('https://www.kaggle.com/api/v1/datasets/list?' + urllib.parse.urlencode({'search': t}), interval=3.0)
        n = 0
        try:
            j = json.loads(d['text'])
        except Exception:  # noqa: BLE001
            j = None
        for x in j or []:
            ref = x.get('ref')
            add('kaggle:' + ref, t, title=x.get('title'), description=x.get('subtitle'), size=x.get('totalBytes'),
                license=x.get('licenseName'), url='https://www.kaggle.com/datasets/' + ref)
            n += 1
        qlog('api_list:' + t, d['status'], None, n, error=None if d['status'] == 200 else (d['text'] or '')[:200])
    save()


# ---------------------------------------------------------------- GitHub: repository search (anonymous, 10/min)
def github():
    for t in ['fnirs dataset', 'fnirs data', 'snirf', 'nirs dataset', 'fNIRS EEG dataset', 'hyperscanning fnirs',
              'topic:fnirs', 'topic:nirs', 'topic:snirf', 'near-infrared spectroscopy dataset', 'hd-dot', 'fnirs bids']:
        n = 0
        for page in range(1, 6):
            st, j, d = jget('https://api.github.com/search/repositories?' + urllib.parse.urlencode({'q': t, 'per_page': 100, 'page': page}),
                            interval=7.0, headers={'Accept': 'application/vnd.github+json'})
            if st != 200 or not isinstance(j, dict):
                qlog('repo:' + t, st, None, n, error=(d['text'] or '')[:200])
                break
            for x in j.get('items') or []:
                add('github:' + x['full_name'].lower(), 'repo:' + t, title=x['full_name'], description=x.get('description') or '',
                    keywords=x.get('topics') or [], size_kb=x.get('size'), license=(x.get('license') or {}).get('spdx_id'),
                    url=x.get('html_url'), stars=x.get('stargazers_count'), pushed=x.get('pushed_at'))
                n += 1
            if len(j.get('items') or []) < 100:
                break
        qlog('repo:' + t, 200, j.get('total_count') if isinstance(j, dict) else None, n)
        save()


if __name__ == '__main__':
    t0 = time.time()
    {'openneuro': openneuro, 'figshare': figshare, 'osf': osf, 'dryad': dryad, 'mendeley': mendeley,
     'dataverse': dataverse, 'sciencedb': sciencedb, 'dandi': dandi, 'physionet': physionet, 'hf': hf,
     'kaggle': kaggle, 'github': github, 'datacite': datacite}[SRC]()
    save(final=True)
    log('DONE', SRC, len(recs), 'fnirs_ok', sum(1 for r in recs.values() if r.get('fnirs_ok')), STATS, round(time.time() - t0))
