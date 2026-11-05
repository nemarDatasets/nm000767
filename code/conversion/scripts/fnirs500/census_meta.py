"""Second metadata pass for the fNIRS census: creators, affiliations, countries, year, version, licence URL, publisher,
dataset description, paper title / journal / year. Network only (no downloads of data files); one JSON line per cid.

    python3 census.py meta2 TARGETS.jsonl CANDIDATES.jsonl META.jsonl OUT.jsonl [--sleep S] [--redo]

Sources, in order: DataCite (dataset DOI, or a DOI derived from the cid: Zenodo / OSF / Figshare / Mendeley), native APIs
when DataCite has nothing (OSF node + contributors + licence, GitHub repo), OpenAlex for the dataset DOI (authorships with
institutions and countries) and for the paper (DOI from the gold list / meta pass / repository text, or PMC id from the
candidate's 'papers'). Every value keeps the source that produced it ('src' fields).
"""
import json
import os
import re
import time
import urllib.parse
import urllib.request

UA = {'User-Agent': 'fnirs-census/1.0 (mailto:bruno.aristimunha@gmail.com)'}


def http_json(url, timeout=30, headers=None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def derived_dois(cid):
    """Plausible DataCite DOIs for a cid without a stated DOI."""
    c = cid.lstrip(':')
    src, _, ident = c.partition(':')
    if src == 'zenodo' and ident.isdigit():
        return ['10.5281/zenodo.' + ident]
    if src == 'osf':
        return ['10.17605/osf.io/' + ident.lower()]
    if src in ('figshare', 'figshare_collection') and ident.isdigit():
        return ['10.6084/m9.figshare.' + ident, '10.6084/m9.figshare.c.' + ident]
    if src == 'mendeley':
        return [f'10.17632/{ident}.{v}' for v in (1, 2, 3)]
    if src in ('dryad', 'dataverse', 'doi'):
        return [ident]
    return []


def datacite_fields(att):
    """Flatten the DataCite attributes the census uses."""
    creators = []
    for c in att.get('creators') or []:
        creators.append({'name': c.get('name') or ' '.join(x for x in (c.get('givenName'), c.get('familyName')) if x),
                         'affiliation': [a.get('name') if isinstance(a, dict) else str(a) for a in c.get('affiliation') or []]})
    rights = [{'rights': r.get('rights'), 'uri': r.get('rightsUri'), 'id': r.get('rightsIdentifier')} for r in att.get('rightsList') or []]
    desc = ' '.join((d.get('description') or '') for d in att.get('descriptions') or [] if d.get('descriptionType') in (None, 'Abstract', 'Other', 'TechnicalInfo'))
    rel = [(r.get('relationType'), (r.get('relatedIdentifier') or '').lower(), r.get('relatedIdentifierType')) for r in att.get('relatedIdentifiers') or []]
    return {'creators': creators, 'year': att.get('publicationYear'), 'version': att.get('version'), 'rights': rights,
            'publisher': att.get('publisher') if isinstance(att.get('publisher'), str) else (att.get('publisher') or {}).get('name'),
            'title': ((att.get('titles') or [{}])[0] or {}).get('title'), 'description': desc[:6000], 'related': rel,
            'subjects': [s.get('subject') for s in att.get('subjects') or []][:20], 'doi': att.get('doi'),
            'sizes': att.get('sizes'), 'formats': att.get('formats')}


def openalex_fields(w):
    inst, countries, authors = [], [], []
    for a in w.get('authorships') or []:
        authors.append((a.get('author') or {}).get('display_name'))
        for i in a.get('institutions') or []:
            if i.get('display_name') and i['display_name'] not in inst:
                inst.append(i['display_name'])
            if i.get('country_code') and i['country_code'] not in countries:
                countries.append(i['country_code'])
        for cc in a.get('countries') or []:
            if cc not in countries:
                countries.append(cc)
    loc = w.get('primary_location') or {}
    src = loc.get('source') or {}
    inv = w.get('abstract_inverted_index') or {}
    pos = sorted((p, word) for word, ps in inv.items() for p in ps)
    return {'doi': (w.get('doi') or '').replace('https://doi.org/', '').lower(), 'title': w.get('title'), 'year': w.get('publication_year'),
            'journal': src.get('display_name'), 'type': w.get('type'), 'authors': [a for a in authors if a][:40],
            'institutions': inst[:20], 'countries': countries[:10], 'abstract': ' '.join(x for _, x in pos)[:5000]}


def osf_fields(node_id, sleep):
    n = http_json(f'https://api.osf.io/v2/nodes/{node_id}/?embed=license')
    a = n['data']['attributes']
    lic = (((n['data'].get('embeds') or {}).get('license') or {}).get('data') or {}).get('attributes') or {}
    time.sleep(sleep)
    names = []
    try:
        c = http_json(f'https://api.osf.io/v2/nodes/{node_id}/contributors/?embed=users&page[size]=50')
        for x in c.get('data') or []:
            u = (((x.get('embeds') or {}).get('users') or {}).get('data') or {}).get('attributes') or {}
            if u.get('full_name'):
                names.append({'name': u['full_name'], 'affiliation': [j.get('institution') for j in (u.get('employment') or []) if j.get('institution')][:2]})
    except Exception:  # noqa: BLE001
        pass
    return {'creators': names, 'year': (a.get('date_created') or '')[:4], 'title': a.get('title'), 'description': (a.get('description') or '')[:6000],
            'rights': [{'rights': lic.get('name'), 'uri': lic.get('url'), 'id': None}] if lic.get('name') else [], 'publisher': 'OSF',
            'version': None, 'modified': (a.get('date_modified') or '')[:10]}


def github_fields(repo):
    r = http_json('https://api.github.com/repos/' + repo, headers={'Accept': 'application/vnd.github+json'})
    lic = r.get('license') or {}
    return {'creators': [{'name': (r.get('owner') or {}).get('login'), 'affiliation': []}], 'year': (r.get('created_at') or '')[:4],
            'title': r.get('full_name'), 'description': r.get('description') or '', 'publisher': 'GitHub', 'version': (r.get('pushed_at') or '')[:10],
            'rights': [{'rights': lic.get('name'), 'uri': None, 'id': lic.get('spdx_id')}] if lic.get('spdx_id') and lic.get('spdx_id') != 'NOASSERTION' else []}


def cmd_meta2(argv):
    targets, cands_p, meta_p, out = argv[:4]
    sleep = float(argv[argv.index('--sleep') + 1]) if '--sleep' in argv else 0.3
    redo = '--redo' in argv
    rows = [json.loads(ln) for ln in open(targets)]
    ids = {r['cid'] for r in rows}
    cands = {}
    for ln in open(cands_p):
        if '"cid"' not in ln:
            continue
        try:
            d = json.loads(ln)
        except Exception:  # noqa: BLE001
            continue
        if d.get('cid') in ids:
            cands[d['cid']] = d
    meta = {}
    if os.path.exists(meta_p):
        for ln in open(meta_p):
            try:
                d = json.loads(ln)
                meta[d['cid']] = d
            except Exception:  # noqa: BLE001
                pass
    done = {}
    if os.path.exists(out) and not redo:
        for ln in open(out):
            try:
                d = json.loads(ln)
                done[d['cid']] = d
            except Exception:  # noqa: BLE001
                pass
    gold_papers = {}
    if '--gold' in argv and '--gold-map' in argv:
        import census_build as B
        gold = B.load_gold(argv[argv.index('--gold') + 1])
        gmap = B.load_gold_map(argv[argv.index('--gold-map') + 1])
        for r in rows:
            g = B.gold_names_of(r, gold, gmap)
            if g and gold[g[0]].get('paper'):
                gold_papers[r['cid']] = re.sub(r'^https?://(dx\.)?doi\.org/', '', gold[g[0]]['paper']).lower()
    with open(out, 'a') as f:
        for r in rows:
            cid = r['cid']
            if cid in done:
                continue
            m = {'cid': cid, 'errors': []}
            dois = [r['doi'].lower()] if r.get('doi') else []
            dois += [d for d in derived_dois(cid) if d not in dois]
            for d in dois:
                try:
                    j = http_json('https://api.datacite.org/dois/' + urllib.parse.quote(d, safe='/'))
                    m['datacite'] = datacite_fields(j['data']['attributes'])
                    m['datacite_doi'] = d
                    break
                except Exception as ex:  # noqa: BLE001
                    m['errors'].append(f'datacite {d}: {ex!r}'[:120])
                finally:
                    time.sleep(sleep)
            src, _, ident = cid.lstrip(':').partition(':')
            if 'datacite' not in m or not m['datacite'].get('creators'):
                try:
                    if src == 'osf':
                        m['native'] = osf_fields(ident, sleep)
                        m['native_src'] = 'OSF API'
                    elif src == 'github':
                        m['native'] = github_fields(ident)
                        m['native_src'] = 'GitHub API'
                except Exception as ex:  # noqa: BLE001
                    m['errors'].append(f'native: {ex!r}'[:120])
                time.sleep(sleep)
            ddoi = m.get('datacite_doi') or (dois[0] if dois else '')
            if ddoi:
                try:
                    m['openalex_dataset'] = openalex_fields(http_json('https://api.openalex.org/works/doi:' + ddoi))
                except Exception as ex:  # noqa: BLE001
                    m['errors'].append(f'openalex dataset: {ex!r}'[:120])
                time.sleep(sleep)
            # paper: gold DOI > meta pass > PMC id from candidates
            pdoi = gold_papers.get(cid) or (meta.get(cid) or {}).get('paper_doi') or ''
            pmc = []
            try:
                pmc = [p for p in json.loads((cands.get(cid) or {}).get('papers', '[]').replace("'", '"')) if str(p).upper().startswith('PMC')]
            except Exception:  # noqa: BLE001
                pass
            w = None
            if pdoi:
                try:
                    w = http_json('https://api.openalex.org/works/doi:' + pdoi)
                    m['paper_src'] = 'paper DOI (gold / DataCite / text)'
                except Exception as ex:  # noqa: BLE001
                    m['errors'].append(f'openalex paper {pdoi}: {ex!r}'[:120])
                time.sleep(sleep)
            if w is None and pmc:
                try:
                    w = http_json('https://api.openalex.org/works/pmcid:' + pmc[0])
                    m['paper_src'] = f'PMC id {pmc[0]} (literature harvest)'
                except Exception as ex:  # noqa: BLE001
                    m['errors'].append(f'openalex pmc {pmc[0]}: {ex!r}'[:120])
                time.sleep(sleep)
            if w is not None:
                m['paper'] = openalex_fields(w)
            f.write(json.dumps(m) + '\n')
            f.flush()
    print('meta2', out)
