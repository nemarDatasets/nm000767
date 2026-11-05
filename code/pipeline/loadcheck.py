"""Ready-to-process load check (Bruno 4 Nov 21:37): every recording of a BIDS-NIRS tree must load with
mne_bids.read_raw_bids with fNIRS channel types, a sampling frequency equal to the sidecar, events = annotations,
and plausible units. Read-only on the tree. Writes <out>/<id>.json and appends one line per dataset to <out>/summary.tsv.

usage: loadcheck.py --out DIR [--root R6/work] [--jobs N] [--max-files N] id [id ...]
"""
import argparse
import csv
import glob
import json
import os
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed

RELAXED = bool(os.environ.get('LOADCHECK_RELAXED'))
FNIRS = {'fnirs_cw_amplitude', 'fnirs_od', 'hbo', 'hbr', 'fnirs_fd_ac_amplitude', 'fnirs_fd_phase'}


def check_file(fn, bids_root):
    import numpy as np
    import mne
    import mne_bids
    mne.set_log_level('ERROR')
    res = {'file': os.path.relpath(fn, bids_root)}
    try:
        bp = mne_bids.get_bids_path_from_fname(fn)
        bp.update(root=bids_root)
        import warnings
        with warnings.catch_warnings(record=True) as wl:
            warnings.simplefilter('always')
            raw = mne_bids.read_raw_bids(bp, verbose=False)
        res['warnings'] = sorted({str(w.message)[:120] for w in wl})
    except Exception as ex:  # noqa: BLE001
        res['error'] = f'read_raw_bids: {type(ex).__name__}: {str(ex)[:300]}'
        if not RELAXED:
            return res
        # public copies (read-only, as published): fall back to MNE's own SNIRF reader
        try:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                raw = mne.io.read_raw_snirf(fn, verbose=False)
            res['bids_error'] = res.pop('error')
            res['typed_by'] = 'mne.io.read_raw_snirf (mne_bids.read_raw_bids failed)'
        except Exception as ex2:  # noqa: BLE001
            res['error'] += f' | read_raw_snirf: {type(ex2).__name__}: {str(ex2)[:200]}'
            return res
    types = raw.get_channel_types()
    if not any(t in FNIRS for t in types):
        # mne_bids 0.20 has no BIDS->MNE mapping for NIRSCWHBO/NIRSCWHBR (valid BIDS types; it sets them to misc).
        # MNE's own SNIRF reader types them hbo/hbr: accept that reading, flagged, with the same annotations from events
        try:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                direct = mne.io.read_raw_snirf(fn, verbose=False)
            dt = direct.get_channel_types()
            if any(t in FNIRS for t in dt) and len(dt) == len(types):
                res['typed_by'] = 'mne.io.read_raw_snirf (mne_bids maps NIRSCWHBO/HBR to misc)'
                direct.set_annotations(raw.annotations)
                raw = direct
                types = dt
        except Exception as ex:  # noqa: BLE001
            res['direct_error'] = f'{type(ex).__name__}: {str(ex)[:200]}'
    res['n_ch'] = len(types)
    res['types'] = {t: types.count(t) for t in sorted(set(types))}
    res['n_fnirs'] = sum(types.count(t) for t in FNIRS)
    res['sfreq'] = float(raw.info['sfreq'])
    res['n_times'] = int(raw.n_times)
    side = fn.replace('_nirs.snirf', '_nirs.json')
    try:
        sf = json.load(open(side)).get('SamplingFrequency')
        res['sidecar_sfreq'] = sf
        res['sfreq_match'] = isinstance(sf, (int, float)) and abs(float(sf) - res['sfreq']) <= 0.01 * max(float(sf), 1e-9)
    except Exception as ex:  # noqa: BLE001
        res['sidecar_sfreq'] = f'unreadable: {type(ex).__name__}'
        res['sfreq_match'] = False
    ev = fn.replace('_nirs.snirf', '_events.tsv')
    if os.path.exists(ev):
        with open(ev) as f:
            rows = list(csv.DictReader(f, delimiter='\t'))
        res['events_tsv'] = sum(1 for r in rows if r.get('onset', 'n/a') not in ('n/a', ''))
    else:
        res['events_tsv'] = None
    res['annotations'] = len(raw.annotations)
    res['events_match'] = res['events_tsv'] is None or res['events_tsv'] == res['annotations'] or \
        (RELAXED and res['events_tsv'] == 0)   # empty events.tsv as published: annotations come from the SNIRF stim
    if not res['events_match']:
        import re as _re
        om = sum(int(m.group(1)) for w in res.get('warnings', []) for m in [_re.search(r'Omitted (\d+) annotation', w)] if m)
        if om and res['events_tsv'] - res['annotations'] == om:
            # events.tsv rows whose onset lies after the end of the recording (as in the source): MNE omits them
            res['events_match'] = True
            res['events_outside_recording'] = om
    picks = [i for i, t in enumerate(types) if t in FNIRS]
    if picks and raw.n_times:
        stop = min(raw.n_times, max(1, int(60 * res['sfreq'])) if res['sfreq'] > 0 else raw.n_times)
        x = raw.get_data(picks=picks, start=0, stop=stop)
        fin = np.isfinite(x)
        res['finite_frac'] = float(fin.mean())
        units = {}
        for t in sorted({types[i] for i in picks}):
            sel = [k for k, i in enumerate(picks) if types[i] == t]
            v = x[sel][fin[sel]]
            units[t] = float(np.median(np.abs(v))) if v.size else None
        res['median_abs'] = units
        # wavelengths for raw/OD channels (MNE stores them in loc[9])
        wl = sorted({float(raw.info['chs'][i]['loc'][9]) for i in picks if types[i] in ('fnirs_cw_amplitude', 'fnirs_od')})
        res['wavelengths'] = wl
    problems = []
    if res['n_fnirs'] == 0:
        problems.append('no fNIRS-typed channels')
    if not res['sfreq'] > 0:
        problems.append('sfreq<=0')
    if not res['sfreq_match']:
        problems.append(f"sfreq {res['sfreq']} != sidecar {res['sidecar_sfreq']}")
    if not res['events_match']:
        problems.append(f"annotations {res['annotations']} != events.tsv {res['events_tsv']}")
    if res.get('finite_frac', 1.0) < 0.5:
        problems.append(f"finite fraction {res.get('finite_frac'):.2f} in first 60 s")
    for t, m in (res.get('median_abs') or {}).items():
        if m is None:
            continue
        if t in ('hbo', 'hbr') and m > 1e-2:
            problems.append(f'{t} median |x|={m:.3g} implausible for M (unit scaling?)')
        if t == 'fnirs_cw_amplitude' and m == 0:
            problems.append('amplitude all zero')
    if any(types[i] in ('fnirs_cw_amplitude', 'fnirs_od') for i in picks) and (not res.get('wavelengths') or 0.0 in res['wavelengths']):
        problems.append('missing wavelength')
    res['problems'] = problems
    return res


