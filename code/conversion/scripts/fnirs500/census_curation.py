#!/usr/bin/env python3
"""fNIRS census curation audit: position class + per-row curation gaps, score and fix list.

Inputs (all under R5/census, read-only): fnirs_datasets.csv (334 x 99), positions/rec/*.json (census_positions.py),
measure3/rec/*.json (census.py measure, for units), qc_gold.tsv / gold.tsv (gold QC).
Outputs: curation_gaps.csv (cid + curation columns), fnirs_datasets_curated.csv (joined copy), CURATION.md and
dashboard_data.json (public-safe: no local paths) for docs/fnirs-census/dashboard.

Usage: census_curation.py <census dir> [--out <dir>]
"""
import collections
import csv
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TOOL = re.compile(r'(?i)(^|[/!])(homer\d?|homer\d?_?src[^/]*|atlasviewer|toolbox(es)?|nirs-?kit[^/]*|nirs_kit|spm\d*|spm[-_]fnirs|'
                  r'eeglab|fieldtrip|brainstorm|mne|venv|site-packages|node_modules|packages|sample_?data|unittests?|examples?|'
                  r'demo|tutorial|eegtemplates|inputs)(/|$)|standard[-_ ]?10[-_ ]?5|standard_?1005|standard_?1020')
MNI_CS = re.compile(r'(?i)mni|icbm|colin|fsaverage|talairach|tal\b')
POS_CLASSES = ['a_mni', 'b_3d_subject', 'c_2d_layout', 'd_montage_name', 'e_none']
CLASS_LABEL = {'a_mni': '(a) MNI / template 3D', 'b_3d_subject': '(b) 3D positions, subject/unstated frame',
               'c_2d_layout': '(c) 2D layout only', 'd_montage_name': '(d) montage / 10-10 names only', 'e_none': '(e) none'}
TEN20 = re.compile(r'(?i)(10[-–/ ]?(?:20|10|5)[- ]?(?:system|positions?|international|eeg|montage|layout|electrode)|international 10[-–/ ]?20|'
                   r'(?:at|over|around|centred on|centered on|placed on|between) (?:fpz|fp1|fp2|fz|cz|pz|oz|c3|c4|f3|f4|f7|f8|t7|t8|t3|t4|p3|p4|o1|o2)\b)')
MNI_TXT = re.compile(r'(?i)\b(mni (?:space|coordinates?|template)|montreal neurological|talairach|nirs[_-]?spm|atlasviewer|nirsite|fold toolbox|'
                     r'spatial registration|probabilistic registration|brodmann area)')
DIG_TXT = re.compile(r'(?i)(polhemus|fastrak|patriot|digiti[sz](?:ed|er|ation|ing)|3d magnetic|structure sensor|photogrammetr|captrak|'
                     r'neuronavigat|brainsight|localite)')
MONT_TXT = re.compile(r'(?i)(nirscap|easycap|nirx (?:standard )?cap|standard cap|montage|probe (?:set|layout|arrangement|holder)|'
                      r'\b\d+ ?x ?\d+ (?:probe|array|holder|grid)|optode (?:layout|arrangement|array|holder|cap|placement)|'
                      r'channel (?:layout|arrangement|configuration|map))')


def num(x):
    try:
        return float(x)
    except Exception:  # noqa: BLE001
        return None


def known(v):
    return v is not None and str(v).strip() not in ('', 'unknown', 'none', 'nan', 'None')


def mni_like(ps):
    """3D optode summary that looks like an MNI/template head in mm (centred near x=0, scalp above the AC)."""
    if not ps or ps.get('eff_dim', 0) < 3:
        return False
    ext = ps.get('extent') or 0
    c = ps.get('center') or [999, 999, 999]
    for sc in (1.0, 10.0, 1000.0):
        e = ext * sc
        if 90 <= e <= 260 and abs(c[0] * sc) < 20 and -60 <= c[1] * sc <= 60 and 0 <= c[2] * sc <= 90:
            return True
    return False


