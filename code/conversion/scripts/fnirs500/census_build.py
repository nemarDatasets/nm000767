"""Assemble the fNIRS census table (see census.py for the measurement side).

    python3 census.py build TARGETS.jsonl MEASURE_DIR OUT_DIR --gold sposso_datasets.csv --gold-map docs/fnirs/gold.tsv
        [--decisions containers/decisions.tsv] [--candidates verify/candidates.jsonl] [--meta census/meta.jsonl]

Writes OUT_DIR/fnirs_datasets.csv + .tsv, SUMMARY.md, QC.md, qc_gold.tsv. Only reads its inputs.
"""
import collections
import csv
import json
import os
import re
import statistics
import time

import census as C
import census_fields as F
import open_containers as oc

GOLD_COLS = ['name', 'role', 'dataset', 'category', 'subcategory', 'population', 'participants', 'hours', 'folder', 'data_source', 'paper']
EXTRA_COLS = ['cid', 'gold_match', 'gold_name', 'verified_class',
              'dataset_title', 'description_short', 'description_src',
              'creators', 'creators_src', 'institution', 'institution_src', 'country', 'country_src',
              'publication_year', 'dataset_version', 'year_src', 'publisher',
              'licence', 'licence_url', 'redistribution', 'licence_src', 'access', 'access_src',
              'repository', 'url', 'doi', 'paper_doi', 'paper_doi_src', 'paper_title', 'paper_journal', 'paper_year', 'paper_src',
              'participants_src', 'subjects_measured', 'subjects_measured_src', 'subjects_stated', 'subjects_stated_src',
              'population_src', 'clinical_condition', 'age_group', 'age_range', 'age_mean', 'age_src', 'sex_split', 'sex_src',
              'n_recordings', 'hours_src', 'hours_measured', 'hours_sidecar', 'hours_estimated', 'hours_paper',
              'channels_median', 'channels_min', 'channels_max', 'channels_src', 'sources', 'detectors',
              'fs', 'fs_src', 'wavelengths', 'wavelengths_src', 'montage_regions', 'regions_src', 'device', 'device_src',
              'format', 'bids_compliant', 'bids_src', 'tasks_n', 'tasks', 'tasks_src', 'conditions', 'paradigm', 'category_src',
              'events_available', 'events_src', 'recording_setting', 'setting_src', 'multimodal', 'multimodal_src',
              'n_files', 'size_gb', 'checksums_available', 'checksums_src', 'local_path', 'mirrors', 'flags', 'notes']
NONE_COLS = {'flags', 'notes', 'mirrors'}
COLS = GOLD_COLS + EXTRA_COLS
VERIFIED_CLASSES = {}
DUP_OF = collections.defaultdict(set)      # canonical cid -> cids the decide loop marked DUPLICATE of it


def slug(s, n=48):
    s = re.sub(r'[^a-z0-9]+', '_', (s or '').lower()).strip('_')
    return s[:n].rstrip('_')


def fmt(x, nd=2):
    if x is None or x == '':
        return ''
    if isinstance(x, float):
        return f'{x:.{nd}f}'.rstrip('0').rstrip('.') if abs(x) < 1e6 else str(int(x))
    if isinstance(x, (list, tuple)):
        return '; '.join(str(v) for v in x)
    return str(x)


def load_gold(path):
    out = {}
    if path and os.path.exists(path):
        for r in csv.DictReader(open(path)):
            out[r['name']] = r
    return out


def load_gold_map(path):
    """gold.tsv identity -> gold name (one gold dataset can have several sources)."""
    m = collections.defaultdict(set)
    if path and os.path.exists(path):
        lines = [ln for ln in open(path) if not ln.startswith('#')]
        for r in csv.DictReader(lines, delimiter='\t'):
            m[C.norm_cid(r.get('identity'))].add(r['name'])
            if r.get('doi'):
                m['doi:' + r['doi'].lower()].add(r['name'])
    return m


def load_decisions(path):
    out = {}
    if path and os.path.exists(path):
        for r in csv.DictReader(open(path), delimiter='\t'):
            out[C.norm_cid(r['cid'])] = r
    return out


def load_candidates(path, ids):
    out = {}
    if path and os.path.exists(path):
        with open(path) as f:
            for ln in f:
                if not any(i in ln for i in ('"cid"',)):
                    continue
                try:
                    d = json.loads(ln)
                except Exception:  # noqa: BLE001
                    continue
                if d.get('cid') in ids:
                    out[d['cid']] = d
    return out


def load_meta(path):
    out = {}
    if path and os.path.exists(path):
        for ln in open(path):
            try:
                d = json.loads(ln)
                out[d['cid']] = d
            except Exception:  # noqa: BLE001
                pass
    return out


DATA_DOI_PREFIX = re.compile(r'^10\.(5281|6084|17605|5061|17632|7910|17026|18112|57760|34973|26078|21979|15132|25740|57745|13026|48550/arxiv\.\d+v\d)/', re.I)
DOI_RX = re.compile(r'\b(10\.\d{4,9}/[^\s"<>,;)\]]+)')


