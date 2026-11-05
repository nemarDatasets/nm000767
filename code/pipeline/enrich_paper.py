"""Open-access paper PDF for a dataset deposit (enrich lane, Bruno 5 Nov 2026 10:52 UTC).

For each dataset id: the top paper link of census/paper_links.csv with confidence confirmed or probable. Its OA locations
are read from Europe PMC (REST core: license, PMCID) and OpenAlex (oa_locations: license, version, pdf_url). A PDF is
downloaded only when the licence of THAT location is one of CC-BY, CC-BY-SA, CC0 (redistribution allowed) or CC-BY-NC /
CC-BY-NC-SA (recorded as non-commercial: allowed for this private, non-commercial copy). Anything else (ND, publisher
licence, unknown) -> no PDF, citation only. Writes <out>/<id>/decision.json and, when allowed, <doi-slug>.pdf + LICENSE.txt.

usage: python -m fnirs_bids.enrich_paper --out DIR --plan plan.tsv --links paper_links.csv id [id ...]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

UA = 'fnirs-enrich/1.0 (mailto:bruno.aristimunha@gmail.com)'
ALLOWED = {'cc-by': ('CC-BY', 'https://creativecommons.org/licenses/by/4.0/', 'redistribution allowed'),
           'cc-by-sa': ('CC-BY-SA', 'https://creativecommons.org/licenses/by-sa/4.0/', 'redistribution allowed'),
           'cc0': ('CC0', 'https://creativecommons.org/publicdomain/zero/1.0/', 'redistribution allowed'),
           'cc-by-nc': ('CC-BY-NC', 'https://creativecommons.org/licenses/by-nc/4.0/',
                        'non-commercial redistribution allowed (private non-commercial copy)'),
           'cc-by-nc-sa': ('CC-BY-NC-SA', 'https://creativecommons.org/licenses/by-nc-sa/4.0/',
                           'non-commercial redistribution allowed (private non-commercial copy)')}


def norm_licence(s):
    """'cc by', 'CC BY 4.0', 'cc-by', 'https://creativecommons.org/licenses/by/4.0/' -> 'cc-by' ; None when unknown."""
    if not s:
        return None
    t = str(s).strip().lower()
    m = re.search(r'creativecommons\.org/(licenses|publicdomain)/([a-z-]+)', t)
    if m:
        t = 'cc0' if m.group(2) in ('zero', 'mark') and m.group(1) == 'publicdomain' else 'cc-' + m.group(2)
    t = re.sub(r'[\s_]+', '-', t)
    t = re.sub(r'-\d+(\.\d+)?$', '', t)  # version suffix
    t = t.replace('cc-0', 'cc0').replace('public-domain', 'cc0' if 'cc0' in t else 'public-domain')
    t = {'ccby': 'cc-by', 'cc-by-4': 'cc-by', 'cc-zero': 'cc0'}.get(t, t)
    return t


def slug(doi):
    return re.sub(r'[^A-Za-z0-9._-]+', '_', doi.strip().lower()).strip('_')[:120]


def get(url, timeout=60, tries=3, binary=False):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': '*/*'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                return (data if binary else data.decode('utf-8', 'replace')), r.geturl(), r.headers.get('Content-Type', '')
        except Exception as ex:  # noqa: BLE001
            last = ex
            code = getattr(ex, 'code', None)
            if code in (403, 404, 410):
                break
            time.sleep(3 * (i + 1))
    raise RuntimeError(f'{type(last).__name__}: {str(last)[:160]}')


def europepmc(doi):
    q = urllib.parse.quote(f'DOI:"{doi}"')
    txt, _, _ = get(f'https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={q}&format=json&resultType=core&pageSize=3')
    res = (json.loads(txt).get('resultList') or {}).get('result') or []
    for r in res:
        if (r.get('doi') or '').lower() == doi.lower():
            return r
    return None


def pmc_aws(pmcid):
    """PMC Article Datasets on AWS (s3://pmc-oa-opendata, NCBI): latest version's metadata JSON (license_code, pdf md5)."""
    txt, _, _ = get(f'https://pmc-oa-opendata.s3.amazonaws.com/?list-type=2&prefix={pmcid}.')
    keys = re.findall(r'<Key>([^<]+\.json)</Key>', txt)
    vers = sorted({(int(m.group(1)), k) for k in keys for m in [re.match(rf'{pmcid}\.(\d+)/{pmcid}\.\d+\.json$', k)] if m})
    if not vers:
        return None
    key = vers[-1][1]
    meta = json.loads(get(f'https://pmc-oa-opendata.s3.amazonaws.com/{key}')[0])
    if not meta.get('is_pmc_openaccess') or not meta.get('pdf_url'):
        return None
    m = re.match(r's3://pmc-oa-opendata/([^?]+)(?:\?md5=([0-9a-f]+))?', meta['pdf_url'])
    lic = meta.get('license_code')
    return {'pdf_url': f'https://pmc-oa-opendata.s3.amazonaws.com/{m.group(1)}', 'md5': m.group(2), 'licence_raw': lic,
            'licence': norm_licence(lic), 'version': 'publishedVersion (PMC)' if not meta.get('is_manuscript') else 'acceptedVersion (PMC author manuscript)',
            'host': f'PMC Open Access dataset {pmcid}.{vers[-1][0]}',
            'licence_source': f'NCBI PMC Article Datasets on AWS, metadata s3://pmc-oa-opendata/{key} field "license_code" = {lic!r} (is_pmc_openaccess true)'}


def openalex(doi):
    txt, _, _ = get(f'https://api.openalex.org/works/doi:{urllib.parse.quote(doi)}?mailto=bruno.aristimunha@gmail.com')
    return json.loads(txt)


def candidates(doi, pmcid_hint=None):
    """ordered list of {'pdf_url', 'licence', 'licence_source', 'version', 'host'}"""
    out = []
    notes = []
    try:
        e = europepmc(doi)
    except Exception as ex:  # noqa: BLE001
        e = None
        notes.append(f'europepmc error {ex}')
    pmcid = (e or {}).get('pmcid') or pmcid_hint
    if pmcid:
        try:
            c = pmc_aws(pmcid)
            if c:
                out.append(c)
        except Exception as ex:  # noqa: BLE001
            notes.append(f'pmc aws error {ex}')
    if e is not None and pmcid and (e.get('isOpenAccess') == 'Y' or e.get('inEPMC') == 'Y'):
        lic = e.get('license')
        out.append({'pdf_url': f'https://europepmc.org/articles/{pmcid}?pdf=render', 'licence_raw': lic,
                    'licence': norm_licence(lic), 'version': 'publishedVersion (PMC)', 'host': f'Europe PMC {pmcid}',
                    'licence_source': f'Europe PMC REST API (resultType=core) field "license" = {lic!r} for {pmcid} / doi {doi}'})
    try:
        w = openalex(doi)
    except Exception as ex:  # noqa: BLE001
        w = None
        notes.append(f'openalex error {ex}')
    if w:
        for loc in w.get('locations') or []:
            if not loc.get('is_oa') or not loc.get('pdf_url'):
                continue
            src = ((loc.get('source') or {}).get('display_name')) or loc.get('landing_page_url')
            out.append({'pdf_url': loc['pdf_url'], 'licence_raw': loc.get('license'), 'licence': norm_licence(loc.get('license')),
                        'version': loc.get('version'), 'host': src,
                        'licence_source': f'OpenAlex work {w.get("id")} location {loc.get("landing_page_url")} field "license" = {loc.get("license")!r}'})
    # published versions first, then PMC, then accepted, then submitted
    rank = {'publishedVersion (PMC)': 0, 'publishedVersion': 1, 'acceptedVersion (PMC author manuscript)': 2, 'acceptedVersion': 2, 'submittedVersion': 3}
    out.sort(key=lambda c: rank.get(c['version'], 4))
    return out, notes, (w or {}).get('display_name'), e


def resolve(pid, plan, links, out_dir, download=True):
    row = plan.get(pid)
    d = {'id': pid, 'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    if not row:
        d['decision'] = 'no_plan_row'
        return d
    cid = row['cid']
    d['cid'] = cid
    cand = [r for r in links.get(cid, []) if r.get('confidence') in ('confirmed', 'probable') and r.get('paper_doi')]
    top = [r for r in cand if r.get('top') == 'yes'] or cand
    if not top:
        d['decision'] = 'no_confirmed_or_probable_paper'
        return d
    p = sorted(top, key=lambda r: int(r.get('link_rank') or 0))[0]
    doi = p['paper_doi'].strip()
    d.update(paper_doi=doi, confidence=p['confidence'], title=p.get('title'), journal=p.get('journal'), year=p.get('year'),
             version_in_links=p.get('version'), pmcid=p.get('pmcid') or None)
    try:
        locs, notes, _, _ = candidates(doi, p.get('pmcid') or None)
    except Exception as ex:  # noqa: BLE001
        d['decision'] = 'lookup_failed'
        d['error'] = str(ex)[:200]
        return d
    d['notes'] = notes
    d['locations'] = [{k: c[k] for k in ('host', 'version', 'licence_raw', 'licence', 'pdf_url')} for c in locs]
    ok = [c for c in locs if c['licence'] in ALLOWED]
    if not locs:
        d['decision'] = 'no_oa_pdf_location'
        return d
    if not ok:
        d['decision'] = 'licence_not_allowed'
        d['licences_seen'] = sorted({str(c['licence_raw']) for c in locs})
        return d
    if not download:
        d['decision'] = 'allowed_not_downloaded'
        return d
    od = os.path.join(out_dir, pid)
    os.makedirs(od, exist_ok=True)
    errs = []
    for c in ok:
        try:
            data, final, ctype = get(c['pdf_url'], timeout=120, binary=True)
        except Exception as ex:  # noqa: BLE001
            errs.append(f"{c['host']}: {ex}")
            continue
        if c.get('md5') and hashlib.md5(data).hexdigest() != c['md5']:
            errs.append(f"{c['host']}: md5 mismatch")
            continue
        if not data.startswith(b'%PDF') or len(data) < 20000:
            errs.append(f"{c['host']}: not a PDF ({ctype}, {len(data)} bytes)")
            continue
        name = slug(doi) + '.pdf'
        tmp = os.path.join(od, name + '.tmp')
        with open(tmp, 'wb') as fh:
            fh.write(data)
        os.replace(tmp, os.path.join(od, name))
        lname, lurl, lwhy = ALLOWED[c['licence']]
        sha = hashlib.sha256(data).hexdigest()
        lic = [f'Paper: {p.get("title") or ""}', f'DOI: https://doi.org/{doi}', f'Journal / year: {p.get("journal") or "n/a"} {p.get("year") or ""}',
               f'File: {name} (sha256 {sha}, {len(data)} bytes)', f'Downloaded from: {c["pdf_url"]} (final URL {final})',
               f'Version: {c["version"]}', f'Licence: {lname} ({lurl}); {lwhy}.',
               f'Source of the licence statement: {c["licence_source"]}; retrieved {d["time"]}.',
               'The PDF is included unchanged. Please cite the paper; the licence terms above apply to this file.']
        if c['licence'].startswith('cc-by-nc'):
            lic.append('Non-commercial licence: included only because this NEMAR copy is private and non-commercial; '
                       'remove before any public or commercial release.')
        with open(os.path.join(od, 'LICENSE.txt'), 'w') as fh:
            fh.write('\n'.join(lic) + '\n')
        d.update(decision='included', pdf=name, pdf_sha256=sha, pdf_bytes=len(data), licence=lname, licence_url=lurl,
                 licence_source=c['licence_source'], pdf_url=c['pdf_url'], version=c['version'], non_commercial=c['licence'].startswith('cc-by-nc'))
        break
    else:
        d['decision'] = 'download_failed'
        d['errors'] = errs[:6]
    return d


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--plan', required=True)
    ap.add_argument('--links', required=True)
    ap.add_argument('--no-download', action='store_true')
    ap.add_argument('ids', nargs='+')
    a = ap.parse_args(argv)
    plan = {r['id']: r for r in csv.DictReader(open(a.plan, encoding='utf-8'), delimiter='\t')}
    links = {}
    for r in csv.DictReader(open(a.links, encoding='utf-8')):
        links.setdefault(r['cid'], []).append(r)
    ids = a.ids
    if len(ids) == 1 and os.path.isfile(ids[0]):
        ids = [x.strip() for x in open(ids[0]) if x.strip()]
    os.makedirs(a.out, exist_ok=True)
    for pid in ids:
        d = resolve(pid, plan, links, a.out, not a.no_download)
        os.makedirs(os.path.join(a.out, pid), exist_ok=True)
        with open(os.path.join(a.out, pid, 'decision.json'), 'w') as fh:
            json.dump(d, fh, indent=1)
        print(f"PAPER {pid} {d['decision']} {d.get('paper_doi', '')} {d.get('licence', '') or ','.join(d.get('licences_seen', []))}", flush=True)
        time.sleep(0.5)


if __name__ == '__main__':
    sys.exit(main())
