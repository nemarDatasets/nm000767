"""Route 4 (gateway, small CLI calls): Exa semantic search for datasets still without a confirmed/probable link.

    python3 papers_exa.py [--max-calls 280]   -> R5/papers/r4_exa.jsonl  (appends; one Exa call per dataset, cached by cid)

Uses the literature-search-exa skill CLI (uv run scripts/exa_cli.py search ...); the key is read by the CLI, never here.
Query: dataset title + 'fNIRS' + first paradigm word; results are reduced to DOIs / PMCIDs / arXiv ids found in the
result URL; papers_link.py then resolves them through OpenAlex/Crossref and scores them like route 3 ('exa').
"""
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from papers_lib import P, clean_doi, extract_ids, jl, read_rows  # noqa: E402

EXA = os.path.expanduser('~/.agents/skills/literature-search-exa')
OUT = os.path.join(P, 'r4_exa.jsonl')
RAW = os.path.join(P, 'exa_raw')
os.makedirs(RAW, exist_ok=True)


def url_ids(u):
    ids = extract_ids(u)
    m = re.search(r'/pmc/articles/(PMC\d+)|pmc\.ncbi\.nlm\.nih\.gov/articles/(PMC\d+)', u, re.I)
    if m:
        ids.append(('pmcid', (m.group(1) or m.group(2)).upper(), u))
    m = re.search(r'frontiersin\.org/articles?/(10\.\d+/[^/?#]+)', u)
    if m:
        ids.append(('doi', clean_doi(m.group(1)), u))
    m = re.search(r'nature\.com/articles/(s\d{5}-\d{3}-\d{4,5}-\w)', u)
    if m:
        ids.append(('doi', '10.1038/' + m.group(1).lower(), u))
    m = re.search(r'mdpi\.com/(\d{4}-\d{4})/(\d+)/(\d+)/(\d+)', u)
    if m:
        ids.append(('mdpi', u, u))
    m = re.search(r'biorxiv\.org/content/(10\.1101/[\d.]+)', u)
    if m:
        ids.append(('doi', m.group(1), u))
    m = re.search(r'(?:psyarxiv\.com|osf\.io/preprints/psyarxiv)/([a-z0-9]{5})', u)
    if m:
        ids.append(('doi', '10.31234/osf.io/' + m.group(1), u))
    m = re.search(r'pubmed\.ncbi\.nlm\.nih\.gov/(\d+)', u)
    if m:
        ids.append(('pmid', m.group(1), u))
    seen, out = set(), []
    for k, v, s in ids:
        if (k, v) not in seen and k != 'mdpi':
            seen.add((k, v))
            out.append((k, v))
    return out


def main():
    max_calls = int(sys.argv[sys.argv.index('--max-calls') + 1]) if '--max-calls' in sys.argv else 280
    rows = {r['cid']: r for r in read_rows()}
    links = jl(os.path.join(P, 'links.scored.jsonl'))
    good = {s['cid'] for s in links if s['top'] and s['confidence'] in ('confirmed', 'probable')}
    done = {x['cid'] for x in jl(OUT)}
    todo = [c for c in rows if c not in good and c not in done]
    print('datasets without confirmed/probable link', len(rows) - len(good), 'to query', len(todo), 'cap', max_calls)
    calls = 0
    f = open(OUT, 'a')
    for cid in todo:
        if calls >= max_calls:
            break
        r = rows[cid]
        title = r['dataset_title'] if r.get('dataset_title') not in ('', 'unknown') else r.get('dataset')
        title = re.sub(r'^(data|dataset|raw data)\s*(for|from|of)?\s*[:\-]?\s*', '', title or '', flags=re.I)[:200]
        task = (r.get('tasks') or '').split(';')[0].strip()
        q = f'{title} fNIRS' + (f' {task}' if task and task != 'unknown' and task.lower() not in title.lower() else '')
        y = r.get('publication_year')
        args = ['uv', 'run', 'scripts/exa_cli.py', 'search', q, '--num-results', '6', '--text', '--max-chars', '400']
        if y and y.isdigit():
            args += ['--start-date', f'{int(y) - 4}-01-01']
        p = subprocess.run(args, cwd=EXA, capture_output=True, text=True, timeout=120)
        calls += 1
        raw = os.path.join(RAW, re.sub(r'[^A-Za-z0-9]+', '_', cid) + '.json')
        open(raw, 'w').write(p.stdout)
        try:
            js = json.loads(p.stdout)
        except Exception:  # noqa: BLE001
            f.write(json.dumps({'cid': cid, 'route': 'exa', 'kind': 'error', 'value': q, 'relation': 'exa-error', 'source': 'exa',
                                'evidence': (p.stderr or '')[-200:]}) + '\n')
            continue
        n = 0
        for res in js.get('results') or []:
            u = res.get('url') or ''
            ids = url_ids(u)
            if not ids and res.get('title') and len(res['title']) > 25:
                ids = [('title', res['title'][:300])]
            for k, v in ids:
                f.write(json.dumps({'cid': cid, 'route': 'exa', 'kind': k, 'value': v, 'relation': 'exa semantic search', 'source': 'exa',
                                    'query': q, 'paper': {'title': res.get('title'), 'year': (res.get('publishedDate') or '')[:4]},
                                    'evidence': f'Exa "{q[:100]}" -> {u} "{(res.get("title") or "")[:100]}"'}, ensure_ascii=False) + '\n')
                n += 1
        if n == 0:
            f.write(json.dumps({'cid': cid, 'route': 'exa', 'kind': 'error', 'value': q, 'relation': 'exa-no-paper-id', 'source': 'exa',
                                'evidence': ' | '.join((x.get('url') or '') for x in js.get('results') or [])[:400]}) + '\n')
        f.flush()
        if calls % 20 == 0:
            print('exa calls', calls, cid, flush=True)
    f.close()
    print('exa calls used', calls)
    open(os.path.join(P, 'exa.calls'), 'a').write(f'{calls}\n')


if __name__ == '__main__':
    main()
