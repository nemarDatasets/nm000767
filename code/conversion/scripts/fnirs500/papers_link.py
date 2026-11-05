"""fNIRS dataset -> paper linking: resolve, score, pick, fill from OA full text (Voyager Job; stdlib + common.http).

    python3 papers_link.py link     -> R5/papers/{papers.resolved.jsonl, links.scored.jsonl}
    python3 papers_link.py fill     -> R5/papers/{fulltext/<pmcid|key>.json, fill.jsonl}
    python3 papers_link.py write    -> R5/census/{paper_links.csv, fnirs_datasets_papers.csv, PAPERS.md} + gap counts

Inputs: R5/papers/r1_repo.jsonl, r2_reverse.jsonl, r3_title.jsonl, r4_exa.jsonl (optional), R5/literature/leads.tsv,
R5/extra/literature/leads.*.tsv (+papers.extra.jsonl), census paper_doi (gold / DataCite / text / title match),
R5/verify/candidates.jsonl 'papers' (PMC ids from the literature harvest).
Paper metadata: OpenAlex singleton GET /works/doi:<doi> (free; no search calls), fallback Crossref /works/<doi>,
Europe PMC for PMID/PMCID. Full text: Europe PMC fullTextXML (PMC OA subset), else the OpenAlex best OA location
(landing HTML or PDF through pypdf when available).
"""
import csv
import html
import json
import os
import re
import sys
import tarfile
import time
import urllib.parse
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, '/work/py')
sys.path.insert(0, os.path.join(os.environ.get('R5', '/voyager/ceph/groups/sdp190/bpinto/fnirs500-20261103'), 'papers', 'pylib'))  # vendored pypdf (pure python)
from common import CACHE, STATS, WORK, http, jget, log  # noqa: E402
from papers_lib import (CENSUS, P, R5, author_overlap, clean_doi, is_data_doi, is_preprint_doi, jl, read_rows,  # noqa: E402
                        reconstruct_abstract, split_creators, title_sim, write_csv, DATA_JOURNALS)
import papers_extract as PX  # noqa: E402

JOB = os.environ.get('JOB_NAME', 'local')
OUTC = os.environ.get('CENSUS_OUT', CENSUS)
os.makedirs(OUTC, exist_ok=True)
MAILTO = 'b.aristimunha@gmail.com'
FNIRS_RE = re.compile(r'fnirs|f-nirs|near[- ]infrared|\bnirs\b|optical topograph|diffuse optical|hemodynamic|haemodynamic|hyperscanning', re.I)

STRONG_REL = re.compile(r'issupplementto|isdescribedby|isreferencedby|iscitedby|is-supplement|issupplementedby|article_doi|osf preprint|'
                        r'resource_doi|mendeley articles|primary_article|dataverse publication|referencesandlinks|howtoacknowledge|'
                        r'relatedresource isdescribedby|ispublishedin|isdocumentedby|custom_citation', re.I)
DATASET_REL = re.compile(r'hasversion|isversionof|isidenticalto|haspart|ispartof|isnewversionof|ispreviousversionof|isvariantformof|'
                         r'isoriginalformof|isderivedfrom|issourceof|hasmetadata|ismetadatafor|isobsoletedby|obsoletes|requires|isrequiredby|'
                         r'compiles|iscompiledby|continues|iscontinuedby', re.I)


def restore():
    d = os.path.join(P, 'cache')
    if os.path.isdir(d):
        for fn in sorted(os.listdir(d)):
            if fn.endswith('.tar'):
                try:
                    with tarfile.open(os.path.join(d, fn)) as t:
                        t.extractall(CACHE)
                except Exception as e:  # noqa: BLE001
                    log('cache tar fail', fn, e)


def save_cache():
    d = os.path.join(P, 'cache')
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, f'{JOB}.tar')
    with tarfile.open(dst + '.part', 'w') as t:
        t.add(CACHE, arcname='.')
    os.replace(dst + '.part', dst)


# ---------------------------------------------------------------- gather evidence
def gather(rows):
    """ev[cid] = list of {key(kind:value), route, relation, source, evidence, paper(optional), section}"""
    ev = defaultdict(list)
    cids = {r['cid'] for r in rows}
    for fn, route in (('r1_repo.jsonl', None), ('r2_reverse.jsonl', None), ('r3_title.jsonl', None), ('r4_exa.jsonl', None)):
        for x in jl(os.path.join(P, fn)):
            if x.get('cid') not in cids or x.get('kind') in ('error', 'url', 'citation'):
                continue
            v = x.get('value') or ''
            p = x.get('paper') or {}
            if x['kind'] == 'title':
                key = 'title:' + v[:300]
            elif x['kind'] == 'epmc':
                key = ('doi:' + clean_doi(p['doi'])) if p.get('doi') else ('pmcid:' + p['pmcid'] if p.get('pmcid') else ('pmid:' + str(p.get('pmid')) if p.get('pmid') else None))
            elif x['kind'] == 'doi':
                key = 'doi:' + clean_doi(v)
            else:
                key = f"{x['kind']}:{v}"
            if not key or key == 'doi:':
                continue
            if key.startswith('doi:') and is_data_doi(key[4:]):
                continue
            if DATASET_REL.search(x.get('relation') or ''):
                continue
            ev[x['cid']].append({'key': key, 'route': x['route'], 'relation': x.get('relation'), 'source': x.get('source'),
                                 'evidence': x.get('evidence'), 'paper': p, 'query': x.get('query')})
    # literature lane: dataset id in paper full text (data-availability section or body)
    for fn in [os.path.join(R5, 'literature', 'leads.tsv')] + [os.path.join(R5, 'extra', 'literature', f'leads.{i}.tsv') for i in range(4)]:
        if not os.path.exists(fn):
            continue
        for l in csv.DictReader(open(fn), delimiter='\t'):
            if l.get('identity') not in cids:
                continue
            d = clean_doi(l.get('paper_doi'))
            pm = l.get('pmcid') or ''
            key = 'doi:' + d if d else ('pmcid:' + pm if pm.startswith('PMC') else None)
            if not key:
                continue
            ev[l['identity']].append({'key': key, 'route': 'reverse', 'relation': f"literature lane: dataset link in paper ({l.get('section')})",
                                      'source': 'literature-lane:' + os.path.basename(fn), 'section': l.get('section'),
                                      'evidence': f"paper {pm or d} links {l.get('url')} in section '{l.get('section')}'",
                                      'paper': {'pmcid': pm if pm.startswith('PMC') else None, 'doi': d, 'title': l.get('title'), 'year': l.get('year')}})
    cand = {x.get('cid'): x for x in jl(os.path.join(R5, 'verify', 'candidates.jsonl'))}
    for r in rows:
        cid = r['cid']
        pd = clean_doi(r.get('paper_doi')) if r.get('paper_doi') not in ('', 'unknown', None) else ''
        if pd and not is_data_doi(pd):   # census paper_doi can be a funder (10.13039) or repository DOI
            src = r.get('paper_doi_src') or ''
            route = 'title' if 'title match' in src else 'repo'
            rel = {'paper (gold)': 'gold list (curated; explicit)', 'DataCite relatedIdentifiers': 'DataCite relatedIdentifiers (census meta)'}.get(src, src)
            ev[cid].append({'key': 'doi:' + pd, 'route': route, 'relation': 'census: ' + rel, 'source': 'census fnirs_datasets.csv paper_doi_src=' + src,
                            'evidence': f'census paper_doi {pd} ({src})', 'paper': {}})
        try:
            pl = json.loads((cand.get(cid) or {}).get('papers', '[]').replace("'", '"')) if isinstance((cand.get(cid) or {}).get('papers'), str) else ((cand.get(cid) or {}).get('papers') or [])
        except Exception:  # noqa: BLE001
            pl = []
        for p in pl:
            if str(p).upper().startswith('PMC'):
                ev[cid].append({'key': 'pmcid:' + str(p).upper(), 'route': 'reverse', 'relation': 'literature harvest: candidate found in this paper',
                                'source': 'verify/candidates.jsonl papers', 'evidence': f'candidate harvested from {p}', 'paper': {}})
    return ev