def doi_in_text(text, own=''):
    """First DOI in free text that is not the dataset's own DOI or a data-repository DOI (likely the paper)."""
    for m in DOI_RX.finditer(text or ''):
        d = m.group(1).rstrip('.').lower()
        if own and d.startswith((own or '').lower()):
            continue
        if DATA_DOI_PREFIX.match(d):
            continue
        return d
    return ''


def estimate_from_decision(dec, exts_counts):
    """hours estimate = sample file duration x number of files with that extension (container-sample estimate)."""
    if not dec:
        return None, ''
    dur = C._f(dec.get('duration_s'))
    if not dur:
        return None, ''
    ev = dec.get('evidence') or ''
    m = re.match(r'\s*([^:;]+?)(?::|\s)', ev)
    first = (m.group(1) if m else '').split('!')[-1]
    e = oc.ext_of(first)
    n = exts_counts.get(e) or 0
    if not n:
        return None, ''
    return dur * n / 3600.0, f'container sample {first} {round(dur)} s x {n} .{e} files'


def gold_names_of(t, gold, gold_map):
    nc = C.norm_cid(t['cid'])
    g = {x.strip()[5:] for x in (t.get('gold') or '').split(';') if x.strip().startswith('gold:')}
    g |= gold_map.get(nc, set())
    if t.get('doi'):
        g |= gold_map.get('doi:' + t['doi'].lower(), set())
    return sorted(x for x in g if x in gold)


def primary_rows(targets, gold, gold_map, measure_dir):
    """gold name -> cid carrying the paper values (largest downloaded size), so totals count a gold dataset once."""
    best = {}
    for t in targets:
        for gname in gold_names_of(t, gold, gold_map)[:1]:
            size = C._f(t.get('ledger_bytes')) or C._f(t.get('size_bytes')) or 0
            if gname not in best or size > best[gname][0]:
                best[gname] = (size, t['cid'])
    return {k: v[1] for k, v in best.items()}


def content_duplicates(fpsets, priority):
    """cid -> (other cid, shared, total) when >= 50% of the cid's recording fingerprints already belong to a record
    earlier in `priority` (gold rows, then canonical cids, then larger records)."""
    owner, dup = {}, {}
    for cid in priority:
        fps = fpsets.get(cid) or set()
        if not fps:
            continue
        shared = collections.Counter(owner[f] for f in fps if f in owner)
        if shared:
            other, n = shared.most_common(1)[0]
            if sum(shared.values()) >= 0.5 * len(fps):
                dup[cid] = (other, sum(shared.values()), len(fps))
                continue
        for f in fps:
            owner.setdefault(f, cid)
    return dup


M2 = {}