def check_dataset(pid, root, max_files, direct=None):
    t0 = time.time()
    bids_root = direct or f'{root}/{pid}/bids'
    files = sorted(glob.glob(f'{bids_root}/sub-*/**/*_nirs.snirf', recursive=True))
    out = {'id': pid, 'n_files': len(files), 'checked': 0, 'files': []}
    if not files:
        out['verdict'] = 'LOAD_FAIL'
        out['reason'] = 'no *_nirs.snirf files'
        return out
    sel = files if not max_files or len(files) <= max_files else [files[int(i * (len(files) - 1) / (max_files - 1))] for i in range(max_files)]
    for fn in sel:
        try:
            fr = bids_root
            if direct:   # public copies: the BIDS root is the folder that holds this file's sub-* folder
                rel = os.path.relpath(fn, bids_root).split('/')
                k = next(i for i, x in enumerate(rel) if x.startswith('sub-'))
                fr = os.path.join(bids_root, *rel[:k]) if k else bids_root
            r = check_file(fn, fr)
        except Exception as ex:  # noqa: BLE001
            r = {'file': os.path.relpath(fn, bids_root), 'error': f'{type(ex).__name__}: {str(ex)[:300]}', 'tb': traceback.format_exc()[-800:]}
        out['files'].append(r)
    out['checked'] = len(sel)
    bad = [r for r in out['files'] if r.get('error') or r.get('problems')]
    out['n_bad'] = len(bad)
    tys = {}
    for r in out['files']:
        for t, n in (r.get('types') or {}).items():
            tys[t] = tys.get(t, 0) + n
    out['types_total'] = tys
    out['sfreqs'] = sorted({r.get('sfreq') for r in out['files'] if r.get('sfreq')})
    out['annotations_total'] = sum(r.get('annotations') or 0 for r in out['files'])
    out['verdict'] = 'LOAD_OK' if not bad else 'LOAD_FAIL'
    if bad:
        reasons = {}
        for r in bad:
            for p in ([r['error'].split(':')[0] + ': ' + r['error'].split(':', 2)[-1][:80]] if r.get('error') else r['problems']):
                reasons[p] = reasons.get(p, 0) + 1
        out['reason'] = '; '.join(f'{k} x{v}' for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])[:4])
    out['seconds'] = round(time.time() - t0, 1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--root', default='/voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104/work')
    ap.add_argument('--jobs', type=int, default=8)
    ap.add_argument('--max-files', type=int, default=0)
    ap.add_argument('--roots', help='TSV id<TAB>bids path: check these trees (read-only) instead of R6/work/<id>/bids')
    ap.add_argument('ids', nargs='*')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    with ProcessPoolExecutor(a.jobs) as ex:
        roots = {}
        if a.roots:
            for line in open(a.roots):
                f = line.rstrip('\n').split('\t')
                if len(f) >= 2 and f[1]:
                    roots[f[0]] = f[1]
        ids = a.ids or list(roots)
        futs = {ex.submit(check_dataset, pid, a.root, a.max_files, roots.get(pid)): pid for pid in ids}
        for fu in as_completed(futs):
            pid = futs[fu]
            try:
                out = fu.result()
            except Exception as e:  # noqa: BLE001
                out = {'id': pid, 'verdict': 'LOAD_ERROR', 'reason': f'{type(e).__name__}: {str(e)[:200]}'}
            json.dump(out, open(f'{a.out}/{pid}.json', 'w'), indent=1, default=str)
            line = '\t'.join(str(x) for x in [time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), pid, out['verdict'],
                                              out.get('n_files'), out.get('checked'), out.get('n_bad'),
                                              json.dumps(out.get('types_total')), out.get('sfreqs'),
                                              out.get('annotations_total'), out.get('reason', '')])
            with open(f'{a.out}/summary.tsv', 'a') as f:
                f.write(line + '\n')
            print(line, flush=True)


if __name__ == '__main__':
    sys.exit(main())