# ---------------------------------------------------------------- resolve
OA_SELECT = 'id,doi,display_name,publication_year,type,authorships,primary_location,ids,abstract_inverted_index,best_oa_location,open_access,locations'


def oa_get(doi):
    st, js, d = jget(f'https://api.openalex.org/works/doi:{urllib.parse.quote(doi, safe="/")}?select={OA_SELECT}&mailto={MAILTO}', interval=0.15)
    return js if st == 200 and js and js.get('id') else None


def epmc_one(q):
    url = 'https://www.ebi.ac.uk/europepmc/webservices/rest/search?format=json&resultType=core&pageSize=3&query=' + urllib.parse.quote(q)
    st, js, _ = jget(url)
    res = ((js or {}).get('resultList') or {}).get('result') or []
    return res[0] if res else None


def crossref_get(doi):
    st, js, _ = jget(f'https://api.crossref.org/works/{urllib.parse.quote(doi, safe="/")}?mailto={MAILTO}')
    return (js or {}).get('message') if st == 200 else None


def resolve(key, hint):
    rec = {'key': key, 'doi': '', 'pmid': '', 'pmcid': '', 'openalex': '', 'title': '', 'journal': '', 'year': '', 'type': '',
           'authors': [], 'abstract': '', 'is_oa': '', 'oa_url': '', 'oa_pdf': '', 'source_type': '', 'resolved_by': []}
    kind, val = key.split(':', 1)
    if kind == 'doi':
        rec['doi'] = val
    elif kind == 'pmcid':
        rec['pmcid'] = val
    elif kind == 'pmid':
        rec['pmid'] = val
    if kind == 'title':
        st, js, _ = jget('https://api.crossref.org/works?rows=3&mailto=' + MAILTO + '&select=DOI,title&query.bibliographic=' + urllib.parse.quote(val))
        for it in ((js or {}).get('message') or {}).get('items') or []:
            if title_sim(val, ' '.join(it.get('title') or [])) >= 0.9:
                rec['doi'] = clean_doi(it.get('DOI'))
                rec['resolved_by'].append('crossref title lookup')
                break
        if not rec['doi']:
            return rec
    if not rec['doi']:
        x = epmc_one(f'PMCID:{val}' if kind == 'pmcid' else f'EXT_ID:{val} AND SRC:MED')
        if x:
            rec.update({'doi': (x.get('doi') or '').lower(), 'pmid': x.get('pmid') or rec['pmid'], 'pmcid': x.get('pmcid') or rec['pmcid'],
                        'title': x.get('title') or '', 'year': x.get('pubYear') or '', 'journal': ((x.get('journalInfo') or {}).get('journal') or {}).get('title') or '',
                        'authors': [a.get('fullName') or '' for a in ((x.get('authorList') or {}).get('author') or [])], 'abstract': x.get('abstractText') or ''})
            rec['resolved_by'].append('europepmc')
    if rec['doi']:
        w = oa_get(rec['doi'])
        if w:
            pl = w.get('primary_location') or {}
            src = pl.get('source') or {}
            bo = w.get('best_oa_location') or {}
            ids = w.get('ids') or {}
            rec.update({'openalex': (w.get('id') or '').rsplit('/', 1)[-1], 'title': w.get('display_name') or rec['title'],
                        'year': w.get('publication_year') or rec['year'], 'type': w.get('type') or '', 'journal': src.get('display_name') or rec['journal'],
                        'source_type': src.get('type') or '',
                        'authors': [a.get('raw_author_name') or (a.get('author') or {}).get('display_name') or '' for a in w.get('authorships') or []] or rec['authors'],
                        'abstract': reconstruct_abstract(w.get('abstract_inverted_index')) or rec['abstract'],
                        'is_oa': (w.get('open_access') or {}).get('is_oa'), 'oa_url': bo.get('landing_page_url') or '', 'oa_pdf': bo.get('pdf_url') or '',
                        'license': bo.get('license') or pl.get('license') or ''})
            if ids.get('pmid'):
                rec['pmid'] = rec['pmid'] or ids['pmid'].rsplit('/', 1)[-1]
            if ids.get('pmcid'):
                rec['pmcid'] = rec['pmcid'] or ids['pmcid'].rsplit('/', 1)[-1].upper()
                if not rec['pmcid'].startswith('PMC'):
                    rec['pmcid'] = 'PMC' + rec['pmcid']
            rec['other_versions'] = [((l.get('source') or {}).get('display_name') or '') + ' ' + (l.get('landing_page_url') or '') for l in (w.get('locations') or [])][:8]
            rec['resolved_by'].append('openalex')
        else:
            m = crossref_get(rec['doi'])
            if m:
                rec.update({'title': ' '.join(m.get('title') or []) or rec['title'], 'journal': ' '.join(m.get('container-title') or []) or rec['journal'],
                            'year': ((m.get('issued') or {}).get('date-parts') or [[None]])[0][0] or rec['year'], 'type': m.get('type') or '',
                            'authors': [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in m.get('author') or []] or rec['authors'],
                            'abstract': re.sub('<[^>]+>', ' ', m.get('abstract') or '') or rec['abstract']})
                rel = m.get('relation') or {}
                rec['crossref_relation'] = {k: [x.get('id') for x in v] for k, v in rel.items()}
                rec['resolved_by'].append('crossref')
            else:
                st, js, _ = jget('https://api.datacite.org/dois/' + urllib.parse.quote(rec['doi'], safe=''))
                if st == 200 and js:
                    a = js['data']['attributes']
                    rec.update({'title': ((a.get('titles') or [{}])[0]).get('title') or '', 'year': a.get('publicationYear') or '',
                                'type': ((a.get('types') or {}).get('resourceTypeGeneral') or '').lower(), 'journal': a.get('publisher') or '',
                                'authors': [c.get('name') or '' for c in a.get('creators') or []],
                                'abstract': ' '.join(d.get('description') or '' for d in a.get('descriptions') or [])[:4000]})
                    rec['resolved_by'].append('datacite')
        if not rec['pmcid'] and rec['doi'] and os.environ.get('RESOLVE_PMC', '0') == '1':
            x = epmc_one(f'DOI:"{rec["doi"]}"')
            if x and x.get('pmcid'):
                rec['pmcid'] = x['pmcid']
                rec['pmid'] = rec['pmid'] or x.get('pmid') or ''
    if not rec['title'] and hint:
        rec.update({k: hint.get(k) or rec.get(k) for k in ('title', 'year', 'journal', 'authors')})
    rec['title'] = html.unescape(re.sub('<[^>]+>', '', str(rec['title'] or '')))
    return rec