def classify(prow, text):
    """-> dict(position_class, position_frame, position_evidence, mni_available, recovery_route, short_channels, units_scan)."""
    ev = collections.defaultdict(list)            # class -> [evidence strings]
    frame = {}
    short = []
    units = set()
    kinds = (prow or {}).get('kinds', {}) if prow else {}
    ex = (prow or {}).get('examples', {}) if prow else {}
    tool = prow.get('tool_paths', 0) if prow else 0

    def exname(k):
        xs = [x for x in (ex.get(k) or []) if not TOOL.search(x)]
        return os.path.basename(xs[0].split('!')[-1]) if xs else None

    for s in (prow or {}).get('samples', []):
        k, r, v = s['kind'], s.get('r') or {}, os.path.basename(s['v'].split('!')[-1])
        if TOOL.search(s['v']):
            continue                     # toolbox example/sample files are not this dataset's probe
        if not isinstance(r, dict) or r.get('error'):
            continue
        if k == 'snirf':
            cs = (r.get('coordinateSystem') or '') + ' ' + (r.get('coordinateSystemDescription') or '')
            p3 = next((r[k_] for k_ in ('sourcePos3D', 'sourcePos') if (r.get(k_) or {}).get('eff_dim', 0) >= 3), None)
            nland = len(r.get('landmarkLabels') or []) if r.get('landmarkLabels') else 0
            l1010 = r.get('landmarkLabels_1010', 0)
            fid = any(str(x).strip().lower() in ('nz', 'lpa', 'rpa', 'nasion', 'al', 'ar') for x in (r.get('landmarkLabels') or []))
            if p3:
                if MNI_CS.search(cs):
                    ev['a_mni'].append(f'SNIRF probe 3D, coordinateSystem={cs.strip()[:40]} ({v})')
                elif (r.get('landmarkLabels_n') or nland) >= 20 and l1010 >= 15 and mni_like(p3):
                    ev['a_mni'].append(f'SNIRF probe 3D on a template head ({r.get("landmarkLabels_n") or nland} 10-10/10-5 landmarks, MNI-like frame) ({v})')
                    frame['template'] = True
                else:
                    ev['b_3d_subject'].append(f'SNIRF sourcePos3D/detectorPos3D ({p3.get("n")} sources){" + Nz/LPA/RPA landmarks" if fid else ""}{" (MNI-like frame)" if mni_like(p3) else ""} ({v})')
                    if fid:
                        frame['fiducials'] = True
                    if mni_like(p3):
                        frame['mni_like'] = True
            elif (r.get('sourcePos2D') or {}).get('eff_dim', 0) >= 2 or (r.get('sourcePos') or {}).get('eff_dim', 0) == 2:
                ev['c_2d_layout'].append(f'SNIRF sourcePos2D only ({v})')
            for lk in ('sourceLabels', 'detectorLabels'):
                if r.get(lk + '_1010', 0) >= 2:
                    ev['d_montage_name'].append(f'SNIRF {lk} are 10-10 names ({v})')
            if r.get('short'):
                short.append(('snirf', r['short']))
            dt = r.get('data_types') or []
            lab = ' '.join(r.get('data_type_labels') or [])
            if 1 in dt:
                units.add('raw CW intensity (SNIRF dataType 1)')
            if 99999 in dt:
                if re.search(r'(?i)hbo|hbr|hbt', lab):
                    units.add('Hb concentration (SNIRF processed: ' + lab[:30] + ')')
                elif re.search(r'(?i)od', lab):
                    units.add('optical density (SNIRF dOD)')
                else:
                    units.add('processed (SNIRF 99999, label ' + (lab[:20] or 'missing') + ')')
            if any(301 <= x < 500 for x in dt):
                units.add('time-domain moments/histograms (SNIRF 3xx/4xx)')
        elif k in ('homer_nirs', 'homer_sd'):
            for kk in ('SrcPos', 'SrcPos3D'):
                ps = r.get(kk)
                if ps and ps.get('eff_dim', 0) >= 3:
                    ev['b_3d_subject'].append(f'Homer SD.{kk} 3D ({ps.get("n")} sources){" (MNI-like frame)" if mni_like(ps) else ""} ({v})')
                    if mni_like(ps):
                        frame['mni_like'] = True
                    break
                if ps and ps.get('eff_dim', 0) == 2:
                    ev['c_2d_layout'].append(f'Homer SD.SrcPos 2D (z=0) ({v})')
                    break
            if r.get('short'):
                short.append(('homer', r['short']))
            if k == 'homer_nirs' and 'd' in (r.get('vars') or []):
                units.add('raw CW intensity (Homer .nirs d)')
            if 'procResult' in (r.get('vars') or []) or 'dc' in (r.get('vars') or []):
                units.add('Hb concentration (Homer procResult/dc)')
        elif k == 'nirx_probeinfo':
            s3 = r.get('coords_s3') or r.get('coords_c3')
            if s3 and s3.get('eff_dim', 0) >= 3:
                ev['a_mni'].append(f'NIRx probeInfo coords_s3/d3/c3 (NIRSite/NIRStar template head, MNI) ({v})')
            elif r.get('coords_s2'):
                ev['c_2d_layout'].append(f'NIRx probeInfo 2D only ({v})')
            if r.get('labels_s_1010', 0) >= 2:
                ev['d_montage_name'].append(f'NIRx probeInfo labels are 10-10 names ({v})')
        elif k == 'bids_coordsystem':
            cs = r.get('NIRSCoordinateSystem') or ''
            if cs:
                frame['bids_cs'] = cs
        elif k in ('bids_optodes', 'bids_electrodes'):
            ps = r.get('pos')
            if ps and ps.get('eff_dim', 0) >= 3:
                frame['bids_optodes3d'] = (ps.get('n'), v)
            elif ps and ps.get('eff_dim', 0) == 2:
                ev['c_2d_layout'].append(f'BIDS optodes.tsv 2D ({v})')
            if r.get('names_1010', 0) >= 2:
                ev['d_montage_name'].append(f'BIDS optodes names are 10-10 positions ({v})')
        elif k == 'bids_nirs_json':
            if r.get('ShortChannelCount') not in (None, 'n/a', ''):
                short.append(('bids_json', {'n_short': r.get('ShortChannelCount')}))
            for kk in ('CapManufacturersModelName', 'NIRSPlacementScheme'):
                if known(r.get(kk)) and str(r.get(kk)).lower() not in ('n/a',):
                    ev['d_montage_name'].append(f'BIDS _nirs.json {kk}={str(r.get(kk))[:40]}')
        elif k == 'bids_channels':
            if 'short_true' in r:
                short.append(('bids_channels', {'n_short': r['short_true']}))
            u = [x for x in (r.get('units') or []) if x and x != 'n/a']
            if u:
                units.add('BIDS channels.tsv units: ' + ', '.join(u[:3]))
        elif k == 'nirx_hdr':
            if 'ShortBundles' in r or 'ShortDetIndex' in r:
                short.append(('nirx_hdr', {'ShortBundles': r.get('ShortBundles'), 'ShortDetIndex': r.get('ShortDetIndex')}))
        elif k == 'nirx_config':
            if r.get('shortbundles') or r.get('shortdetindex'):
                short.append(('nirx_config', r))
        elif k == 'digpts':
            if r.get('n_points', 0) >= 3 and (r.get('n_s', 0) + r.get('n_d', 0)) > 0:
                ev['b_3d_subject'].append(f'digpts.txt digitised points ({r.get("n_points")}){" with landmarks" if r.get("has_landmarks") else ""} ({v})')
                if r.get('has_landmarks'):
                    frame['fiducials'] = True
            elif r.get('has_landmarks'):
                frame['fiducials'] = True          # landmarks only (Nz/Iz/AR/AL/Cz): helps registration, no optodes
        elif k == 'coord_table':
            mname = re.search(r'(?i)mni|talairach', v) and not re.search(r'(?i)_events|bold|fmri', s['v'])
            if mname and (r.get('xyz_cols') or r.get('mni_word') or v.lower().endswith('.mat') or re.search(r'(?i)mni', r.get('head', '')[:300])
                          or re.match(r'(?is)\s*\S+\s*,\s*-?[\d.]+\s*,\s*-?[\d.]+\s*,\s*-?[\d.]+', r.get('head', ''))):
                ev['a_mni'].append(f'MNI coordinate table ({v})')
            elif r.get('xyz_cols'):
                ev['b_3d_subject'].append(f'x/y/z coordinate table, frame unstated ({v})')
        elif k in ('digitiser', 'digitiser_pos'):
            head = r.get('head', '')
            labs = re.findall(r'(?im)^\s*(?:fid\s+)?([A-Za-z]{1,4}\d{0,2}h?)\s', head)
            from census_positions import LABEL_1010
            if sum(1 for x in labs if LABEL_1010.match(x)) >= 3 and not re.search(r'3DHeadShape|ETG', head):
                ev['d_montage_name'].append(f'cap file with 10-10/10-5 names on a template sphere/head ({v})')
            else:
                ev['b_3d_subject'].append(f'digitiser file{" (Hitachi ETG 3D head shape)" if "3DHeadShape" in head else ""} ({v})')

    # BIDS optodes with their coordsystem
    if 'bids_optodes3d' in frame:
        n_, v_ = frame['bids_optodes3d']
        cs = frame.get('bids_cs', '')
        if MNI_CS.search(cs):
            ev['a_mni'].append(f'BIDS optodes.tsv 3D + coordsystem {cs} ({v_})')
        else:
            ev['b_3d_subject'].append(f'BIDS optodes.tsv 3D, coordsystem {cs or "unstated"} ({v_})')
    # name-only evidence (not opened or not parseable)
    if exname('nirx_probeinfo') and not any('probeInfo' in e for e in ev['a_mni'] + ev['c_2d_layout']):
        ev['a_mni'].append(f'NIRx probeInfo file present ({exname("nirx_probeinfo")}, not opened)')
    if exname('nirx_tpl') and not ev['c_2d_layout'] and (kinds.get('nirx_hdr') or kinds.get('nirx_config') or exname('nirx_tpl').upper().startswith('NIRS')):
        ev['c_2d_layout'].append(f'NIRx .tpl topo layout ({exname("nirx_tpl")})')
    if exname('layout_image'):
        ev['c_2d_layout'].append(f'montage/probe image ({exname("layout_image")})')
    if exname('atlasviewer'):
        ev['b_3d_subject'].append(f'AtlasViewer/registration files ({exname("atlasviewer")})')
    if kinds.get('artinis_tri') and not ev['c_2d_layout']:
        pass
    # text
    tx = text or ''
    if TEN20.search(tx):
        ev['d_montage_name'].append('text: 10-20/10-10 placement stated (' + TEN20.search(tx).group(0)[:40] + ')')
    if MONT_TXT.search(tx):
        ev['d_montage_name'].append('text: montage/cap named (' + MONT_TXT.search(tx).group(0)[:40] + ')')
    stated_mni = bool(MNI_TXT.search(tx))
    stated_dig = bool(DIG_TXT.search(tx))

    cls = next((c for c in POS_CLASSES[:-1] if ev[c]), 'e_none')
    evidence = ev[cls][:3] if cls != 'e_none' else []
    if cls == 'a_mni':
        mni = 'yes (template)' if any('template' in e or 'probeInfo' in e for e in evidence) and not any('coordsystem MNI' in e or 'coordinateSystem=' in e or 'MNI coordinate table' in e for e in evidence) else 'yes'
        route = ('none needed; NIRx probeInfo 3D is the NIRStar/NIRSite template head (MNI-like): read with MNE read_raw_nirx '
                 '(positions in fsaverage/MNI) or convert coords_c3 for channel centres' if 'probeInfo' in evidence[0]
                 else 'none needed; use the stated MNI/template coordinates')
    elif cls == 'b_3d_subject':
        if frame.get('fiducials'):
            mni = 'derivable (3D + fiducials)'
            route = ('register the 3D optodes to MNI: AtlasViewer "register probe to atlas" or MNE coregistration to fsaverage '
                     'using Nz/LPA/RPA (or Cz/Iz) landmarks')
        elif frame.get('mni_like'):
            mni = 'probably (MNI-like frame, unstated)'
            route = 'confirm the frame with the authors/paper; coordinates already look MNI-like (mm, centred on the head)'
        else:
            mni = 'derivable (needs fiducials)'
            route = ('3D positions without landmarks: get Nz/LPA/RPA (or the digitiser session) from the authors, or fit the '
                     'cloud to a 10-5 template head (rigid + scale) before projecting to MNI')
    elif cls == 'c_2d_layout':
        mni = 'derivable (layout -> 10-10 -> template)'
        route = ('identify the cap positions from the 2D layout / montage image (NIRx .tpl names the optode grid), assign 10-10 '
                 'labels, then use the standard_1005 template on fsaverage (MNE) or NIRSite to get MNI coordinates')
    elif cls == 'd_montage_name':
        mni = 'derivable (10-10 names -> template)'
        route = ('map the named 10-10/10-5 positions (or the named cap montage) to MNI with the standard_1005 template '
                 '(MNE make_standard_montage) or the vendor montage file (NIRSite/OxySoft)')
    else:
        mni = 'no'
        route = ('no position information in the files or text: recover from the paper (montage figure / methods -> 10-10 '
                 'positions -> template MNI) or ask the authors for the probe/SD file')
    if stated_mni and cls not in ('a_mni',):
        route += '; the text states MNI/registration results, so the paper likely has a channel-MNI table'
    if stated_dig and cls not in ('a_mni', 'b_3d_subject'):
        route += '; the text says positions were digitised: ask for the digitiser files'

    # short channels
    sc = 'unknown'
    sc_ev = ''
    for src, s in short:
        if src in ('snirf', 'homer') and s.get('n_short_lt15mm') is not None:
            sc = 'yes' if s['n_short_lt15mm'] > 0 else 'no'
            sc_ev = f'{src} distances: {s["n_short_lt15mm"]}/{s["n_pairs"]} pairs < 15 mm (median {s["median_mm"]} mm, unit {s.get("unit")})'
            break
        if src in ('bids_json', 'bids_channels') and s.get('n_short') not in (None, 'n/a'):
            try:
                n_ = int(float(s['n_short']))
                sc = 'yes' if n_ > 0 else 'no'
                sc_ev = f'BIDS {src}: {n_} short channels'
                break
            except Exception:  # noqa: BLE001
                pass
        if src in ('nirx_hdr', 'nirx_config'):
            sb = str(s.get('ShortBundles') or s.get('shortbundles') or '').strip()
            sd = str(s.get('ShortDetIndex') or s.get('shortdetindex') or '').strip()
            if sb and sb not in ('0', '""'):
                sc = 'yes'
                sc_ev = f'NIRx header ShortBundles={sb[:10]} ShortDetIndex={sd[:20]}'
                break
            if sb == '0':
                sc, sc_ev = 'no', 'NIRx header ShortBundles=0'
    return {'position_class': cls, 'position_label': CLASS_LABEL[cls], 'position_evidence': ' | '.join(evidence) or 'none found',
            'position_other_evidence': ' | '.join(e for c in POS_CLASSES[:-1] if c != cls for e in ev[c][:1])[:400] or 'none',
            'mni_available': mni, 'recovery_route': route, 'text_states_mni': 'yes' if stated_mni else 'no',
            'text_states_digitised': 'yes' if stated_dig else 'no', 'short_channels': sc, 'short_channels_evidence': sc_ev or 'none',
            'units_scan': sorted(units), 'tool_paths': tool}