def build_rows(targets, measure_dir, gold, gold_map, decisions, cands, meta, m2s=None):
    m2s = M2 if m2s is None else m2s
    rows = []
    primary = primary_rows(targets, gold, gold_map, measure_dir)
    fpsets = {}
    for t in targets:
        mp = os.path.join(measure_dir, 'rec', oc.safe_cid(t['cid']) + '.json')
        if os.path.exists(mp):
            try:
                fpsets[t['cid']] = {r.get('fp') or f"n:{os.path.basename(r['path'].split('!')[-1]).lower()}:{r.get('size')}"
                                    for r in json.load(open(mp)).get('recordings', []) if not r.get('error')}
            except Exception:  # noqa: BLE001
                pass
    gold_primary = set(primary.values())
    prio = sorted(fpsets, key=lambda c: (c not in gold_primary, c.startswith(':'), -len(fpsets[c]), c))
    dups = content_duplicates(fpsets, prio)
    for t in targets:
        cid = t['cid']
        nc = C.norm_cid(cid)
        mpath = os.path.join(measure_dir, 'rec', oc.safe_cid(cid) + '.json')
        res = json.load(open(mpath)) if os.path.exists(mpath) else {}
        cand = cands.get(cid, {})
        mt = meta.get(cid, {})
        desc = ' '.join(x for x in [cand.get('description') or '', mt.get('dc_description') or ''] if x)
        text_all = ' '.join([t.get('title') or '', desc, ' '.join(cand.get('keywords') or []) if isinstance(cand.get('keywords'), list) else str(cand.get('keywords') or ''),
                             (res.get('readme') or '')[:6000], mt.get('abstract') or ''])
        dec = decisions.get(nc) or {}
        fb_fs = C._f(dec.get('fs')) or C.stated_fs(text_all)
        s = C.summarize(res, fallback_fs=fb_fs) if res.get('state') == 'measured' else {}
        notes, flags = [], []
        # gold
        gnames = set()
        for g in (t.get('gold') or '').split(';'):
            g = g.strip()
            if g.startswith('gold:'):
                gnames.add(g[5:])
        gnames |= gold_map.get(nc, set())
        if t.get('doi'):
            gnames |= gold_map.get('doi:' + t['doi'].lower(), set())
        rejected = sorted(x.strip()[9:] for x in (t.get('gold') or '').split(';') if x.strip().startswith('rejected:'))
        if rejected:
            notes.append('sposso rejected loader: ' + ', '.join(rejected))
        gnames = sorted(g for g in gnames if g in gold)
        g = gold[gnames[0]] if gnames else None
        secondary = bool(g) and primary.get(gnames[0], cid) != cid
        dup = dups.get(cid)
        if dup:
            notes.append(f'content duplicate of {dup[0]}: {dup[1]}/{dup[2]} recordings identical (first 64 samples)')
        # exts counts for estimates
        exts_counts = dict(res.get('exts') or {})
        if not exts_counts:
            for kv in (t.get('exts') or '').split(','):
                if ':' in kv:
                    k, v = kv.rsplit(':', 1)
                    exts_counts[k] = int(v) if v.isdigit() else 0
        h_est, est_why = estimate_from_decision(dec, exts_counts)
        # hours
        h_meas = s.get('hours') if s.get('hours_src', '').startswith('measured') else None
        h_side = s.get('sidecar_hours')
        h_paper = C._f(g.get('hours')) if g else None
        if dup and not (g and not secondary):
            hours, hsrc = None, f'content duplicate of {dup[0]}'
        elif secondary:
            hours, hsrc = None, f'counted on gold row {primary[gnames[0]]}'
        elif g and h_paper is not None:
            hours, hsrc = h_paper, 'paper (gold)'
        elif h_meas is not None:
            hours, hsrc = h_meas, s['hours_src']
        elif h_side is not None:
            hours, hsrc = h_side, 'BIDS-sidecar'
        elif h_est is not None:
            hours, hsrc = h_est, 'estimate (container sample x files)'
            notes.append(est_why)
        else:
            hours, hsrc = None, 'unknown'
        if s.get('hours_note'):
            notes.append(s['hours_note'])
        # subjects
        subj_m, subj_m_src = s.get('subjects'), s.get('subjects_src', '')
        st = C.stated_participants(' '.join([t.get('title') or '', desc, mt.get('abstract') or '', (res.get('readme') or '')[:6000]]))
        meta_n = C._f(t.get('participants')) or C._f(cand.get('participants'))
        subj_stated, subj_stated_src = (int(meta_n), 'metadata (repository participants field)') if meta_n else \
            ((st[0], f'metadata text: "{st[1]}"') if st else (None, ''))
        p_paper = C._f(g.get('participants')) if g else None
        if dup and not (g and not secondary):
            part, psrc = None, f'content duplicate of {dup[0]}'
        elif secondary:
            part, psrc = None, f'counted on gold row {primary[gnames[0]]}'
        elif g and p_paper is not None:
            part, psrc = int(p_paper), 'paper (gold)'
        elif subj_m:
            part, psrc = subj_m, subj_m_src
        elif subj_stated:
            part, psrc = subj_stated, subj_stated_src
        else:
            part, psrc = None, 'unknown'
        # category
        if g:
            cat, sub, csrc = g['category'], g['subcategory'], 'paper (gold)'
        else:
            cat, sub, csrc = C.categorize(t.get('title'), desc + ' ' + (mt.get('abstract') or ''), s.get('tasks') or [])
            csrc = f'rule on {csrc}' if csrc else ''
        # population / age
        pop_text = ' '.join([t.get('title') or '', desc, mt.get('abstract') or ''])
        if g:
            pop, popsrc = g['population'], 'paper (gold)'
        else:
            pop = C.population_label(pop_text, s.get('groups'))
            popsrc = 'BIDS participants.tsv group' if s.get('groups') else 'metadata text'
        ag = C.age_group(list(s['ages']), '') if s.get('ages') else C.age_group([], pop_text + ' ' + (pop or ''))
        # device / format / modalities
        devs = s.get('device_files') or []
        dsrc = 'files' if devs else ''
        if not devs:
            devs = C.detect_devices([t.get('title') or '', desc, (res.get('readme') or '')[:6000], mt.get('abstract') or ''])
            dsrc = 'metadata text' if devs else ''
        mods_f = s.get('modalities_files') or []
        mods_t = [x for x in C.detect_modalities([t.get('title') or '', desc, mt.get('abstract') or '']) if x not in mods_f]
        mm = sorted(set(mods_f) | set(mods_t))
        mmsrc = '; '.join(x for x in [('files: ' + ', '.join(mods_f)) if mods_f else '', ('text: ' + ', '.join(mods_t)) if mods_t else ''] if x)
        # tasks
        tasks = s.get('tasks') or []
        para = C.paradigm_labels([t.get('title') or '', ' '.join(tasks), ' '.join(s.get('conditions') or [])])
        if not para:
            para = C.paradigm_labels([desc[:1500]])
        tasks_src = s.get('tasks_src') or ''
        if not tasks:
            tasks = para
            tasks_src = 'paradigm keywords (title/description)' if para else ''
        # channels
        ch_med = s.get('channels_median')
        ch_src = s.get('channels_src', '')
        if ch_med is None and C._f(dec.get('n_ch')):
            ch_med = int(float(dec['n_ch']))
            s['channels_min'] = s['channels_max'] = ch_med
            ch_src = 'container sample (data columns; not pairs)'
        fs = s.get('fs')
        fs_src = s.get('fs_src', '')
        if fs is None and C._f(dec.get('fs')):
            fs, fs_src = C._f(dec['fs']), 'container sample'
        if fs is None and C.stated_fs(text_all):
            fs, fs_src = C.stated_fs(text_all), 'metadata text'
        # flags
        if hours and part and hours / part > 24:
            flags.append(f'hours/subject {hours / part:.1f} > 24')
        if (s.get('channels_max') or 0) > 300:
            flags.append(f'channels_max {s.get("channels_max")} > 300')
        if fs and fs > 100 and not oc.DOT_TD.search(text_all):
            flags.append(f'fs {fs} > 100 Hz (not DOT/TD)')
        if s.get('max_recording_h') and s['max_recording_h'] > 24:
            flags.append(f'a recording of {s["max_recording_h"]} h')
        if C.ANIMAL_RX.search(' '.join([t.get('title') or '', desc[:3000]])):
            flags.append('check: text mentions animals (' + C.ANIMAL_RX.search(' '.join([t.get('title') or '', desc[:3000]])).group(0) + ')')
        if s.get('n_implausible'):
            flags.append(f"{s['n_implausible']} recordings with implausible fs/duration not counted")
        if res.get('truncated'):
            flags.append('measurement truncated (file cap/time budget)')
        if not res:
            notes.append('not measured yet')
        elif res.get('state') != 'measured':
            notes.append(f"measure state {res.get('state')}")
        if s.get('family_hours') and len(s['family_hours']) > 1:
            notes.append('hours by format ' + ', '.join(f'{k}={v}' for k, v in s['family_hours'].items()) + f' (counted: {s.get("family")})')
        if g and h_meas is not None and h_paper:
            notes.append(f'measured {h_meas:.2f} h vs paper {h_paper:.2f} h ({(h_meas - h_paper) / h_paper * 100:+.0f}%)')
        if g and subj_m and p_paper:
            notes.append(f'measured {subj_m} subjects vs paper {int(p_paper)}')
        paper_doi, pdsrc = '', ''
        if g and g.get('paper'):
            paper_doi, pdsrc = re.sub(r'^https?://(dx\.)?doi\.org/', '', g['paper']), 'paper (gold)'
        elif mt.get('paper_doi'):
            paper_doi, pdsrc = mt['paper_doi'], mt.get('paper_doi_src') or 'DataCite relatedIdentifiers'
        else:
            paper_doi = doi_in_text(desc + ' ' + (res.get('readme') or ''), t.get('doi'))
            pdsrc = 'DOI in repository text' if paper_doi else ''
        size_b = res.get('bytes') or C._f(t.get('ledger_bytes')) or C._f(t.get('size_bytes'))
        title = (t.get('title') or '').strip() or (cand.get('title') or '').strip() or (desc.strip()[:120] if desc.strip() else nc)
        name = g['name'] if g else slug(title)
        row = {
            'name': name, 'role': g['role'] if g else '', 'dataset': g['dataset'] if g else re.sub(r'<[^>]+>', '', title)[:160],
            'category': cat, 'subcategory': sub, 'population': pop, 'participants': part, 'hours': round(hours, 2) if hours is not None else None,
            'folder': g['folder'] if g else slug(nc.replace(':', '_')), 'data_source': g['data_source'] if g else (t.get('landing') or (('https://doi.org/' + t['doi']) if t.get('doi') else '')),
            'paper': g['paper'] if g else (('https://doi.org/' + paper_doi) if paper_doi else ''),
            'cid': cid, 'verified_class': t.get('class'), 'gold_name': ';'.join(gnames),
            'participants_src': psrc, 'subjects_measured': subj_m, 'subjects_measured_src': subj_m_src,
            'subjects_stated': subj_stated, 'subjects_stated_src': subj_stated_src,
            'n_recordings': s.get('n_recordings'), 'hours_src': hsrc, 'hours_measured': h_meas, 'hours_sidecar': h_side,
            'hours_estimated': round(h_est, 3) if h_est else None, 'hours_paper': h_paper,
            'channels_median': ch_med, 'channels_min': s.get('channels_min'), 'channels_max': s.get('channels_max'), 'channels_src': ch_src,
            'sources': s.get('sources'), 'detectors': s.get('detectors'), 'fs': fs, 'fs_src': fs_src,
            'wavelengths': s.get('wavelengths') or '', 'device': '; '.join(devs), 'device_src': dsrc,
            'format': '; '.join(s.get('formats') or []) or (t.get('exts') or '')[:80], 'tasks_n': len(tasks) or None,
            'tasks': '; '.join(tasks[:15]), 'tasks_src': tasks_src, 'conditions': '; '.join((s.get('conditions') or [])[:12]),
            'paradigm': '; '.join(para[:5]), 'category_src': csrc, 'multimodal': '; '.join(mm), 'multimodal_src': mmsrc,
            'population_src': popsrc, 'age_group': ag, 'licence': C.normalize_licence(t.get('license')),
            'size_gb': round(size_b / 1e9, 3) if size_b else None, 'repository': t.get('group'), 'url': t.get('landing') or '',
            '_dup': bool(dup), 'doi': t.get('doi') or '', 'paper_doi': paper_doi, 'paper_doi_src': pdsrc, 'flags': '; '.join(flags), 'notes': ' | '.join(notes)[:600],
        }
        row.update(describe(t, res, s, m2s.get(cid) or {}, g, cand, desc, pop, mt, dup, dups, cid))
        rows.append(row)
    # content-duplicate mirrors in both directions
    by = {r['cid']: r for r in rows}
    for c, (other, n, tot) in dups.items():
        if other in by:
            by[other]['mirrors'] = '; '.join(x for x in [by[other].get('mirrors'), f'{c} (content copy, {n}/{tot} recordings)'] if x)
    return rows