def version_of(rec):
    t = (rec.get('type') or '').lower()
    j = (rec.get('journal') or '').lower().strip()
    d = rec.get('doi') or ''
    if t in ('dataset', 'software', 'collection', 'component', 'other', 'peer-review', 'erratum', 'retraction', 'paratext', 'grant'):
        return 'not-a-paper' if t != 'other' else 'other'
    if t == 'preprint' or t == 'posted-content' or is_preprint_doi(d) or rec.get('source_type') == 'repository':
        return 'preprint'
    if j in DATA_JOURNALS or 's41597' in d or 'j.dib.' in d or 'gigascience' in d or 'giga' in j:
        return 'data paper'
    if 'proceedings' in t or 'proceedings-article' in t or 'conference' in j or 'proceedings' in j:
        return 'proceedings'
    if 'thesis' in t or 'dissertation' in t:
        return 'thesis'
    return 'published'


def n_in_text(n, text):
    if not n or not text:
        return False
    return bool(re.search(r'(?<![\d.])' + str(n) + r'\s+(?:\w+\s+){0,3}?(participants|subjects|volunteers|adults|children|infants|patients|individuals|dyads|pairs|students)', text, re.I))


TOOL_KEYS = set()


def score(r, items, rec):
    """Return dict(confidence, role, score, features...)."""
    creators = split_creators(r.get('creators'))
    title = r.get('dataset_title') if r.get('dataset_title') not in ('', 'unknown', None) else r.get('dataset')
    ts = title_sim(title, rec.get('title'))
    nov, who = author_overlap(creators, rec.get('authors') or [])
    try:
        dy = int(rec.get('year')) - int(r.get('publication_year'))
    except (TypeError, ValueError):
        dy = None
    hay = f"{rec.get('title', '')} {rec.get('abstract', '')}"
    fn = bool(FNIRS_RE.search(hay))
    nsub = r.get('subjects_measured') if str(r.get('subjects_measured')).isdigit() else (r.get('subjects_stated') if str(r.get('subjects_stated')).isdigit() else None)
    nmatch = n_in_text(nsub, rec.get('abstract')) if nsub else False
    rels = [i.get('relation') or '' for i in items]
    routes = sorted({i['route'] for i in items})
    explicit = any(STRONG_REL.search(x) for x in rels) or any('gold list' in x or 'DataCite relatedIdentifiers' in x for x in rels) \
        or any(x.startswith('Crossref relation') and re.search(r'supplement|has-data|is-documented', x, re.I) for x in rels)
    weak_repo = any(i['route'] == 'repo' for i in items) and not explicit
    cue = any((x or '').endswith('-cue') or 'HowToAcknowledge' in (x or '') for x in rels)
    cites = any(i['route'] == 'reverse' for i in items)
    das = any('(das)' in (i.get('relation') or '') or i.get('section') == 'das' for i in items)
    title_route = any(i['route'] in ('title', 'exa') for i in items)
    relevance = nov >= 1 or ts >= 0.35 or fn
    ver = version_of(rec)
    s = 0.0
    s += 3 if explicit else 0
    s += 1.5 if weak_repo else 0
    s += 0.7 if cue else 0
    s += 1.5 if cites else 0
    s += 0.5 if das else 0
    s += 2 * ts
    s += min(nov, 3) * 0.8
    s += 0.5 if fn else 0
    s += 0.6 if nmatch else 0
    s += 0.3 * (len(routes) - 1)
    if dy is not None and not (-3 <= dy <= 3):
        s -= 1
    if ver in ('not-a-paper',):
        s -= 10
    conf, role = None, 'describing'
    if ver == 'not-a-paper':
        conf, role = None, 'not-a-paper'
    elif explicit and relevance:
        conf = 'confirmed'
    elif cites and nov >= 1 and (das or ts >= 0.35 or fn):
        conf = 'confirmed'
    elif weak_repo and cue and nov >= 1:
        conf = 'confirmed'
    elif explicit:
        conf = 'probable'
    elif weak_repo and (nov >= 1 or ts >= 0.5):
        conf = 'probable'
    elif title_route and ts >= 0.75 and nov >= 1 and (dy is None or -3 <= dy <= 2):
        conf = 'probable'
    elif title_route and ts >= 0.9 and (fn or nov >= 1):
        conf = 'probable'
    elif cites and nov >= 1:
        conf = 'probable'
    elif title_route and ts >= 0.5 and nov >= 1 and fn and (dy is None or -3 <= dy <= 2):
        conf = 'possible'
    elif title_route and ts >= 0.6 and nov >= 1 and (dy is None or -3 <= dy <= 2):
        conf = 'possible'
    elif title_route and nov >= 2 and fn and nmatch and (dy is None or -3 <= dy <= 2):
        conf = 'possible'
    elif title_route and ts >= 0.7 and fn and not creators:
        conf = 'possible'
    elif weak_repo and fn:
        conf = 'possible'
    elif cites:
        conf, role = 'possible', 'reuse'
    elif weak_repo:
        conf = 'possible'
    if rec.get('key') in TOOL_KEYS and nov == 0 and not explicit:
        role = 'method/tool'
    if role == 'describing' and cites and not explicit and not weak_repo and nov == 0 and ts < 0.5:
        role = 'reuse'
    return {'confidence': conf, 'role': role, 'score': round(s, 2), 'title_sim': ts, 'author_overlap': nov, 'matched_authors': ';'.join(who),
            'year_diff': dy, 'fnirs_in_paper': fn, 'n_match_abstract': nmatch, 'routes': ';'.join(routes), 'version': ver,
            'explicit': explicit, 'cites_dataset': cites, 'das': das}