def units_from_measure(m):
    out = set()
    if not m:
        return out
    fam = collections.Counter(r.get('format') for r in m.get('recordings', []))
    for r in m.get('recordings', [])[:400]:
        f = r.get('format') or ''
        dt = r.get('data_types') or []
        if f == 'snirf':
            if 1 in dt:
                out.add('raw CW intensity (SNIRF dataType 1)')
            if 99999 in dt:
                out.add('processed (SNIRF 99999)')
            if any(301 <= x < 500 for x in (dt or [])):
                out.add('time-domain moments/histograms (SNIRF 3xx/4xx)')
        elif f == 'nirs':
            out.add('raw CW intensity (Homer .nirs d)')
        elif f == 'nirx':
            out.add('raw CW intensity (NIRx .wl1/.wl2)')
        elif f == 'artinis':
            out.add('raw (Artinis OxySoft .oxy)')
        elif f.startswith('generic'):
            s = (str(r.get('why')) + ' ' + str(r.get('path'))).lower()
            if re.search(r'oxy|deoxy|hbo|hbr|hhb|o2hb|hb\b|hba_probe|conc', s):
                out.add('Hb concentration (table names/headers)')
            elif re.search(r'\bod\b|optical density|_od[_.]', s):
                out.add('optical density (table names)')
            elif 'omm' in f:
                out.add('vendor binary (Shimadzu .omm)')
    if not out and fam:
        out.add('unknown')
    return out