def describe(t, res, s, m2, g, cand, desc, pop, mt, dup, dups, cid):
    """The descriptive columns requested on 2026-11-04 (licence, access, people, years, paper, ages, sex, setting, files)."""
    dc = m2.get('datacite') or {}
    nat = m2.get('native') or {}
    oad = m2.get('openalex_dataset') or {}
    pap = m2.get('paper') or {}
    bids = F.read_dataset_description(t.get('target_dir'))
    out = {}
    title = dc.get('title') or nat.get('title') or bids.get('Name') or t.get('title') or cand.get('title') or ''
    out['dataset_title'] = re.sub(r'<[^>]+>', '', title)[:200]
    dtexts = [('DataCite description', dc.get('description')), ('repository API', nat.get('description')),
              ('candidate description', cand.get('description') or desc), ('README', res.get('readme'))]
    out['description_short'], out['description_src'] = '', ''
    for src, txt in dtexts:
        d = F.short_description(txt)
        if d:
            out['description_short'], out['description_src'] = d, src
            break
    creators, inst, countries, prov = F.people(dc, nat, oad, pap, bids if isinstance(bids, dict) else {})
    out['creators'] = '; '.join(creators[:12]) + (f' (+{len(creators) - 12})' if len(creators) > 12 else '')
    out['creators_src'] = prov.get('creators', '')
    out['institution'], out['institution_src'] = inst, prov.get('institution', '')
    out['country'], out['country_src'] = '; '.join(countries), prov.get('country', '')
    year = dc.get('year') or nat.get('year') or oad.get('year')
    out['publication_year'] = year or ''
    out['year_src'] = 'DataCite' if dc.get('year') else ('repository API' if nat.get('year') else ('OpenAlex (dataset)' if oad.get('year') else ''))
    ver = dc.get('version') or nat.get('version') or ''
    if not ver:
        mv = re.search(r'\.v(\d+(?:\.\d+)*)$|openneuro\.ds\d+\.v([\d.]+)', (t.get('doi') or '').lower())
        ver = (mv.group(1) or mv.group(2)) if mv else ''
    out['dataset_version'] = ver
    out['publisher'] = dc.get('publisher') or nat.get('publisher') or t.get('group') or ''
    sp, url, redis, lsrc = F.licence_info(dc.get('rights'), nat.get('rights'), (bids or {}).get('License'), t.get('license') or cand.get('license'))
    out.update({'licence': sp, 'licence_url': url, 'redistribution': redis, 'licence_src': lsrc})
    acc, asrc = F.access_level(t.get('group'), t.get('access') or cand.get('access'), t.get('ledger_ok'), cid)
    out['access'], out['access_src'] = acc, asrc
    out['paper_title'] = pap.get('title') or ''
    out['paper_journal'] = pap.get('journal') or ''
    out['paper_year'] = pap.get('year') or ''
    out['paper_src'] = ('OpenAlex via ' + m2['paper_src']) if pap else ''
    # ages / sex: participants.tsv (measured) > text
    ages = list(s.get('ages') or [])
    sex = {}
    for p in res.get('participants') or []:
        path = p.get('path') or ''
        if '!' not in path and t.get('target_dir'):
            try:
                a2, sx = F.parse_participants_file(open(os.path.join(t['target_dir'], path), errors='replace').read())
                for k, v in sx.items():
                    sex[k] = sex.get(k, 0) + v
            except Exception:  # noqa: BLE001
                pass
    text = ' '.join(x or '' for x in (dc.get('description'), nat.get('description'), cand.get('description'), desc, pap.get('abstract'), (res.get('readme') or '')[:6000]))
    if ages:
        out['age_range'], out['age_mean'], out['age_src'] = f'{ages[0]}-{ages[2]} years', f'median {ages[1]}', 'BIDS participants.tsv'
    else:
        rng, mean = F.age_from_text(text)
        out['age_range'], out['age_mean'] = rng, mean
        out['age_src'] = 'metadata/paper text' if (rng or mean) else ''
    if sex:
        out['sex_split'], out['sex_src'] = f"{sex.get('F', 0)} F / {sex.get('M', 0)} M", 'BIDS participants.tsv'
    else:
        sx = F.sex_from_text(text)
        out['sex_split'], out['sex_src'] = sx, ('metadata/paper text' if sx else '')
    if not g and pop.startswith(('Healthy (assumed', 'possibly')):
        pop2 = C.population_label('\n'.join([out['dataset_title'], (bids or {}).get('Name') or '', text]), s.get('groups'))
        if pop2.startswith('clinical'):
            pop = pop2
            out['population'], out['population_src'] = pop2, 'dataset title / description / README text'
    if g:
        cc = g.get('population') or ''
        out['clinical_condition'] = 'none (healthy)' if cc.strip().lower().startswith('healthy') else cc
    else:
        out['clinical_condition'] = pop.split(': ', 1)[1] if pop.startswith('clinical: ') else ('unclear: ' + pop if pop.startswith('possibly') else 'none stated (healthy assumed)')
    out['recording_setting'], out['setting_src'] = F.recording_setting(' '.join([t.get('title') or '', text]))
    wl = s.get('wavelengths') or []
    if wl:
        out['wavelengths_src'] = 'measured (probe / SD.Lambda / .hdr)'
    else:
        wl = sorted({int(x) for x in re.findall(r'\b(6[5-9]\d|7\d\d|8\d\d|9[0-4]\d)\s?nm\b', text)})[:4]
        out['wavelengths_src'] = 'metadata text' if wl else ''
    out['wavelengths'] = '; '.join(str(int(w)) for w in wl)
    out['montage_regions'], out['regions_src'] = F.brain_regions(' '.join([t.get('title') or '', text]))
    out['events_available'], out['events_src'] = F.events_available(res, s)
    out['bids_compliant'], out['bids_src'] = F.bids_compliant(res, bids if isinstance(bids, dict) else {})
    out['n_files'] = res.get('n_files') or t.get('ledger_n_files') or t.get('n_files') or ''
    ex = list((res.get('exts') or {}).keys())
    out['checksums_available'], out['checksums_src'] = F.checksums(t.get('group'), ex, [f for f in (res.get('names_sample') or [])], t.get('ledger_verified_files'))
    out['local_path'] = t.get('target_dir') or 'not downloaded'
    mir = []
    if dup:
        mir.append(f'{dup[0]} (this row is a content copy)')
    mir += [f'{c} (decide-loop duplicate)' for c in sorted(DUP_OF.get(cid, set()) | DUP_OF.get(C.norm_cid(cid), set()))][:15]
    try:
        al = json.loads((cand.get('aliases') or '[]').replace("'", '"'))
    except Exception:  # noqa: BLE001
        al = []
    mir += [f'{a} (alias)' for a in al if a and a != cid][:10]
    rel = [d for (rt, d, typ) in dc.get('related') or [] if rt in ('IsIdenticalTo', 'IsVersionOf', 'HasVersion', 'IsVariantFormOf', 'IsDerivedFrom')]
    mir += [f'{d} (DataCite related)' for d in rel][:10]
    out['mirrors'] = '; '.join(mir)
    out['gold_match'] = 'yes' if g else ('rejected by sposso: ' + ', '.join(x.strip()[9:] for x in (t.get('gold') or '').split(';') if x.strip().startswith('rejected:'))
                                          if 'rejected:' in (t.get('gold') or '') else 'no')
    return out