CONF_RANK = {'confirmed': 0, 'probable': 1, 'possible': 2, None: 9}
VER_RANK = {'data paper': 0, 'published': 0, 'proceedings': 1, 'thesis': 2, 'preprint': 2, 'other': 3}


def cmd_link():
    rows = read_rows()
    ev = gather(rows)
    byrow0 = {r['cid']: r for r in rows}
    keys = {}
    skipped = 0
    for cid, items in ev.items():
        r = byrow0[cid]
        title = r.get('dataset_title') if r.get('dataset_title') not in ('', 'unknown', None) else r.get('dataset')
        cr = split_creators(r.get('creators'))
        for i in items:
            h = i.get('paper') or {}
            if i['route'] in ('title', 'exa') and not i['key'].startswith('title:') and h.get('title'):
                ts = title_sim(title, h.get('title'))
                nov = author_overlap(cr, h.get('authors') or [])[0] if h.get('authors') else 0
                if not (ts >= 0.45 or (nov >= 1 and ts >= 0.3) or nov >= 2):
                    skipped += 1
                    continue
            i['_keep'] = True
            keys.setdefault(i['key'], h)
    for cid in ev:
        ev[cid] = [i for i in ev[cid] if i.get('_keep')]
    log('prefilter: title-route candidates dropped before resolution (title sim < 0.45 and < 2 shared authors)', skipped)
    log('evidence items', sum(len(v) for v in ev.values()), 'unique paper keys', len(keys), 'datasets with any', len(ev))
    cache_p = os.path.join(P, 'papers.resolved.jsonl')
    resolved = {x['key']: x for x in jl(cache_p)}
    todo = [k for k in keys if k not in resolved]
    f = open(cache_p, 'a')
    for n, k in enumerate(todo):
        try:
            rec = resolve(k, keys[k])
        except Exception as e:  # noqa: BLE001
            rec = {'key': k, 'error': repr(e)[:200]}
        resolved[k] = rec
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        if n % 50 == 0:
            f.flush()
            log('resolve', n, len(todo), k, STATS['requests'], STATS['by_status'])
    f.close()
    # alias: pmcid/pmid keys that resolved to a DOI collapse onto the DOI key
    canon = {}
    for k, rec in resolved.items():
        canon[k] = ('doi:' + rec['doi']) if rec.get('doi') else k
    # tool / method papers: the same paper in the repository text of >= 3 datasets
    per = defaultdict(set)
    for cid, items in ev.items():
        for i in items:
            if i['route'] == 'repo':
                per[canon.get(i['key'], i['key'])].add(cid)
    TOOL_KEYS.clear()
    TOOL_KEYS.update(k for k, v in per.items() if len(v) >= 3)
    for k in TOOL_KEYS:
        resolved.setdefault(k, {}).setdefault('key', k)
    log('tool/method papers (repo text of >= 3 datasets)', len(TOOL_KEYS), sorted(TOOL_KEYS)[:20])
    out = []
    byrow = {r['cid']: r for r in rows}
    for cid, items in ev.items():
        r = byrow[cid]
        grp = defaultdict(list)
        for i in items:
            grp[canon.get(i['key'], i['key'])].append(i)
        scored = []
        for k, its in grp.items():
            rec = resolved.get(k) or resolved.get(its[0]['key']) or {'key': k}
            if not rec.get('title') and not rec.get('doi'):
                continue
            sc = score(r, its, {**rec, 'key': k})
            if not sc['confidence']:
                continue
            scored.append({'cid': cid, 'key': k, **sc, 'paper': {kk: rec.get(kk) for kk in ('doi', 'pmid', 'pmcid', 'openalex', 'title', 'journal', 'year', 'type',
                                                                                             'is_oa', 'oa_url', 'oa_pdf', 'license', 'authors')},
                           'relations': sorted({i.get('relation') or '' for i in its}),
                           'evidence': [{'route': i['route'], 'relation': i.get('relation'), 'source': i.get('source'), 'evidence': (i.get('evidence') or '')[:300]} for i in its][:12]})
        # preprint <-> published pairing
        for a in scored:
            for b in scored:
                if a is b:
                    continue
                if a['version'] == 'preprint' and b['version'] != 'preprint' and title_sim(a['paper']['title'], b['paper']['title']) >= 0.8:
                    a['published_version'] = b['paper']['doi']
                    b['preprint_version'] = a['paper']['doi']
                    # evidence for one version supports the other
                    if CONF_RANK[a['confidence']] < CONF_RANK[b['confidence']]:
                        b['confidence'] = a['confidence']
                        b['evidence'].append({'route': 'version', 'relation': 'version of record of a linked preprint', 'source': a['paper']['doi'], 'evidence': ''})
        scored.sort(key=lambda x: (x['role'] != 'describing', CONF_RANK[x['confidence']], -x['score']))
        if scored and scored[0]['version'] == 'preprint' and scored[0].get('published_version'):
            pv = next((x for x in scored if x['paper']['doi'] == scored[0]['published_version'] and x['role'] == 'describing'), None)
            if pv and CONF_RANK[pv['confidence']] <= CONF_RANK[scored[0]['confidence']]:
                scored.remove(pv)
                scored.insert(0, pv)
        for rank, s in enumerate(scored):
            s['rank'] = rank
            s['top'] = rank == 0 and s['role'] == 'describing'
            out.append(s)
    with open(os.path.join(P, 'links.scored.jsonl.part'), 'w') as f:
        for s in out:
            f.write(json.dumps(s, ensure_ascii=False) + '\n')
    os.replace(os.path.join(P, 'links.scored.jsonl.part'), os.path.join(P, 'links.scored.jsonl'))
    c = Counter(s['confidence'] for s in out if s['top'])
    log('top links by confidence', dict(c), 'datasets', len({s['cid'] for s in out if s['top']}))