GAP_DEFS = [
    # key, label, test(row, cur) -> True when the gap exists, fix text
    ('position', 'positions not in MNI', None, None),
    ('subjects', 'unknown subjects', lambda r, c: not known(r['participants']),
     'count subjects from file names/participants.tsv or the paper; record participants_src'),
    ('hours', 'unknown hours', lambda r, c: not known(r['hours']),
     'open the vendor files (or the archive) and sum recording durations; else take the paper value'),
    ('licence', 'missing/unclear licence', lambda r, c: r['licence'] in ('unknown', 'custom') or r['redistribution'] in ('none stated', 'custom'),
     'read the repository terms; ask the depositor for an SPDX licence (CC-BY-4.0/CC0) before any redistribution'),
    ('redistribution', 'restricted redistribution (NC/ND/login)', lambda r, c: r['redistribution'] in ('non-commercial', 'no-derivatives') or r['access'] in ('login', 'restricted'),
     'keep as link-only or ask for permission to mirror'),
    ('events', 'no events/annotations', lambda r, c: r['events_available'] != 'yes',
     'look for stim/marker channels, .evt/.tri/events.tsv or behavioural logs; else derive from the paper protocol'),
    ('tasks', 'no task labels', lambda r, c: not known(r['tasks']),
     'name tasks from the BIDS task entity, file names or the paper methods'),
    ('fs', 'unknown sampling rate', lambda r, c: not known(r['fs']), 'read fs from the header/time vector or the paper'),
    ('wavelengths', 'unknown wavelengths', lambda r, c: not known(r['wavelengths']),
     'read from probe/SD.Lambda/.hdr or the device spec (e.g. NIRx 760/850 nm)'),
    ('bids', 'not BIDS', lambda r, c: r['bids_compliant'] != 'yes', 'convert to BIDS-NIRS (mne-bids / snirf2bids) with optodes.tsv + coordsystem.json'),
    ('paper', 'no paper DOI', lambda r, c: not known(r['paper_doi']), 'find the paper via OpenAlex/Google Scholar (title, authors) or ask the depositor'),
    ('age', 'no age', lambda r, c: not (known(r['age_range']) or known(r['age_mean']) or known(r['age_group'])),
     'take age range/mean from participants.tsv or the paper'),
    ('sex', 'no sex split', lambda r, c: not known(r['sex_split']), 'take the sex split from participants.tsv or the paper'),
    ('duplicate', 'duplicate/mirror unresolved', lambda r, c: str(r['hours_src']).startswith('content duplicate') or 'content copy' in r['mirrors'],
     'pick the canonical deposit (BIDS / largest / DOI) and mark the other as mirror'),
    ('short', 'short-channel presence unknown', lambda r, c: c['short_channels'] == 'unknown',
     'check the probe for 8 mm detectors (NIRx ShortBundles, SD distance < 15 mm) or the paper'),
    ('units', 'units unknown', lambda r, c: c['units'] == 'unknown', 'state raw intensity / OD / Hb; check table headers and the paper'),
    ('quality', 'data-quality flag', lambda r, c: r['flags'] not in ('none', ''), 'resolve the flag (see flags column)'),
]