def write_table(rows, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    for ext, delim in (('csv', ','), ('tsv', '\t')):
        p = os.path.join(out_dir, f'fnirs_datasets.{ext}')
        with open(p + '.tmp', 'w', newline='') as f:
            w = csv.DictWriter(f, fieldnames=COLS, delimiter=delim, extrasaction='ignore')
            w.writeheader()
            for r in rows:
                vals = {}
                for k in COLS:
                    v = fmt(r.get(k))
                    if v == '' or v == 'None':
                        v = 'none' if k in NONE_COLS else 'unknown'
                    vals[k] = v.replace('\t', ' ').replace('\n', ' ').replace('\r', ' ')
                w.writerow(vals)
        os.replace(p + '.tmp', p)


def qc_gold(rows, gold):
    """Per gold dataset: measured hours/subjects (summed over its census rows) vs paper."""
    by = collections.defaultdict(list)
    for r in rows:
        for g in (r['gold_name'] or '').split(';'):
            if g:
                by[g].append(r)
    out = []
    for name, g in gold.items():
        rs = by.get(name, [])
        rm = [r for r in rs if not r.get('_dup')]          # alias / content-duplicate rows are not added twice
        hm = [r['hours_measured'] for r in rm if r['hours_measured'] is not None]
        sm = [r['subjects_measured'] for r in rm if r['subjects_measured']]
        hp, sp = C._f(g['hours']), C._f(g['participants'])
        hsum = sum(hm) if hm else None
        ssum = max(sm) if sm else None                     # several sources of one study share participants
        d_h = (hsum - hp) / hp * 100 if hsum is not None and hp else None
        d_s = (ssum - sp) / sp * 100 if ssum is not None and sp else None
        out.append({'gold_name': name, 'n_census_rows': len(rs), 'cids': ';'.join(r['cid'] for r in rs),
                    'hours_paper': hp, 'hours_measured': round(hsum, 2) if hsum is not None else None, 'hours_diff_pct': round(d_h, 1) if d_h is not None else None,
                    'subjects_paper': sp, 'subjects_measured': ssum, 'subjects_diff_pct': round(d_s, 1) if d_s is not None else None,
                    'measured_src': ';'.join(sorted({r['hours_src'] for r in rs})), 'notes': ' | '.join(r['notes'] for r in rs)[:300]})
    return out


def md_table(head, rows):
    s = '| ' + ' | '.join(head) + ' |\n|' + '---|' * len(head) + '\n'
    for r in rows:
        s += '| ' + ' | '.join(fmt(x) for x in r) + ' |\n'
    return s


def write_summary(rows, qc, out_dir, stamp, n_targets):
    H = lambda r: r['hours'] or 0  # noqa: E731
    tot_h = sum(H(r) for r in rows)
    tot_s = sum(r['participants'] or 0 for r in rows)
    meas = [r for r in rows if r['hours_measured'] is not None]
    def grp(x):
        for k in ('measured', 'content duplicate', 'counted on gold row', 'metadata'):
            if x.startswith(k):
                return k
        return x
    src = collections.Counter(grp(r['hours_src']) for r in rows)
    psrc = collections.Counter(grp(r['participants_src']) for r in rows)
    lines = [f'# fNIRS census: summary ({stamp})', '',
             f'- Datasets (VERIFIED_TS rows): **{len(rows)}** (targets {n_targets})',
             f'- Subjects (best value per row): **{tot_s:,}**; rows with a value: {sum(1 for r in rows if r["participants"])}',
             f'- Hours (best value per row): **{tot_h:,.1f} h**; rows with a value: {sum(1 for r in rows if r["hours"] is not None)}',
             f'- Hours measured from files: {sum(r["hours_measured"] for r in meas):,.1f} h over {len(meas)} rows '
             f'({len(meas) / max(1, len(rows)) * 100:.0f}% of rows)',
             f'- Rows not added to the totals: {sum(1 for r in rows if r.get("_dup"))} content duplicates of another row (identical recordings), '
             f'{sum(1 for r in rows if r["hours_src"].startswith("counted on gold row"))} extra sources of a gold dataset',
             f'- Hours provenance: ' + ', '.join(f'{k} {v}' for k, v in src.most_common()),
             f'- Participants provenance: ' + ', '.join(f'{k} {v}' for k, v in psrc.most_common()), '',
             'Best value rule: gold rows keep the paper values of sposso/fnirs-datasets (their measured values are in hours_measured / '
             'subjects_measured and in QC.md); other rows use measured > BIDS sidecar > container-sample estimate > metadata text.', '']
    for key, title in (('category', 'By category'), ('repository', 'By repository')):
        agg = collections.defaultdict(lambda: [0, 0, 0.0])
        for r in rows:
            a = agg[r[key] or '(none)']
            a[0] += 1
            a[1] += r['participants'] or 0
            a[2] += H(r)
        lines += [f'## {title}', '', md_table([key, 'datasets', 'subjects', 'hours'],
                                               [(k, v[0], v[1], round(v[2], 1)) for k, v in sorted(agg.items(), key=lambda kv: -kv[1][2])]), '']
    agg = collections.defaultdict(lambda: [0, 0, 0.0])
    for r in rows:
        for d in (r['device'] or '(unknown)').split('; '):
            a = agg[d]
            a[0] += 1
            a[1] += r['participants'] or 0
            a[2] += H(r)
    lines += ['## By device (a dataset can list several)', '', md_table(['device', 'datasets', 'subjects', 'hours'],
                                                                         [(k, v[0], v[1], round(v[2], 1)) for k, v in sorted(agg.items(), key=lambda kv: -kv[1][0])]), '']
    agg = collections.Counter()
    for r in rows:
        agg[r['format'].split(';')[0] if r['format'] else '(none)'] += 1
    lines += ['## By measured format family (first listed)', '', md_table(['format', 'datasets'], agg.most_common(15)), '']
    for key, title in (('redistribution', 'By redistribution terms'), ('licence', 'By licence'), ('access', 'By access'),
                       ('bids_compliant', 'BIDS-compliant'), ('recording_setting', 'By recording setting'), ('country', 'By country (first listed)')):
        agg = collections.Counter((str(r.get(key) or 'unknown').split('; ')[0]) for r in rows)
        lines += [f'## {title}', '', md_table([key, 'datasets'], agg.most_common(20)), '']
    comp = []
    for k in COLS:
        filled = sum(1 for r in rows if fmt(r.get(k)) not in ('', 'None'))
        comp.append((k, filled, f'{filled / max(1, len(rows)) * 100:.0f}%'))
    lines += ['## Column completeness (rows with a value; the rest read "unknown" in the table)', '',
              md_table(['column', 'rows filled', 'share'], comp), '']
    fl = [r for r in rows if r['flags']]
    lines += [f'## Flags ({len(fl)} rows)', '', md_table(['cid', 'hours', 'participants', 'flags'], [(r['cid'], r['hours'], r['participants'], r['flags']) for r in fl]), '']
    lines += ['## Largest datasets by hours', '', md_table(['cid', 'name', 'hours', 'hours_src', 'participants'],
                                                         [(r['cid'], r['name'][:40], r['hours'], r['hours_src'], r['participants']) for r in sorted(rows, key=lambda r: -H(r))[:20]]), '']
    open(os.path.join(out_dir, 'SUMMARY.md'), 'w').write('\n'.join(lines) + '\n')
    # QC
    ok_h = [q for q in qc if q['hours_diff_pct'] is not None]
    ok_s = [q for q in qc if q['subjects_diff_pct'] is not None]
    within_h = [q for q in ok_h if abs(q['hours_diff_pct']) <= 20]
    within_s = [q for q in ok_s if abs(q['subjects_diff_pct']) <= 20]
    ql = [f'# fNIRS census: QC against the gold table ({stamp})', '',
          f'- Gold datasets: {len(qc)}; matched to a census row: {sum(1 for q in qc if q["n_census_rows"])}',
          f'- Hours measured for {len(ok_h)} gold datasets; within 20% of the paper: {len(within_h)} '
          f'({len(within_h) / max(1, len(ok_h)) * 100:.0f}%); median |diff| {statistics.median([abs(q["hours_diff_pct"]) for q in ok_h]) if ok_h else "n/a"}%',
          f'- Subjects measured for {len(ok_s)} gold datasets; within 20%: {len(within_s)} ({len(within_s) / max(1, len(ok_s)) * 100:.0f}%)', '',
          '## Gaps > 20% (hours or subjects)', '',
          md_table(['gold', 'cids', 'h paper', 'h measured', 'diff %', 'subj paper', 'subj measured', 'diff %'],
                   [(q['gold_name'], q['cids'][:60], q['hours_paper'], q['hours_measured'], q['hours_diff_pct'], q['subjects_paper'], q['subjects_measured'], q['subjects_diff_pct'])
                    for q in sorted(qc, key=lambda q: -abs(q['hours_diff_pct'] or 0))
                    if (q['hours_diff_pct'] is not None and abs(q['hours_diff_pct']) > 20) or (q['subjects_diff_pct'] is not None and abs(q['subjects_diff_pct']) > 20)]), '',
          '## Gold datasets without a measured value', '',
          md_table(['gold', 'census rows', 'cids', 'hours src'], [(q['gold_name'], q['n_census_rows'], q['cids'][:60], q['measured_src'])
                                                                  for q in qc if q['hours_measured'] is None]), '']
    if VERIFIED_CLASSES:
        miss = [q for q in qc if not q['n_census_rows']]
        ql += ['## Gold datasets that are not VERIFIED_TS (class in the canonical verified.tsv)', '',
               md_table(['gold', 'classes (cid: class)'], [(q['gold_name'], '; '.join(f'{c}: {k}' for c, k in VERIFIED_CLASSES.get(q['gold_name'], [])) or 'not in candidates')
                                                           for q in miss]), '']
    inv = os.path.join(out_dir, 'QC-investigation.md')
    if os.path.exists(inv):
        ql += ['## Investigation notes', '', open(inv).read()]
    open(os.path.join(out_dir, 'QC.md'), 'w').write('\n'.join(ql) + '\n')
    with open(os.path.join(out_dir, 'qc_gold.tsv'), 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(qc[0].keys()) if qc else ['gold_name'], delimiter='\t')
        w.writeheader()
        for q in qc:
            w.writerow({k: fmt(v) for k, v in q.items()})


def cmd_build(argv):
    targets_p, measure_dir, out_dir = argv[:3]

    def opt(k):
        return argv[argv.index(k) + 1] if k in argv else None
    targets = [json.loads(ln) for ln in open(targets_p)]
    gold = load_gold(opt('--gold'))
    gold_map = load_gold_map(opt('--gold-map'))
    decisions = load_decisions(opt('--decisions'))
    cands = load_candidates(opt('--candidates'), {t['cid'] for t in targets})
    meta = load_meta(opt('--meta'))
    global M2
    M2 = load_meta(opt('--meta2'))
    if opt('--verified'):
        for r in csv.DictReader(open(opt('--verified')), delimiter='\t'):
            for x in (r.get('gold') or '').split(';'):
                x = x.strip()
                if x.startswith('gold:'):
                    VERIFIED_CLASSES.setdefault(x[5:], []).append((r['cid'], r['class'] + (f" (dup of {r['dup_of']})" if r.get('dup_of') else '')))
            if r.get('dup_of'):
                DUP_OF[C.norm_cid(r['dup_of'])].add(r['cid'])
    rows = build_rows(targets, measure_dir, gold, gold_map, decisions, cands, meta)
    rows.sort(key=lambda r: (r['category'] or 'zz', r['name']))
    write_table(rows, out_dir)
    qc = qc_gold(rows, gold)
    stamp = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())
    write_summary(rows, qc, out_dir, stamp, len(targets))
    meas = sum(1 for r in rows if r['hours_measured'] is not None)
    print(f'build: {len(rows)} rows, subjects {sum(r["participants"] or 0 for r in rows)}, hours {sum(r["hours"] or 0 for r in rows):.1f}, '
          f'measured-hours rows {meas} -> {out_dir}')