# ---------------------------------------------------------------- fill
def get_fulltext(paper):
    """(doc, provenance) from Europe PMC JATS or an OpenAlex OA location; None if no OA full text."""
    if not paper.get('pmcid') and paper.get('doi'):
        x = epmc_one(f'DOI:"{paper["doi"]}"')
        if x and x.get('pmcid'):
            paper['pmcid'] = x['pmcid']
            paper['pmid'] = paper.get('pmid') or x.get('pmid') or ''
    if paper.get('pmcid'):
        d = http(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{paper['pmcid']}/fullTextXML", max_bytes=20_000_000, retries=2, timeout=60)
        if d['status'] == 200 and '<article' in d['text'][:5000]:
            try:
                return PX.parse_jats(d['text']), f"Europe PMC fullTextXML {paper['pmcid']}"
            except Exception as e:  # noqa: BLE001
                log('jats parse fail', paper['pmcid'], e)
    for u, kind in ((paper.get('oa_pdf'), 'pdf'), (paper.get('oa_url'), 'html')):
        if not u:
            continue
        if kind == 'pdf' or u.lower().endswith('.pdf'):
            try:
                import io
                import urllib.request
                import pypdf  # noqa: F401
                import hashlib
                pc = os.path.join(P, 'fulltext', hashlib.sha1(u.encode()).hexdigest() + '.pdf')
                if os.path.exists(pc):
                    data = open(pc, 'rb').read()
                else:
                    req = urllib.request.Request(u, headers={'User-Agent': 'eegdash-fnirs500/0.1 (mailto:%s)' % MAILTO})
                    time.sleep(1.0)
                    data = urllib.request.urlopen(req, timeout=40).read(40_000_000)
                    if data[:4] == b'%PDF':
                        os.makedirs(os.path.dirname(pc), exist_ok=True)
                        open(pc, 'wb').write(data)
                if data[:4] != b'%PDF':
                    continue
                rd = pypdf.PdfReader(io.BytesIO(data))
                pages = [(p.extract_text() or '') for p in rd.pages[:40]]
                if sum(len(p) for p in pages) > 3000:
                    return PX.text_doc(pages, 'pdf'), f'OpenAlex OA PDF {u}'
            except Exception as e:  # noqa: BLE001
                log('pdf fail', u[:100], repr(e)[:100])
        else:
            d = http(u, max_bytes=8_000_000, interval=1.0, retries=1, timeout=30, max_wait=20)
            if d['status'] == 200 and len(d['text']) > 5000:
                t = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', d['text'], flags=re.S | re.I)
                t = html.unescape(re.sub(r'<[^>]+>', ' ', t))
                t = re.sub(r'\s+', ' ', t)
                if len(t) > 8000 and FNIRS_RE.search(t):
                    return PX.text_doc([t[:400000]], 'OA landing HTML'), f'OpenAlex OA landing page {u}'
    return None, None


def cmd_fill():
    links = jl(os.path.join(P, 'links.scored.jsonl'))
    want = []
    for s in links:
        if s['top'] or (s['role'] == 'describing' and s['confidence'] in ('confirmed', 'probable') and s['rank'] <= 2):
            want.append(s)
    done = {}
    for x in jl(os.path.join(P, 'fill.jsonl')):   # last record per key wins; REFILL_NONE=1 retries keys without full text
        if os.environ.get('REFILL_ALL') == '1' and x.get('provenance'):
            done.pop(x['key'], None)
            continue
        if x.get('provenance') or os.environ.get('REFILL_NONE') != '1':
            done[x['key']] = x
        else:
            done.pop(x['key'], None)
    f = open(os.path.join(P, 'fill.jsonl'), 'a')
    n = 0
    for s in want:
        k = s['key']
        if k in done:
            continue
        doc, prov = get_fulltext(s['paper'])
        rec = {'key': k, 'provenance': prov, 'fields': PX.extract(doc, s['paper'].get('title') or '') if doc else {}}
        if doc:
            # where does the dataset id appear (data availability vs body)?
            rec['n_sections'] = len(doc['sections'])
        done[k] = rec
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        n += 1
        if n % 20 == 0:
            f.flush()
            log('fill', n, len(want), k, prov)
    f.close()


# ---------------------------------------------------------------- write
FILL_COLS = ['participants_paper', 'age_mean_paper', 'age_range_paper', 'sex_split_paper', 'clinical_condition_paper', 'tasks_paper',
             'device_paper', 'wavelengths_paper', 'fs_paper', 'channels_paper', 'sources_detectors_paper', 'short_channels_paper',
             'coord_method_paper', 'positions_reported_paper', 'licence_paper', 'data_licence_paper']


def _num(x):
    try:
        return float(str(x).split()[0])
    except (ValueError, IndexError):
        return None


def conflicts(r, vals):
    out = []
    ms = _num(r.get('subjects_measured'))
    pp = vals.get('participants_paper')
    if ms and pp and 'dyad' not in str(pp) and 'pair' not in str(pp):
        pv = _num(pp)
        if pv and pv != ms:
            out.append(f"participants: files {int(ms)} vs paper {int(pv)}" + (' (paper < files: exclusions?)' if pv < ms else ' (paper > files: partial release?)'))
    if r.get('fs') not in ('', 'unknown', None) and vals.get('fs_paper'):
        a, b = _num(r['fs']), _num(vals['fs_paper'])
        if a and b and abs(a - b) / max(a, b) > 0.1:
            out.append(f"fs: measured {r['fs']} Hz vs paper {vals['fs_paper']} Hz")
    if r.get('wavelengths') not in ('', 'unknown', None) and vals.get('wavelengths_paper'):
        a = {int(float(x)) for x in re.findall(r'\d{3}(?:\.\d+)?', r['wavelengths'])}
        b = {int(x) for x in re.findall(r'\d{3}', vals['wavelengths_paper'])}
        if a and b and not (a & b):
            out.append(f"wavelengths: measured {r['wavelengths']} vs paper {vals['wavelengths_paper']}")
    if r.get('channels_median') not in ('', 'unknown', None) and vals.get('channels_paper'):
        a, b = _num(r['channels_median']), _num(vals['channels_paper'])
        if a and b and (a / b < 0.85 or a / b > 4.5):   # files list HbO/HbR (x2-3) and short channels; only clear mismatches
            out.append(f"channels: measured {r['channels_median']} vs paper {vals['channels_paper']}")
    if r.get('device') not in ('', 'unknown', None) and vals.get('device_paper'):
        dv = r['device'].lower().split()[0]
        if dv not in vals['device_paper'].lower() and not (dv in ('nirx',) and 'nirs' in vals['device_paper'].lower()):
            out.append(f"device: measured {r['device']} vs paper {vals['device_paper']}")
    if r.get('short_channels') in ('yes', 'no') and vals.get('short_channels_paper'):
        if not vals['short_channels_paper'].startswith(r['short_channels']):
            out.append(f"short channels: files {r['short_channels']} vs paper {vals['short_channels_paper']}")
    return out


GAP_MAP = {  # census gap token -> paper column that can close it
    'paper': 'paper_link_doi', 'age': ('age_mean_paper', 'age_range_paper'), 'sex': 'sex_split_paper', 'subjects': 'participants_paper',
    'wavelengths': 'wavelengths_paper', 'fs': 'fs_paper', 'short': 'short_channels_paper', 'tasks': 'tasks_paper', 'licence': 'data_licence_paper',
}


def gap_tokens(r):
    toks = set()
    for g in (r.get('curation_gaps') or '').split(';'):
        g = g.strip()
        if g:
            toks.add(g.split(':')[0])
    return toks


def cmd_write():
    rows = read_rows()
    links = jl(os.path.join(P, 'links.scored.jsonl'))
    fill = {}
    for x in jl(os.path.join(P, 'fill.jsonl')):
        if x['key'] not in fill or x.get('provenance') or not fill[x['key']].get('provenance'):
            fill[x['key']] = x
    by = defaultdict(list)
    for s in links:
        by[s['cid']].append(s)
    lrows = []
    for cid, ss in by.items():
        for s in ss:
            p = s['paper']
            lrows.append({'cid': cid, 'link_rank': s['rank'], 'top': 'yes' if s['top'] else 'no', 'role': s['role'], 'confidence': s['confidence'],
                          'paper_doi': p.get('doi') or '', 'pmid': p.get('pmid') or '', 'pmcid': p.get('pmcid') or '', 'openalex_id': p.get('openalex') or '',
                          'title': p.get('title') or '', 'journal': p.get('journal') or '', 'year': p.get('year') or '', 'version': s['version'],
                          'published_version': s.get('published_version', ''), 'preprint_version': s.get('preprint_version', ''),
                          'route': s['routes'], 'relations': ' | '.join(s['relations'])[:500],
                          'evidence': ' || '.join(f"[{e['route']}] {e['evidence']}" for e in s['evidence'])[:1500],
                          'score': s['score'], 'title_sim': s['title_sim'], 'author_overlap': s['author_overlap'], 'matched_authors': s['matched_authors'],
                          'year_diff': s['year_diff'], 'fnirs_in_paper': s['fnirs_in_paper'], 'n_match_abstract': s['n_match_abstract'],
                          'is_oa': p.get('is_oa'), 'oa_url': p.get('oa_url') or '', 'fulltext': (fill.get(s['key']) or {}).get('provenance') or ''})
    lcols = list(lrows[0].keys()) if lrows else ['cid']
    write_csv(os.path.join(OUTC, 'paper_links.csv'), lrows, lcols)
    # joined table
    base_cols = list(rows[0].keys())
    new_cols = ['paper_link_confidence', 'paper_link_doi', 'paper_link_pmid', 'paper_link_pmcid', 'paper_link_openalex', 'paper_link_title',
                'paper_link_journal', 'paper_link_year', 'paper_link_version', 'paper_link_route', 'paper_link_evidence', 'paper_link_n_alternates',
                'paper_link_alternates', 'paper_fulltext']
    for c in FILL_COLS:
        new_cols += [c, c + '_src']
    new_cols += ['paper_conflicts', 'paper_gaps_closed']
    out = []
    before = Counter()
    after = Counter()
    closed = Counter()
    conf_before = Counter()
    all_conf = []
    for r in rows:
        o = dict(r)
        ss = by.get(r['cid']) or []
        top = next((s for s in ss if s['top']), None)
        alts = [s for s in ss if not s['top']]
        vals = {}
        if top:
            p = top['paper']
            o.update({'paper_link_confidence': top['confidence'], 'paper_link_doi': p.get('doi') or '', 'paper_link_pmid': p.get('pmid') or '',
                      'paper_link_pmcid': p.get('pmcid') or '', 'paper_link_openalex': p.get('openalex') or '', 'paper_link_title': p.get('title') or '',
                      'paper_link_journal': p.get('journal') or '', 'paper_link_year': p.get('year') or '', 'paper_link_version': top['version'],
                      'paper_link_route': top['routes'], 'paper_link_evidence': ' || '.join(f"[{e['route']}] {e['evidence']}" for e in top['evidence'][:4])[:800]})
            fl = fill.get(top['key']) or {}
            src_key = top['key']
            if not fl.get('fields'):   # fall back to the preprint / other version with OA text
                for s in alts:
                    if s['role'] == 'describing' and fill.get(s['key'], {}).get('fields') and (s['paper'].get('doi') in (top.get('preprint_version'), top.get('published_version')) or title_sim(s['paper'].get('title'), p.get('title')) >= 0.8):
                        fl, src_key = fill[s['key']], s['key']
                        break
            o['paper_fulltext'] = (fl.get('provenance') or '') + ('' if src_key == top['key'] else f' (other version {src_key})')
            for c in FILL_COLS:
                v = (fl.get('fields') or {}).get(c)
                if v:
                    vals[c] = str(v['value'])
                    o[c] = vals[c]
                    o[c + '_src'] = f"{v['src']} | {fl.get('provenance')}" + (f" | \"{v['quote'][:160]}\"" if v.get('quote') else '')
        else:
            o['paper_link_confidence'] = 'unlinked'
        o['paper_link_n_alternates'] = len(alts)
        o['paper_link_alternates'] = ' | '.join(f"{s['paper'].get('doi') or s['key']} ({s['confidence']}, {s['role']}, {s['version']})" for s in alts[:6])
        cf = conflicts(r, vals)
        o['paper_conflicts'] = ' ; '.join(cf)
        all_conf += [(r['cid'], c) for c in cf]
        gt = gap_tokens(r)
        cl = []
        for g, col in GAP_MAP.items():
            if g in gt:
                before[g] += 1
                cols = col if isinstance(col, tuple) else (col,)
                ok = any(o.get(c) for c in cols)
                if g == 'paper':
                    ok = top is not None and top['confidence'] in ('confirmed', 'probable')
                if ok:
                    closed[g] += 1
                    cl.append(g)
                else:
                    after[g] += 1
        o['paper_gaps_closed'] = '; '.join(cl)
        conf_before[('has census paper_doi' if r.get('paper_doi') not in ('', 'unknown') else 'none')] += 1
        out.append(o)
    write_csv(os.path.join(OUTC, 'fnirs_datasets_papers.csv'), out, base_cols + new_cols)
    summary = {'rows': len(rows), 'before_paper_doi': sum(1 for r in rows if r.get('paper_doi') not in ('', 'unknown')),
               'before_paper_title': sum(1 for r in rows if r.get('paper_title') not in ('', 'unknown')),
               'top_by_conf': dict(Counter(o['paper_link_confidence'] for o in out)),
               'top_by_version': dict(Counter(o.get('paper_link_version') for o in out if o.get('paper_link_version'))),
               'gaps_before': dict(before), 'gaps_closed': dict(closed), 'gaps_after': dict(after),
               'filled': {c: sum(1 for o in out if o.get(c)) for c in FILL_COLS},
               'fulltext': sum(1 for o in out if o.get('paper_fulltext')), 'conflicts': len(all_conf), 'n_links': len(lrows),
               'conflicts_by_field': dict(Counter(c.split(':')[0] for _, c in all_conf))}
    json.dump(summary, open(os.path.join(P, 'summary.json'), 'w'), indent=1)
    json.dump(summary, open(os.path.join(OUTC, 'papers_summary.json'), 'w'), indent=1)
    json.dump(all_conf, open(os.path.join(P, 'conflicts.json'), 'w'), indent=1)
    log('summary', json.dumps(summary))
    ev = gather(rows)
    write_gaps(rows, out)
    write_md(rows, out, lrows, summary, all_conf, ev, by)


def write_gaps(rows, out):
    cg = os.path.join(OUTC, 'curation_gaps.csv')
    bak = os.path.join(CENSUS, 'curation_gaps.pre-papers.csv')
    if not os.path.exists(bak) and OUTC == CENSUS:
        os.system(f'cp {cg} {bak}')
    g = list(csv.DictReader(open(bak if os.path.exists(bak) else os.path.join(CENSUS, 'curation_gaps.csv'))))
    oc = {o['cid']: o for o in out}
    for r in g:
        o = oc.get(r['cid']) or {}
        closed = set((o.get('paper_gaps_closed') or '').split('; ')) - {''}
        left = [x for x in (r.get('curation_gaps') or '').split('; ') if x and x != 'none' and x.split(':')[0] not in closed]
        r['paper_link_confidence'] = o.get('paper_link_confidence', 'unlinked')
        r['paper_gaps_closed'] = '; '.join(sorted(closed))
        r['curation_gaps_after_papers'] = '; '.join(left) or 'none'
    write_csv(cg, g, list(g[0].keys()))
    # CURATION.md: append / replace the paper section
    md = os.path.join(OUTC, 'CURATION.md')
    t = open(md if os.path.exists(md) else os.path.join(CENSUS, 'CURATION.md')).read()
    t = t.split('\n## After paper linking')[0].rstrip() + '\n'
    before = Counter()
    after = Counter()
    for r in g:
        for x in (r.get('curation_gaps') or '').split('; '):
            if x and x != 'none':
                before[x.split(':')[0]] += 1
        for x in (r.get('curation_gaps_after_papers') or '').split('; '):
            if x and x != 'none':
                after[x.split(':')[0]] += 1
    lines = ['', '## After paper linking (papers_link.py, ' + time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime()) + ')', '',
             'A gap counts as closed when the best paper link (confirmed or probable for `paper`; any confidence for the others) gives a value',
             'in the matching *_paper column of fnirs_datasets_papers.csv. Measured values were not changed. See PAPERS.md.', '',
             '| gap | rows before | rows after | closed by papers |', '|---|---|---|---|']
    for k, n in before.most_common():
        lines.append(f'| {k} | {n} | {after.get(k, 0)} | {n - after.get(k, 0)} |')
    open(md, 'w').write(t + '\n'.join(lines) + '\n')