def main(argv):
    cen = argv[0]
    out = argv[argv.index('--out') + 1] if '--out' in argv else cen
    rows = list(csv.DictReader(open(os.path.join(cen, 'fnirs_datasets.csv'), newline='')))
    import open_containers as oc
    pos, meas = {}, {}
    for r in rows:
        f = os.path.join(cen, 'positions', 'rec', oc.safe_cid(r['cid']) + '.json')
        if os.path.exists(f):
            pos[r['cid']] = json.load(open(f))
        f = os.path.join(cen, 'measure3', 'rec', oc.safe_cid(r['cid']) + '.json')
        if os.path.exists(f):
            try:
                meas[r['cid']] = json.load(open(f))
            except Exception:  # noqa: BLE001
                pass
    cur_rows = []
    for r in rows:
        p = pos.get(r['cid'])
        texts = ' '.join([r.get('dataset_title', ''), r.get('description_short', ''), r.get('paper_title', ''), r.get('notes', '')])
        if p:
            texts += ' ' + ' '.join((p.get('texts') or {}).values())
        c = classify(p, texts)
        u = set(c.pop('units_scan')) | units_from_measure(meas.get(r['cid']))
        u.discard('unknown')
        c['units'] = '; '.join(sorted(u)) if u else 'unknown'
        c['position_scan_state'] = (p or {}).get('state', 'not scanned')
        if c['position_scan_state'] == 'not_downloaded':
            c['position_evidence'] = (c['position_evidence'] + ' (not downloaded: text only)') if c['position_class'] != 'e_none' else 'not downloaded: no files to inspect'
        gaps, fixes = [], []
        pts = {'a_mni': 3, 'b_3d_subject': 2, 'c_2d_layout': 1, 'd_montage_name': 1, 'e_none': 0}[c['position_class']]
        if c['position_class'] != 'a_mni':
            gaps.append('position:' + c['position_class'])
            fixes.append('positions -> MNI: ' + c['recovery_route'].split(';')[0])
        score_num, score_den = pts, 3
        for key, lab, test, fix in GAP_DEFS[1:]:
            g = test(r, c)
            if key != 'redistribution':
                score_den += 1
                score_num += 0 if g else 1
            if g:
                gaps.append(key)
                if key not in ('redistribution',):
                    fixes.append(f'{lab}: {fix}')
        c['curation_gaps'] = '; '.join(gaps) or 'none'
        c['n_gaps'] = len(gaps)
        c['curation_score'] = round(100 * score_num / score_den)
        c['fix_list'] = ' || '.join(fixes) or 'none'
        c['cid'] = r['cid']
        cur_rows.append(c)
    # priority: largest (hours, then subjects) non-duplicate rows first; gold rows (used in the paper) get a boost
    def size_key(i):
        r = rows[i]
        h = num(r['hours']) or num(r['hours_measured']) or 0
        s = num(r['participants']) or 0
        dup = str(r['hours_src']).startswith(('content duplicate', 'counted on gold'))
        return (dup, -(h + (20 if r['gold_match'] == 'yes' else 0)), -s)
    order = sorted(range(len(rows)), key=size_key)
    for rank, i in enumerate(order, 1):
        cur_rows[i]['priority_rank'] = rank
    cols = ['cid', 'priority_rank', 'curation_score', 'n_gaps', 'position_class', 'position_label', 'position_evidence',
            'position_other_evidence', 'mni_available', 'recovery_route', 'text_states_mni', 'text_states_digitised',
            'short_channels', 'short_channels_evidence', 'units', 'position_scan_state', 'curation_gaps', 'fix_list']
    with open(os.path.join(out, 'curation_gaps.csv'), 'w', newline='') as f:
        w = csv.DictWriter(f, cols, extrasaction='ignore')
        w.writeheader()
        for c in cur_rows:
            w.writerow(c)
    with open(os.path.join(out, 'fnirs_datasets_curated.csv'), 'w', newline='') as f:
        allc = list(rows[0].keys()) + [c for c in cols if c != 'cid']
        w = csv.DictWriter(f, allc, extrasaction='ignore')
        w.writeheader()
        for r, c in zip(rows, cur_rows):
            w.writerow({**r, **c})
    # summary markdown
    pc = collections.Counter(c['position_class'] for c in cur_rows)
    gc = collections.Counter(g.split(':')[0] for c in cur_rows for g in c['curation_gaps'].split('; ') if g != 'none')
    hours_by_pc = collections.Counter()
    for r, c in zip(rows, cur_rows):
        if not str(r['hours_src']).startswith(('content duplicate', 'counted on gold')):
            hours_by_pc[c['position_class']] += num(r['hours']) or 0
    L = ['# fNIRS census: curation gap audit', '',
         f'Rows: {len(rows)}; position scan: ' + ', '.join(f'{k} {v}' for k, v in collections.Counter(c["position_scan_state"] for c in cur_rows).items()), '',
         '## Position class', '', '| class | rows | hours (unique rows) |', '|---|---|---|']
    for k in POS_CLASSES:
        L.append(f'| {CLASS_LABEL[k]} | {pc[k]} | {hours_by_pc[k]:.1f} |')
    L += ['', '## Gaps (rows affected)', '', '| gap | rows |', '|---|---|']
    labels = {k: lab for k, lab, _, _ in GAP_DEFS}
    for k, n in gc.most_common():
        L.append(f'| {labels.get(k, k)} | {n} |')
    L += ['', '## Priority list (top 40: largest first)', '', '| # | cid | hours | subj | score | position | gaps |', '|---|---|---|---|---|---|---|']
    for i in order[:40]:
        r, c = rows[i], cur_rows[i]
        L.append(f'| {c["priority_rank"]} | {r["cid"]} | {r["hours"]} | {r["participants"]} | {c["curation_score"]} | {c["position_class"]} | {c["curation_gaps"]} |')
    L += ['', f'Score: position counts 3 points (a=3, b=2, c/d=1, e=0) plus 1 point for each of {len(GAP_DEFS) - 2} other checks '
          '(restricted redistribution is listed but not scored); 100 = nothing to fix.']
    open(os.path.join(out, 'CURATION.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L[:30]))


if __name__ == '__main__':
    main(sys.argv[1:])