def unlinked_reason(r, ev, ss):
    items = ev.get(r['cid']) or []
    routes = Counter(i['route'] for i in items)
    why = []
    rep = r['cid'].split(':')[0] if not r['cid'].startswith(':') else r['cid'][1:].split(':')[0]
    if ss:
        best = ss[0]
        why.append(f"only {best['confidence']} candidates (best: {best['paper'].get('doi') or best['key']}, title sim {best['title_sim']}, author overlap {best['author_overlap']})")
    if not routes.get('repo'):
        why.append('no paper in repository metadata or files')
    if not routes.get('reverse'):
        why.append('no open-access paper cites the dataset id')
    if r.get('creators') in ('', 'unknown'):
        why.append('creators unknown (author matching impossible)')
    if rep in ('github', 'kaggle', 'url', 'nitrc', 'gin', 'physionet'):
        why.append(f'{rep}: no DOI for reverse citation')
    t = (r.get('dataset_title') or '')
    if len(t) < 25 or re.search(r'^(data|dataset|fnirs|raw data|nirs)\b', t, re.I):
        why.append('generic dataset title')
    try:
        if int(r.get('publication_year') or 0) >= 2026:
            why.append('deposited 2026 (paper may be unpublished)')
    except ValueError:
        pass
    return '; '.join(why) or 'no candidate'


def write_md(rows, out, lrows, S, conf, ev, by):
    L = []
    a = L.append
    bc = S['top_by_conf']
    a('# fNIRS census: dataset -> paper links')
    a('')
    a(f"Built {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} by scripts/fnirs500/papers_link.py (branch fnirs-papers). Rows: {S['rows']}.")
    a('Files: `paper_links.csv` (every scored link: top + alternates, route, evidence, confidence, version), '
      '`fnirs_datasets_papers.csv` (census table + best link + *_paper values with provenance + conflicts), `papers_summary.json`.')
    a('')
    a('## Method')
    a('')
    a('Four routes, merged per (dataset, paper); every link keeps the route and the evidence line that produced it.')
    a('')
    a('1. **Repository metadata** (`papers_collect.py repo`): DataCite relatedIdentifiers (all relation types) and descriptions for every dataset DOI '
      '(record, concept and version DOIs); Zenodo related_identifiers / references / description / notes; OSF node or registration '
      '`article_doi`, linked preprints (and their `article_doi`), wiki pages, custom citation and parent projects; figshare references / '
      'resource_doi / description; Dataverse `publication` fields; Mendeley Data `articles` / `related_links`; Dryad relatedWorks; '
      'OpenNeuro ReferencesAndLinks / HowToAcknowledge / README (GraphQL); DANDI relatedResource; landing pages of GitHub/NITRC/GIN/PhysioNet/URL '
      'rows; README / CITATION / dataset_description.json files in our downloads. DOIs/PMIDs/PMCIDs/arXiv ids are pulled from all text; a '
      'citation cue ("please cite", "described in", ...) before the id is recorded.')
    a('2. **Reverse citation** (`papers_collect.py reverse` + literature lane): Europe PMC full-text search (open-access subset) for each dataset DOI, '
      'concept DOI and repository URL/accession (osf.io/<id>, zenodo.org/records/<id>, figshare.<id>, data.mendeley.com/datasets/<id>, '
      'dsNNNNNN + openneuro, github.com/<repo>, ...); Crossref `relation.object` filter on each dataset DOI; DataCite/Event Data citations; '
      'the literature lane leads (dataset link in a paper\'s data-availability section or body) and the harvest\'s PMC ids.')
    a('3. **Title / author / year** (`papers_collect.py title`): Crossref bibliographic search on the dataset title with the first three creator '
      'surnames and a publication window of dataset year -3..+2, Crossref without authors, and Europe PMC title words + first author.')
    a('4. **Exa** (`papers_exa.py`, gateway CLI, budget <= 300 calls): one semantic query per dataset still without a confirmed/probable link '
      '(dataset title + "fNIRS" + first paradigm); result URLs reduced to DOI/PMCID/PMID, other results resolved by exact-title Crossref lookup.')
    a('')
    a('Every candidate paper is resolved with free OpenAlex singleton GETs (DOI -> type, authors, abstract, OA location, PMID/PMCID; no OpenAlex search: '
      'the key is invalid and the shared no-key budget is $0.10/day), with Crossref, DataCite and Europe PMC as fallbacks. Scoring per (dataset, paper): '
      'title similarity (token Dice / sequence ratio on normalised titles), creator-author surname overlap (common surnames need the same initial), '
      'year difference, fNIRS wording in title/abstract, participant count of the files stated in the abstract, and the routes that found it.')
    a('')
    a('- **confirmed**: explicit repository relation (IsSupplementTo / IsDescribedBy / IsReferencedBy / IsCitedBy, OSF article/preprint link, '
      'figshare resource DOI, Dataverse publication, Mendeley article, Dryad primary article, BIDS ReferencesAndLinks/HowToAcknowledge, census gold list) '
      'with a relevance check (author overlap, title similarity >= 0.35 or fNIRS wording); or the paper cites the dataset id in its full text with '
      'author overlap (data-availability section, title similarity or fNIRS wording); or a DOI after a citation cue in the README/description with author overlap.')
    a('- **probable**: explicit relation without the relevance check; a DOI in repository text with author overlap or title similarity >= 0.5; title '
      'similarity >= 0.75 with author overlap inside the year window; near-identical title (>= 0.9) with fNIRS wording; a citing paper with author overlap.')
    a('- **possible**: title similarity >= 0.5-0.6 with author overlap (and fNIRS wording or year window); several shared authors plus the participant count; '
      'citing papers without author overlap are kept as `reuse` alternates, not as describing papers.')
    a('')
    a('Versions: OpenAlex type `preprint` or preprint-server DOI prefixes (bioRxiv, PsyArXiv, OSF Preprints, arXiv, Research Square, Preprints.org, SSRN, '
      'TechRxiv, Authorea) = preprint; Scientific Data / Data in Brief / GigaScience / Data = data paper. A preprint and a published paper with title '
      'similarity >= 0.8 are paired (both kept, `published_version` / `preprint_version`); the version of record is preferred as the best link and '
      'inherits the preprint\'s evidence.')
    a('')
    a('Fill: open-access full text only: Europe PMC fullTextXML (JATS; section titles recorded) or the OpenAlex best OA location (PDF pages via pypdf, '
      'or landing HTML). Conservative regex rules per field (papers_extract.py) on methods-like sections; each value keeps section, source and the quoted '
      'sentence in `<col>_src`. Measured values are never overwritten.')
    a('')
    a('## Coverage')
    a('')
    a('| | rows | share |')
    a('|---|---|---|')
    a(f"| before: census paper DOI | {S['before_paper_doi']} | {100 * S['before_paper_doi'] / S['rows']:.0f}% |")
    a(f"| before: census paper title/journal | {S['before_paper_title']} | {100 * S['before_paper_title'] / S['rows']:.0f}% |")
    for k in ('confirmed', 'probable', 'possible', 'unlinked'):
        a(f"| after: best link {k} | {bc.get(k, 0)} | {100 * bc.get(k, 0) / S['rows']:.0f}% |")
    cp = bc.get('confirmed', 0) + bc.get('probable', 0)
    a(f"| after: confirmed + probable | {cp} | {100 * cp / S['rows']:.0f}% |")
    a('')
    a(f"Links scored: {S['n_links']} (best + alternates). Best-link paper type: " + ', '.join(f'{k} {v}' for k, v in sorted(S['top_by_version'].items(), key=lambda x: -x[1])) + '.')
    rc = Counter(o.get('paper_link_route') for o in out if o.get('paper_link_route'))
    a('Routes behind the best link: ' + ', '.join(f'{k} {v}' for k, v in rc.most_common()) + '.')
    rep = defaultdict(Counter)
    for o in out:
        rep[o['repository']][o['paper_link_confidence']] += 1
    a('')
    a('| repository | rows | confirmed | probable | possible | unlinked |')
    a('|---|---|---|---|---|---|')
    for k, c in sorted(rep.items(), key=lambda x: -sum(x[1].values())):
        a(f"| {k} | {sum(c.values())} | {c.get('confirmed', 0)} | {c.get('probable', 0)} | {c.get('possible', 0)} | {c.get('unlinked', 0)} |")
    a('')
    a('## Curation gaps closed from papers')
    a('')
    a('| gap | rows with gap | closed | still open |')
    a('|---|---|---|---|')
    for g, n in sorted(S['gaps_before'].items(), key=lambda x: -x[1]):
        a(f"| {g} | {n} | {S['gaps_closed'].get(g, 0)} | {S['gaps_after'].get(g, 0)} |")
    a('')
    a(f"Full texts read: {S['fulltext']} best links. Values found (rows): " + ', '.join(f'{k} {v}' for k, v in S['filled'].items()) + '.')
    a('')
    a('## Conflicts (files vs paper)')
    a('')
    a(f"{S['conflicts']} conflicts; by field: " + ', '.join(f'{k} {v}' for k, v in S['conflicts_by_field'].items()) + '.')
    a('')
    oc = {o['cid']: o for o in out}
    for cid, c in conf[:60]:
        o = oc[cid]
        a(f"- `{cid}` ({o.get('paper_link_doi')}, {o.get('paper_link_confidence')}): {c}")
    a('')
    a('## Unresolved (no confirmed/probable link)')
    a('')
    a('| cid | hours | best | reason |')
    a('|---|---|---|---|')
    ur = [o for o in out if o['paper_link_confidence'] in ('unlinked', 'possible')]
    ur.sort(key=lambda o: -(_num(o.get('hours')) or 0))
    for o in ur:
        ss = by.get(o['cid']) or []
        a(f"| `{o['cid']}` | {o.get('hours')} | {o['paper_link_confidence']} | {unlinked_reason(o, ev, ss).replace('|', '/')} |")
    open(os.path.join(OUTC, 'PAPERS.md'), 'w').write('\n'.join(L) + '\n')


if __name__ == '__main__':
    restore()
    stage = sys.argv[1]
    if stage in ('link', 'all'):
        cmd_link()
    if stage in ('fill', 'all'):
        cmd_fill()
    if stage in ('write', 'all'):
        cmd_write()
    save_cache()
    log('DONE', stage, STATS)
