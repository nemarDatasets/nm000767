"""Unit and channel-distribution QC of a BIDS-NIRS tree (enrich lane, Bruno 5 Nov 2026 10:52 UTC).

Read-only on the tree. For every *_nirs.snirf recording it reads the SNIRF file (h5py), its channels.tsv, nirs.json and
events.tsv and checks:

units    raw CW intensity (positive, dynamic range), optical density (centred near 0, unitless), HbO/HbR/HbT (molar scale:
         the signal size implied by the declared unit must be physiologically plausible; 1e3 / 1e6 scaling errors are
         flagged with the unit that would fit), sampling rate vs the SNIRF time vector, event onsets inside the recording
         and in seconds (ms / samples suspected when onsets only fit after /1000 or /sfreq).
channels per-recording channel / source / detector / S-D pair / wavelength / type / short-channel counts, layout signature,
         per-channel signal statistics (mean, sd, % flat, % NaN, % saturated, cardiac-band power fraction 0.8-1.8 Hz,
         scalp-coupling index for wavelength pairs), outlier recordings / subjects (robust z) and layout variation.

Never prints or stores signal values beyond summary statistics; never stores participant-identifying text.
usage: python -m fnirs_bids.qc --tree T --id ID --out DIR [--jobs N] [--max-files N] [--plots]
Writes DIR/units.json, DIR/channels.json, DIR/recordings.tsv and (with --plots) DIR/*.png.
"""
from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor

QC_VERSION = 'qc-1'
# plausible size of a haemodynamic signal (per-channel SD, in micromolar). Task + physiological HbO/HbR fluctuations
# are ~0.05-5 uM; absolute (baseline-included) concentrations ~10-100 uM. A per-channel SD between 0.005 and 50 uM
# is accepted; outside, the scale (M / mM / uM / nM) that brings the SD to ~0.5 uM is suggested.
HB_SD_UM_RANGE = (0.005, 50.0)
UNIT_TO_UM = {'m': 1e6, 'mol/l': 1e6, 'mm': 1e3, 'mmol/l': 1e3, 'um': 1.0, 'µm': 1.0, 'μm': 1.0, 'umol/l': 1.0,
              'µmol/l': 1.0, 'nm': 1e-3, 'nmol/l': 1e-3,
              # Hitachi / Shimadzu pathlength-weighted units (concentration x mm, cm)
              'mm*mm': 1e3, 'mm·mm': 1e3, 'mmol/l*mm': 1e3, 'mm mm': 1e3, 'mmmm': 1e3, 'mm*cm': 1e4, 'mmcm': 1e4,
              'um*mm': 1.0, 'µm*mm': 1.0, 'um*cm': 10.0}
CARDIAC = (0.8, 1.8)
SHORT_MM = 15.0


def norm_unit(u):
    if u is None:
        return None
    u = str(u).strip().lower().replace(' ', '').replace('\u00b7', '*').replace('.', '*')
    if u in ('', 'n/a', 'na', 'none', 'unknown', 'au', 'a*u*', 'arbitrary', 'v', 'volt'):
        return None if u in ('', 'n/a', 'na', 'none', 'unknown') else u
    return u


def unit_scale_um(u):
    u = norm_unit(u)
    if u is None:
        return None
    if u in UNIT_TO_UM:
        return UNIT_TO_UM[u]
    u2 = u.replace('mol/l', 'm').replace('micromolar', 'um').replace('millimolar', 'mm').replace('molar', 'm')
    return UNIT_TO_UM.get(u2)


def suggest_unit(sd_values_in_native):
    """native-unit SD -> (unit name, factor to uM) that brings the SD closest to 0.5 uM (log scale)."""
    best = None
    for name, f in (('M', 1e6), ('mM', 1e3), ('uM', 1.0), ('nM', 1e-3)):
        d = abs(math.log10(max(sd_values_in_native * f, 1e-30)) - math.log10(0.5))
        if best is None or d < best[0]:
            best = (d, name, f)
    return best[1], best[2]


def read_tsv(path):
    try:
        with open(path, newline='') as fh:
            return list(csv.DictReader(fh, delimiter='\t'))
    except (OSError, UnicodeDecodeError, csv.Error):
        return None


def sidecar(fn, suffix, ext):
    base = fn[: -len('_nirs.snirf')]
    p = base + f'_{suffix}{ext}'
    if os.path.exists(p):
        return p
    # inheritance: drop the run / acq entities
    d = os.path.dirname(fn)
    ents = os.path.basename(base).split('_')
    for k in range(len(ents) - 1, 0, -1):
        cand = os.path.join(d, '_'.join(ents[:k]) + f'_{suffix}{ext}')
        if os.path.exists(cand):
            return cand
    return None


def _s(v):
    import numpy as np
    if isinstance(v, bytes):
        return v.decode('utf-8', 'replace')
    if isinstance(v, np.ndarray):
        v = v.ravel()
        if v.size == 0:
            return ''
        v = v[0]
        return v.decode('utf-8', 'replace') if isinstance(v, bytes) else str(v)
    return str(v)


def _num(v):
    import numpy as np
    a = np.asarray(v).ravel()
    return float(a[0]) if a.size else None


def channel_kind(dtype, label):
    lab = (label or '').strip().lower()
    if dtype == 1:
        return 'raw'
    if dtype in (101, 102):
        return 'fd_ac' if dtype == 101 else 'fd_phase'
    if dtype in (301, 302, 401, 402, 403, 404, 410):
        return 'other_raw'
    if dtype == 99999 or dtype is None:
        if lab in ('dod', 'od'):
            return 'od'
        if lab in ('hbo', 'hbo2', 'oxyhb'):
            return 'hbo'
        if lab in ('hbr', 'hhb', 'hb', 'deoxyhb'):
            return 'hbr'
        if lab in ('hbt', 'thb'):
            return 'hbt'
        return 'processed_' + (lab or 'unlabelled')
    return f'dtype_{dtype}'


def welch_fraction(x, fs, band, total=(0.01, None)):
    import numpy as np
    from scipy.signal import welch
    n = len(x)
    if n < 64 or fs <= 2 * band[1]:
        return None
    nper = int(min(n, max(256, fs * 30)))
    f, p = welch(x - np.mean(x), fs=fs, nperseg=nper)
    hi = total[1] or min(fs / 2, 5.0)
    tot = p[(f >= total[0]) & (f <= hi)].sum()
    if tot <= 0:
        return None
    return float(p[(f >= band[0]) & (f <= band[1])].sum() / tot)


def sci_pair(x1, x2, fs):
    import numpy as np
    from scipy.signal import butter, sosfiltfilt
    if fs <= 3.2 or len(x1) < fs * 10:
        return None
    sos = butter(3, [0.7, 1.5], btype='band', fs=fs, output='sos')
    a = sosfiltfilt(sos, x1 - x1.mean())
    b = sosfiltfilt(sos, x2 - x2.mean())
    sa, sb = a.std(), b.std()
    if sa == 0 or sb == 0:
        return None
    return float(np.mean((a - a.mean()) * (b - b.mean())) / (sa * sb))


def check_recording(fn, root, max_samples=400000):
    import numpy as np
    import h5py
    rel = os.path.relpath(fn, root)
    m = re.search(r'sub-([A-Za-z0-9]+)', rel)
    rec = {'file': rel, 'subject': m.group(1) if m else None, 'issues': []}
    try:
        js = json.load(open(sidecar(fn, 'nirs', '.json'))) if sidecar(fn, 'nirs', '.json') else {}
    except (OSError, ValueError):
        js = {}
    chp = sidecar(fn, 'channels', '.tsv')
    chans = read_tsv(chp) if chp else None
    evp = sidecar(fn, 'events', '.tsv')
    # only events.tsv with the exact recording stem (inherited events would belong to another recording)
    if evp and os.path.basename(evp)[: -len('_events.tsv')] != os.path.basename(fn)[: -len('_nirs.snirf')]:
        evp = None
    events = read_tsv(evp) if evp else None
    try:
        h = h5py.File(fn, 'r')
    except OSError as ex:
        rec['error'] = f'h5py open: {type(ex).__name__}'
        return rec
    with h:
        nirs = h.get('nirs') or h.get('nirs1')
        if nirs is None:
            rec['error'] = 'no /nirs group'
            return rec
        md = nirs.get('metaDataTags')
        tu = _s(md['TimeUnit'][()]) if md is not None and 'TimeUnit' in md else None
        lu = _s(md['LengthUnit'][()]) if md is not None and 'LengthUnit' in md else None
        rec['time_unit'] = tu
        rec['length_unit'] = lu
        blocks = sorted(k for k in nirs.keys() if re.fullmatch(r'data\d+', k))
        rec['n_data_blocks'] = len(blocks)
        d1 = nirs[blocks[0]]
        ts = d1['dataTimeSeries']
        shape = ts.shape
        if len(shape) == 1:
            shape = (shape[0], 1)
        rec['n_samples'], rec['n_channels'] = int(shape[0]), int(shape[1])
        t = np.asarray(d1['time'][()], dtype=float).ravel()
        tf = 1e-3 if (tu or '').strip().lower() in ('ms', 'millisecond', 'milliseconds') else 1.0
        if len(t) == 2 and rec['n_samples'] > 2:
            t0, dt = t[0] * tf, t[1] * tf
            rec['time_form'] = 'start_step'
            dts = np.array([dt])
        else:
            t = t * tf
            dts = np.diff(t) if len(t) > 1 else np.array([np.nan])
            t0 = t[0] if len(t) else 0.0
            dt = float(np.median(dts)) if len(dts) else float('nan')
            rec['time_form'] = 'vector'
            if len(t) != rec['n_samples']:
                rec['issues'].append('time_length_mismatch')
        sf_time = 1.0 / dt if dt and dt > 0 else None
        sf_js = js.get('SamplingFrequency')
        rec['sfreq_sidecar'] = sf_js
        rec['sfreq_time'] = round(sf_time, 6) if sf_time else None
        if sf_time and isinstance(sf_js, (int, float)) and sf_js > 0:
            rel_err = abs(sf_time - sf_js) / sf_js
            rec['sfreq_rel_err'] = round(rel_err, 6)
            if rel_err > 0.01:
                if abs(sf_time * 1000 - sf_js) / sf_js < 0.01 or abs(sf_time / 1000 - sf_js) / sf_js < 0.01:
                    rec['issues'].append('sfreq_x1000_vs_time_vector (time unit ms vs s?)')
                else:
                    rec['issues'].append('sfreq_sidecar_vs_time_vector')
        elif sf_js in (None, 'n/a'):
            rec['issues'].append('sfreq_not_in_sidecar')
        if len(dts) > 1 and dt > 0:
            jit = float(np.max(np.abs(dts - dt)) / dt)
            rec['time_jitter_max_rel'] = round(jit, 4)
            rec['time_nonmonotonic'] = int(np.sum(dts <= 0))
            rec['time_gaps_gt_2dt'] = int(np.sum(dts > 2 * dt))
            if rec['time_nonmonotonic']:
                rec['issues'].append('time_not_increasing')
        dur = (rec['n_samples'] * dt) if dt and dt > 0 else None
        rec['duration_s'] = round(dur, 3) if dur else None
        rec['t0_s'] = round(float(t0), 4)
        rdur = js.get('RecordingDuration')
        if dur and isinstance(rdur, (int, float)) and rdur > 0 and abs(rdur - dur) > max(2 * dt, 0.01 * dur):
            rec['issues'].append('RecordingDuration_vs_samples')
        # probe
        pr = nirs.get('probe')
        wls = np.asarray(pr['wavelengths'][()], dtype=float).ravel().tolist() if pr is not None and 'wavelengths' in pr else []
        rec['wavelengths'] = [round(w, 1) for w in wls]
        pos = {}
        for k in ('sourcePos3D', 'detectorPos3D', 'sourcePos2D', 'detectorPos2D'):
            if pr is not None and k in pr:
                a = np.asarray(pr[k][()], dtype=float)
                if a.ndim == 1:
                    a = a.reshape(1, -1)
                pos[k] = a
        # measurement list
        ml = []
        for i in range(rec['n_channels']):
            g = d1.get(f'measurementList{i + 1}')
            if g is None:
                ml.append(None)
                continue
            gi = {k: g[k][()] for k in g.keys()}
            ml.append({'src': int(_num(gi.get('sourceIndex', -1)) or -1), 'det': int(_num(gi.get('detectorIndex', -1)) or -1),
                       'wl': int(_num(gi['wavelengthIndex'])) if 'wavelengthIndex' in gi and _num(gi['wavelengthIndex']) is not None else None,
                       'dtype': int(_num(gi.get('dataType', 0)) or 0),
                       'label': _s(gi['dataTypeLabel']) if 'dataTypeLabel' in gi else '',
                       'unit': _s(gi['dataUnit']) if 'dataUnit' in gi else None})
        if any(x is None for x in ml):
            mla = d1.get('measurementLists')
            if mla is not None:
                n = rec['n_channels']
                def col(k, conv=int):
                    return [conv(v) for v in np.asarray(mla[k][()]).ravel()] if k in mla else [None] * n
                srcs, dets = col('sourceIndex'), col('detectorIndex')
                wli = col('wavelengthIndex') if 'wavelengthIndex' in mla else [None] * n
                dty = col('dataType')
                labs = col('dataTypeLabel', _s) if 'dataTypeLabel' in mla else [''] * n
                ml = [{'src': srcs[i], 'det': dets[i], 'wl': wli[i], 'dtype': dty[i], 'label': labs[i], 'unit': None} for i in range(n)]
            else:
                rec['issues'].append('measurementList_missing')
                ml = [x or {'src': -1, 'det': -1, 'wl': None, 'dtype': 0, 'label': '', 'unit': None} for x in ml]
        kinds = [channel_kind(x['dtype'], x['label']) for x in ml]
        rec['types'] = dict(Counter(kinds))
        rec['n_sources_used'] = len({x['src'] for x in ml})
        rec['n_detectors_used'] = len({x['det'] for x in ml})
        pairs = sorted({(x['src'], x['det']) for x in ml})
        rec['n_pairs'] = len(pairs)
        sig = hashlib.sha1(json.dumps([[x['src'], x['det'], x['wl'], k] for x, k in zip(ml, kinds)]).encode()).hexdigest()[:12]
        rec['layout_sig'] = sig
        # short channels: channels.tsv short_channel column, else 3-D (then 2-D) source-detector distance
        nshort = None
        how = None
        if chans and 'short_channel' in chans[0]:
            nshort = sum(1 for r in chans if str(r.get('short_channel', '')).strip().lower() in ('true', '1', 'yes'))
            how = 'channels.tsv short_channel'
        else:
            for sk, dk in (('sourcePos3D', 'detectorPos3D'), ('sourcePos2D', 'detectorPos2D')):
                if sk in pos and dk in pos:
                    S, D = pos[sk], pos[dk]
                    f = {'mm': 1.0, 'cm': 10.0, 'm': 1000.0}.get((lu or '').strip().lower())
                    if f is None:
                        break
                    dist = []
                    for s, d in pairs:
                        if 1 <= s <= len(S) and 1 <= d <= len(D):
                            dist.append(float(np.linalg.norm((S[s - 1] - D[d - 1])[: min(S.shape[1], D.shape[1])])) * f)
                    if dist:
                        nshort = sum(1 for x in dist if 0 < x < SHORT_MM)
                        rec['sd_distance_mm_median'] = round(float(np.median(dist)), 1)
                        how = f'{sk[-2:]} distance < {SHORT_MM:g} mm'
                    break
        rec['n_short_pairs'] = nshort
        rec['short_how'] = how
        # declared units
        tsv_units = Counter((r.get('units') or 'n/a') for r in chans) if chans else Counter()
        snirf_units = Counter((x['unit'] or 'none') for x in ml)
        rec['declared_units_channels_tsv'] = dict(tsv_units)
        rec['declared_units_snirf'] = dict(snirf_units)
        if chans is not None and len(chans) != rec['n_channels']:
            rec['issues'].append('channels.tsv_rows_vs_snirf_channels')
        # data (decimated read for very long recordings: statistics only)
        step = max(1, int(math.ceil(rec['n_samples'] / max_samples)))
        X = np.asarray(ts[::step] if step > 1 else ts[()], dtype=float)
        if X.ndim == 1:
            X = X.reshape(-1, 1)
        fs_eff = (sf_time or (sf_js if isinstance(sf_js, (int, float)) else 0) or 0) / step
        rec['stats_decimation'] = step
    # per-channel statistics
    nanf = np.mean(~np.isfinite(X), axis=0)
    Xf = np.where(np.isfinite(X), X, np.nan)
    with np.errstate(all='ignore'):
        mean = np.nanmean(Xf, axis=0)
        sd = np.nanstd(Xf, axis=0)
        med = np.nanmedian(Xf, axis=0)
        dX = np.diff(Xf, axis=0)
        flat = np.mean(dX == 0, axis=0) if len(Xf) > 1 else np.zeros(Xf.shape[1])
        mx = np.nanmax(Xf, axis=0)
        mn = np.nanmin(Xf, axis=0)
        sat = np.maximum(np.mean(Xf == mx, axis=0), np.mean(Xf == mn, axis=0))
    sat = np.where(sat > 0.01, sat, 0.0)  # a single max sample is not saturation
    chstats = []
    card = []
    for i, k in enumerate(kinds):
        c = {'i': i, 'kind': k, 'src': ml[i]['src'], 'det': ml[i]['det'], 'wl': ml[i]['wl'],
             'mean': _r(mean[i]), 'sd': _r(sd[i]), 'median': _r(med[i]), 'pct_nan': round(100 * float(nanf[i]), 3),
             'pct_flat': round(100 * float(flat[i]), 3), 'pct_saturated': round(100 * float(sat[i]), 3)}
        x = Xf[:, i]
        x = x[np.isfinite(x)]
        cf = welch_fraction(x, fs_eff, CARDIAC) if fs_eff and len(x) > 64 and sd[i] > 0 else None
        c['cardiac_frac'] = _r(cf)
        if cf is not None:
            card.append(cf)
        chstats.append(c)
    # scalp coupling index per S-D pair (raw / OD channels with two wavelengths)
    scis = []
    bypair = defaultdict(dict)
    for c in chstats:
        if c['kind'] in ('raw', 'od') and c['wl'] is not None:
            bypair[(c['src'], c['det'], c['kind'])][c['wl']] = c['i']
    for (s, d, k), w in bypair.items():
        if len(w) >= 2 and fs_eff:
            i1, i2 = [w[x] for x in sorted(w)[:2]]
            a, b = Xf[:, i1], Xf[:, i2]
            ok = np.isfinite(a) & np.isfinite(b)
            if ok.sum() > fs_eff * 10:
                v = sci_pair(a[ok], b[ok], fs_eff)
                if v is not None:
                    scis.append(v)
    rec['sci_median'] = _r(float(np.median(scis))) if scis else None
    rec['sci_frac_lt_0p7'] = round(float(np.mean(np.array(scis) < 0.7)), 3) if scis else None
    rec['cardiac_frac_median'] = _r(float(np.median(card))) if card else None
    rec['pct_channels_flat_gt50'] = round(100 * float(np.mean(flat > 0.5)), 2) if len(flat) else None
    rec['pct_channels_nan_gt50'] = round(100 * float(np.mean(nanf > 0.5)), 2) if len(nanf) else None
    rec['pct_channels_saturated_gt5'] = round(100 * float(np.mean(sat > 0.05)), 2) if len(sat) else None
    # unit checks by kind
    uc = {}
    for k in sorted(set(kinds)):
        idx = [i for i, kk in enumerate(kinds) if kk == k]
        vals = Xf[:, idx]
        with np.errstate(all='ignore'):
            sds = np.nanstd(vals, axis=0)
            meds = np.nanmedian(vals, axis=0)
        sds_f = sds[np.isfinite(sds) & (sds > 0)]
        u_tsv = Counter((chans[i].get('units') if chans and i < len(chans) else 'n/a') or 'n/a' for i in idx)
        u_sn = Counter(ml[i]['unit'] or 'none' for i in idx)
        declared = [u for u in list(u_tsv) + list(u_sn) if norm_unit(u) not in (None,)]
        r = {'n': len(idx), 'units_channels_tsv': dict(u_tsv), 'units_snirf': dict(u_sn),
             'median_of_channel_medians': _r(float(np.nanmedian(meds))) if np.isfinite(meds).any() else None,
             'median_channel_sd': _r(float(np.median(sds_f))) if len(sds_f) else None}
        if k in ('raw', 'fd_ac'):
            with np.errstate(all='ignore'):
                negfrac = float(np.nanmean(vals <= 0))
                p1, p99 = np.nanpercentile(vals, [1, 99]) if np.isfinite(vals).any() else (np.nan, np.nan)
            r['frac_nonpositive'] = round(negfrac, 5)
            r['p1'], r['p99'] = _r(p1), _r(p99)
            with np.errstate(all='ignore'):
                ch_le0 = float(np.mean(meds <= 0)) if len(meds) else 0.0
                ch_any_neg = float(np.mean(np.nanmin(vals, axis=0) <= 0)) if vals.size else 0.0
            r['frac_channels_median_le0'] = round(ch_le0, 4)
            r['frac_channels_with_nonpositive'] = round(ch_any_neg, 4)
            mm = r['median_of_channel_medians']
            if (mm is not None and mm <= 0) or ch_le0 > 0.5:
                r['verdict'] = 'FLAG'
                r['why'] = 'raw intensity centred at or below 0 in most channels (OD/Hb data labelled as intensity, or baseline-removed)'
            elif negfrac > 0.01:
                r['verdict'] = 'NOTE'
                r['why'] = (f'{100 * ch_any_neg:.0f}% of channels have non-positive samples, {100 * ch_le0:.0f}% a median <= 0 '
                            '(dark / disconnected channels or a device offset; most channels positive)')
            else:
                r['verdict'] = 'OK'
        elif k == 'od':
            mm = r['median_of_channel_medians']
            if mm is not None and abs(mm) > 0.5:
                r['verdict'] = 'FLAG'
                r['why'] = 'optical density not centred near 0 (absolute -log(I) or intensity labelled OD?)'
            else:
                r['verdict'] = 'OK'
            if declared and not all(norm_unit(u) in ('unitless', '1', 'od', 'a*u*', 'au', 'none') for u in declared):
                r['note'] = 'OD declared with a physical unit'
        elif k in ('hbo', 'hbr', 'hbt'):
            msd = r['median_channel_sd']
            scales = {unit_scale_um(u) for u in declared}
            scales.discard(None)
            unk = [u for u in declared if unit_scale_um(u) is None]
            r['declared'] = sorted(set(declared))
            if msd is None:
                r['verdict'] = 'FLAG'
                r['why'] = 'no non-constant channel'
            elif not declared:
                sug, f = suggest_unit(msd)
                r['verdict'] = 'NOT_STATED'
                r['why'] = 'unit as released, not stated'
                r['magnitude_suggests'] = sug
                r['implied_sd_uM_if_' + sug] = _r(msd * f)
            elif len(scales) == 1:
                f = scales.pop()
                sd_um = msd * f
                r['implied_median_sd_uM'] = _r(sd_um)
                if HB_SD_UM_RANGE[0] <= sd_um <= HB_SD_UM_RANGE[1]:
                    r['verdict'] = 'OK'
                else:
                    sug, f2 = suggest_unit(msd)
                    ratio = f / f2
                    r['verdict'] = 'FLAG'
                    r['why'] = (f'declared unit implies median SD {sd_um:.3g} uM (outside {HB_SD_UM_RANGE[0]}-{HB_SD_UM_RANGE[1]} uM);'
                                f' magnitudes fit {sug} (scaling factor ~1e{round(math.log10(ratio)):+d})')
                    r['magnitude_suggests'] = sug
            elif unk:
                r['verdict'] = 'FLAG'
                r['why'] = 'declared unit not a molar unit: ' + ','.join(sorted(set(unk)))[:80]
            else:
                r['verdict'] = 'FLAG'
                r['why'] = 'mixed declared units'
        else:
            r['verdict'] = 'INFO'
        uc[k] = r
    rec['units'] = uc
    # events
    ev = {'file': os.path.relpath(evp, root) if evp else None}
    if events is not None:
        on = []
        bad = 0
        durs = []
        for r in events:
            try:
                on.append(float(r.get('onset')))
            except (TypeError, ValueError):
                bad += 1
            try:
                dd = float(r.get('duration'))
                durs.append(dd)
            except (TypeError, ValueError):
                durs.append(0.0)
        ev['n'] = len(events)
        ev['n_nonnumeric_onset'] = bad
        if on and dur:
            a = np.array(on)
            end = t0 + dur
            ev['onset_min'] = round(float(a.min()), 3)
            ev['onset_max'] = round(float(a.max()), 3)
            ev['n_before_start'] = int(np.sum(a < min(0.0, t0) - 1e-6))
            ev['n_after_end'] = int(np.sum(a > end + 1e-6))
            dd = np.array(durs[: len(a)]) if len(durs) >= len(a) else np.zeros(len(a))
            ev['n_end_after_recording'] = int(np.sum((a + np.where(np.isfinite(dd), dd, 0)) > end + 1.0))
            if ev['n_after_end']:
                sf = sf_time or 0
                if a.max() / 1000.0 <= end and a.max() > end * 2:
                    ev['units_suspect'] = 'ms (onsets fit the recording only after /1000)'
                elif sf and a.max() / sf <= end and a.max() > end * 2:
                    ev['units_suspect'] = 'samples (onsets fit the recording only after /sfreq)'
        rec['events'] = ev
        if ev.get('units_suspect'):
            rec['issues'].append('event_onsets_not_seconds')
        elif ev.get('n_after_end') or ev.get('n_before_start'):
            rec['issues'].append('events_outside_recording')
    else:
        rec['events'] = {'file': None, 'n': 0}
    rec['channel_stats'] = chstats
    return rec


def _r(v, nd=6):
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    if v == 0:
        return 0.0
    return float(f'{v:.{nd}g}')


def robust_z(vals, floor=0.0):
    import numpy as np
    a = np.array([np.nan if v is None else v for v in vals], dtype=float)
    ok = np.isfinite(a)
    if ok.sum() < 5:
        return [None] * len(vals)
    med = np.median(a[ok])
    mad = max(np.median(np.abs(a[ok] - med)) * 1.4826, floor)
    if mad == 0:
        return [None if not np.isfinite(x) else (0.0 if x == med else (math.copysign(99.0, x - med))) for x in a]
    return [None if not np.isfinite(x) else round(float((x - med) / mad), 2) for x in a]


def summarize(ds_id, root, recs):
    import numpy as np
    good = [r for r in recs if 'error' not in r]
    units = {'id': ds_id, 'qc_version': QC_VERSION, 'tree': root, 'n_recordings': len(recs), 'n_read': len(good),
             'read_errors': [{'file': r['file'], 'error': r['error']} for r in recs if 'error' in r][:50]}
    # units per kind across recordings
    per = defaultdict(lambda: {'recordings': 0, 'verdicts': Counter(), 'why': Counter(), 'units_channels_tsv': Counter(),
                               'units_snirf': Counter(), 'median_channel_sd': [], 'median_of_channel_medians': [],
                               'magnitude_suggests': Counter(), 'examples': []})
    for r in good:
        for k, u in r['units'].items():
            p = per[k]
            p['recordings'] += 1
            p['verdicts'][u['verdict']] += 1
            if u.get('why'):
                p['why'][u['why'][:160]] += 1
            p['units_channels_tsv'].update(u['units_channels_tsv'])
            p['units_snirf'].update(u['units_snirf'])
            if u.get('median_channel_sd') is not None:
                p['median_channel_sd'].append(u['median_channel_sd'])
            if u.get('median_of_channel_medians') is not None:
                p['median_of_channel_medians'].append(u['median_of_channel_medians'])
            if u.get('magnitude_suggests'):
                p['magnitude_suggests'][u['magnitude_suggests']] += 1
            if u['verdict'] in ('FLAG', 'NOTE') and len(p['examples']) < 10:
                p['examples'].append(r['file'])
    kinds = {}
    for k, p in per.items():
        v = p['verdicts']
        verdict = 'FLAG' if v.get('FLAG') else ('NOT_STATED' if v.get('NOT_STATED') else ('NOTE' if v.get('NOTE') else ('OK' if v.get('OK') else 'INFO')))
        kinds[k] = {'recordings': p['recordings'], 'verdict': verdict, 'verdict_counts': dict(v), 'reasons': dict(p['why']),
                    'units_channels_tsv': dict(p['units_channels_tsv']), 'units_snirf': dict(p['units_snirf']),
                    'median_channel_sd_p50': _r(np.median(p['median_channel_sd'])) if p['median_channel_sd'] else None,
                    'median_channel_sd_range': [_r(min(p['median_channel_sd'])), _r(max(p['median_channel_sd']))] if p['median_channel_sd'] else None,
                    'median_level_p50': _r(np.median(p['median_of_channel_medians'])) if p['median_of_channel_medians'] else None,
                    'magnitude_suggests': dict(p['magnitude_suggests']), 'flag_examples': p['examples']}
    units['by_type'] = kinds
    # sampling
    sr = [r for r in good if r.get('sfreq_rel_err') is not None]
    units['sampling'] = {
        'sfreq_sidecar': dict(Counter(str(r.get('sfreq_sidecar')) for r in good)),
        'n_mismatch_gt1pct': sum(1 for r in good if any(i.startswith('sfreq_') for i in r['issues'])),
        'max_rel_err': _r(max((r['sfreq_rel_err'] for r in sr), default=None)),
        'time_unit': dict(Counter(str(r.get('time_unit')) for r in good)),
        'n_time_not_increasing': sum(1 for r in good if 'time_not_increasing' in r['issues']),
        'n_time_gaps': sum(1 for r in good if (r.get('time_gaps_gt_2dt') or 0) > 0),
        'n_duration_mismatch': sum(1 for r in good if 'RecordingDuration_vs_samples' in r['issues']),
        'examples': [r['file'] for r in good if any(i.startswith('sfreq_') or i.startswith('time_') for i in r['issues'])][:10]}
    evs = [r['events'] for r in good]
    units['events'] = {
        'recordings_with_events_tsv': sum(1 for e in evs if e.get('file')), 'events_total': sum(e.get('n', 0) for e in evs),
        'n_nonnumeric_onset': sum(e.get('n_nonnumeric_onset', 0) for e in evs),
        'n_before_start': sum(e.get('n_before_start', 0) for e in evs), 'n_after_end': sum(e.get('n_after_end', 0) for e in evs),
        'n_end_after_recording': sum(e.get('n_end_after_recording', 0) for e in evs),
        'recordings_units_suspect': dict(Counter(e['units_suspect'] for e in evs if e.get('units_suspect'))),
        'examples_outside': [r['file'] for r in good if (r['events'].get('n_after_end') or r['events'].get('n_before_start'))][:10]}
    # overall unit verdict
    probs = []
    for k, v in kinds.items():
        if v['verdict'] == 'FLAG':
            probs.append(f'{k}: ' + '; '.join(list(v['reasons'])[:2]))
        elif v['verdict'] == 'NOTE':
            probs.append(f'{k} (note): ' + '; '.join(list(v['reasons'])[:1]))
        elif v['verdict'] == 'NOT_STATED':
            probs.append(f'{k}: unit as released, not stated (magnitudes suggest {",".join(v["magnitude_suggests"]) or "?"})')
    if units['sampling']['n_mismatch_gt1pct']:
        probs.append(f"sampling: {units['sampling']['n_mismatch_gt1pct']} recordings sidecar SamplingFrequency vs time vector >1%")
    if units['sampling']['n_time_not_increasing']:
        probs.append(f"time vector not increasing in {units['sampling']['n_time_not_increasing']} recordings")
    if units['events']['recordings_units_suspect']:
        probs.append('event onsets not in seconds: ' + json.dumps(units['events']['recordings_units_suspect']))
    elif units['events']['n_after_end'] or units['events']['n_before_start']:
        probs.append(f"events outside the recording: {units['events']['n_after_end']} after end, {units['events']['n_before_start']} before start")
    units['problems'] = probs
    units['verdict'] = ('FLAG' if any(v['verdict'] == 'FLAG' for v in kinds.values()) or units['sampling']['n_mismatch_gt1pct']
                        or units['events']['recordings_units_suspect'] or units['sampling']['n_time_not_increasing']
                        else ('NOT_STATED' if any(v['verdict'] == 'NOT_STATED' for v in kinds.values()) else 'OK'))
    # channels
    ch = {'id': ds_id, 'qc_version': QC_VERSION, 'n_recordings': len(recs), 'n_read': len(good)}
    ch['channels_per_recording'] = dict(sorted(Counter(r['n_channels'] for r in good).items()))
    bysub = defaultdict(list)
    for r in good:
        bysub[r['subject']].append(r)
    ch['n_subjects'] = len(bysub)
    ch['recordings_per_subject'] = dict(sorted(Counter(len(v) for v in bysub.values()).items()))
    ch['channels_per_subject_max'] = dict(sorted(Counter(max(x['n_channels'] for x in v) for v in bysub.values()).items()))
    ch['sources_used'] = dict(sorted(Counter(r['n_sources_used'] for r in good).items()))
    ch['detectors_used'] = dict(sorted(Counter(r['n_detectors_used'] for r in good).items()))
    ch['sd_pairs'] = dict(sorted(Counter(r['n_pairs'] for r in good).items()))
    ch['wavelengths'] = dict(Counter(','.join(f'{w:g}' for w in r['wavelengths']) or 'none' for r in good))
    tc = Counter()
    for r in good:
        tc.update(r['types'])
    ch['channel_types_total'] = dict(tc)
    ch['channel_type_sets'] = dict(Counter(','.join(f'{k}:{v}' for k, v in sorted(r['types'].items())) for r in good))
    ch['short_pairs'] = dict(Counter(str(r['n_short_pairs']) for r in good))
    ch['short_how'] = dict(Counter(str(r['short_how']) for r in good))
    sigs = Counter(r['layout_sig'] for r in good)
    ch['layout_signatures'] = len(sigs)
    ch['layout_main_share'] = round(sigs.most_common(1)[0][1] / len(good), 3) if good else None
    # per-recording quality + outliers
    q = []
    for r in good:
        cs = r['channel_stats']
        q.append({'file': r['file'], 'subject': r['subject'], 'n_channels': r['n_channels'], 'layout_sig': r['layout_sig'],
                  'sci_median': r.get('sci_median'), 'cardiac_frac_median': r.get('cardiac_frac_median'),
                  'pct_channels_flat_gt50': r.get('pct_channels_flat_gt50'), 'pct_channels_nan_gt50': r.get('pct_channels_nan_gt50'),
                  'pct_channels_saturated_gt5': r.get('pct_channels_saturated_gt5'),
                  'log10_median_sd': _r(math.log10(np.median([c['sd'] for c in cs if c['sd']]))) if any(c['sd'] for c in cs) else None})
    # MAD floors: SCI 0.05, cardiac fraction 0.01, log10 SD 0.15 (a tight dataset must not turn small differences into outliers)
    for key, fl in (('sci_median', 0.05), ('cardiac_frac_median', 0.01), ('log10_median_sd', 0.15)):
        zs = robust_z([x[key] for x in q], fl)
        for x, z in zip(q, zs):
            x['z_' + key] = z
    out_rec = []
    for x in q:
        why = []
        if x['z_sci_median'] is not None and x['z_sci_median'] < -3.5:
            why.append(f"low SCI (z={x['z_sci_median']})")
        if x['z_cardiac_frac_median'] is not None and x['z_cardiac_frac_median'] < -3.5:
            why.append(f"low cardiac power (z={x['z_cardiac_frac_median']})")
        if x['z_log10_median_sd'] is not None and abs(x['z_log10_median_sd']) > 3.5:
            why.append(f"signal SD outlier (z={x['z_log10_median_sd']})")
        for k2, lim in (('pct_channels_flat_gt50', 20), ('pct_channels_nan_gt50', 20), ('pct_channels_saturated_gt5', 20)):
            if (x[k2] or 0) > lim:
                why.append(f'{k2}={x[k2]}%')
        if why:
            out_rec.append({'file': x['file'], 'subject': x['subject'], 'why': why})
    ch['outlier_recordings'] = out_rec[:200]
    ch['n_outlier_recordings'] = len(out_rec)
    subj = []
    for s, v in bysub.items():
        sc = [r.get('sci_median') for r in v if r.get('sci_median') is not None]
        cf = [r.get('cardiac_frac_median') for r in v if r.get('cardiac_frac_median') is not None]
        subj.append({'subject': s, 'sci': float(np.median(sc)) if sc else None, 'card': float(np.median(cf)) if cf else None,
                     'nch': max(r['n_channels'] for r in v)})
    for key, fl in (('sci', 0.05), ('card', 0.01)):
        for x, z in zip(subj, robust_z([x[key] for x in subj], fl)):
            x['z_' + key] = z
    ch['outlier_subjects'] = [{'subject': x['subject'], 'z_sci': x['z_sci'], 'z_cardiac': x['z_card']} for x in subj
                              if (x['z_sci'] is not None and x['z_sci'] < -3.5) or (x['z_card'] is not None and x['z_card'] < -3.5)]
    allch = [c for r in good for c in r['channel_stats']]
    ch['channel_stats_overall'] = {
        'n_channels_total': len(allch),
        'pct_channels_flat_gt50': round(100 * np.mean([c['pct_flat'] > 50 for c in allch]), 3) if allch else None,
        'pct_channels_nan_gt50': round(100 * np.mean([c['pct_nan'] > 50 for c in allch]), 3) if allch else None,
        'pct_channels_saturated_gt5': round(100 * np.mean([c['pct_saturated'] > 5 for c in allch]), 3) if allch else None,
        'sci_median_of_recordings': _r(np.median([x['sci_median'] for x in q if x['sci_median'] is not None])) if any(x['sci_median'] is not None for x in q) else None,
        'cardiac_frac_median_of_recordings': _r(np.median([x['cardiac_frac_median'] for x in q if x['cardiac_frac_median'] is not None])) if any(x['cardiac_frac_median'] is not None for x in q) else None,
        'note': 'cardiac_frac = Welch power 0.8-1.8 Hz / power 0.01-min(fs/2,5) Hz per channel (None when fs <= 3.6 Hz); SCI = correlation of the two wavelengths band-passed 0.7-1.5 Hz per source-detector pair (raw/OD only).'}
    # layout variation flags
    flags = []
    nchs = ch['channels_per_recording']
    if len(sigs) > 1:
        main_sig = sigs.most_common(1)[0][0]
        others = [r for r in good if r['layout_sig'] != main_sig]
        diffcount = sum(1 for r in others if r['n_channels'] != next(x['n_channels'] for x in good if x['layout_sig'] == main_sig))
        within = sum(1 for v in bysub.values() if len({r['layout_sig'] for r in v}) > 1)
        flags.append(f'{len(sigs)} channel layouts; main layout in {ch["layout_main_share"]*100:.0f}% of recordings; '
                     f'{len(others)} recordings differ ({diffcount} with another channel count); {within} subjects have >1 layout')
    if len(ch['wavelengths']) > 1:
        flags.append('wavelength sets vary: ' + json.dumps(ch['wavelengths'])[:200])
    if len(ch['channel_type_sets']) > 1:
        flags.append(f"{len(ch['channel_type_sets'])} different channel-type mixes across recordings")
    ch['layout_flags'] = flags
    ch['layout_verdict'] = 'VARIES' if flags else 'CONSISTENT'
    return units, ch, q


def plots(ds_id, out, good, q):
    import numpy as np
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    made = []
    fig, ax = plt.subplots(1, 3, figsize=(13, 3.6))
    c = Counter(r['n_channels'] for r in good)
    ax[0].bar([str(k) for k in sorted(c)], [c[k] for k in sorted(c)], color='#4c72b0')
    ax[0].set_title('channels per recording')
    ax[0].set_ylabel('recordings')
    bysub = defaultdict(list)
    for r in good:
        bysub[r['subject']].append(r['n_channels'])
    subs = sorted(bysub)
    ax[1].plot(range(len(subs)), [max(bysub[s]) for s in subs], '.', color='#4c72b0', label='max')
    ax[1].plot(range(len(subs)), [min(bysub[s]) for s in subs], '.', color='#dd8452', label='min')
    ax[1].set_title('channels per subject (min/max over recordings)')
    ax[1].set_xlabel('subject (sorted)')
    ax[1].legend(fontsize=7)
    tc = Counter()
    for r in good:
        tc.update(r['types'])
    ax[2].bar(list(tc), [tc[k] for k in tc], color='#55a868')
    ax[2].set_title('channel types (all recordings)')
    for a in ax:
        a.tick_params(labelsize=7)
    fig.suptitle(f'{ds_id}: channel distribution', fontsize=9)
    fig.tight_layout()
    p = os.path.join(out, 'channels_distribution.png')
    fig.savefig(p, dpi=90)
    plt.close(fig)
    made.append(os.path.basename(p))
    fig, ax = plt.subplots(1, 3, figsize=(13, 3.6))
    sci = [x['sci_median'] for x in q if x['sci_median'] is not None]
    ax[0].hist(sci, bins=30, color='#4c72b0') if sci else ax[0].text(0.5, 0.5, 'SCI n/a (no raw/OD wavelength pairs or fs<=3.2 Hz)', ha='center', fontsize=7)
    ax[0].set_title('median scalp-coupling index per recording')
    cf = [x['cardiac_frac_median'] for x in q if x['cardiac_frac_median'] is not None]
    ax[1].hist(cf, bins=30, color='#c44e52') if cf else ax[1].text(0.5, 0.5, 'cardiac band n/a (fs too low)', ha='center', fontsize=7)
    ax[1].set_title('median cardiac-band power fraction per recording')
    sd = [x['log10_median_sd'] for x in q if x['log10_median_sd'] is not None]
    fl = [x['pct_channels_flat_gt50'] or 0 for x in q if x['log10_median_sd'] is not None]
    ax[2].scatter(sd, fl, s=6, color='#8172b2')
    ax[2].set_xlabel('log10 median channel SD')
    ax[2].set_ylabel('% channels flat >50%')
    ax[2].set_title('signal size vs flat channels')
    for a in ax:
        a.tick_params(labelsize=7)
    fig.suptitle(f'{ds_id}: signal quality per recording', fontsize=9)
    fig.tight_layout()
    p = os.path.join(out, 'channels_quality.png')
    fig.savefig(p, dpi=90)
    plt.close(fig)
    made.append(os.path.basename(p))
    # per-channel SD heatmap for the main layout
    sigs = Counter(r['layout_sig'] for r in good)
    if sigs:
        main = sigs.most_common(1)[0][0]
        rr = [r for r in good if r['layout_sig'] == main][:300]
        M = np.array([[math.log10(c['sd']) if c['sd'] and c['sd'] > 0 else np.nan for c in r['channel_stats']] for r in rr])
        if M.size:
            fig, ax = plt.subplots(figsize=(10, 4))
            im = ax.imshow(M.T, aspect='auto', interpolation='nearest', cmap='viridis')
            ax.set_xlabel('recording (main layout)')
            ax.set_ylabel('channel index')
            ax.set_title(f'{ds_id}: log10 channel SD, main layout ({len(rr)} recordings)', fontsize=9)
            fig.colorbar(im, ax=ax, fraction=0.03)
            fig.tight_layout()
            p = os.path.join(out, 'channels_sd_heatmap.png')
            fig.savefig(p, dpi=90)
            plt.close(fig)
            made.append(os.path.basename(p))
    return made


def _job(args):
    fn, root = args
    try:
        return check_recording(fn, root)
    except Exception as ex:  # noqa: BLE001
        return {'file': os.path.relpath(fn, root), 'error': f'{type(ex).__name__}: {str(ex)[:200]}', 'issues': []}


def run(tree, ds_id, out, jobs=4, max_files=0, make_plots=True):
    os.makedirs(out, exist_ok=True)
    files = sorted(glob.glob(os.path.join(tree, 'sub-*', '**', '*_nirs.snirf'), recursive=True))
    if max_files:
        files = files[:max_files]
    t0 = time.time()
    if jobs > 1 and len(files) > 1:
        with ProcessPoolExecutor(jobs) as ex:
            recs = list(ex.map(_job, [(f, tree) for f in files], chunksize=1))
    else:
        recs = [_job((f, tree)) for f in files]
    units, ch, q = summarize(ds_id, tree, recs)
    units['seconds'] = round(time.time() - t0, 1)
    good = [r for r in recs if 'error' not in r]
    ch['plots'] = plots(ds_id, out, good, q) if make_plots and good else []
    with open(os.path.join(out, 'units.json'), 'w') as fh:
        json.dump(units, fh, indent=1)
    with open(os.path.join(out, 'channels.json'), 'w') as fh:
        json.dump(ch, fh, indent=1)
    cols = ['file', 'subject', 'n_channels', 'layout_sig', 'sci_median', 'cardiac_frac_median', 'pct_channels_flat_gt50',
            'pct_channels_nan_gt50', 'pct_channels_saturated_gt5', 'log10_median_sd', 'z_sci_median', 'z_cardiac_frac_median',
            'z_log10_median_sd']
    with open(os.path.join(out, 'recordings.tsv'), 'w', newline='') as fh:
        w = csv.DictWriter(fh, cols, delimiter='\t', extrasaction='ignore')
        w.writeheader()
        for x in q:
            w.writerow({k: ('n/a' if x.get(k) is None else x.get(k)) for k in cols})
    return units, ch


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--tree', required=True)
    ap.add_argument('--id', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--max-files', type=int, default=0)
    ap.add_argument('--no-plots', action='store_true')
    a = ap.parse_args(argv)
    units, ch = run(a.tree, a.id, a.out, a.jobs, a.max_files, not a.no_plots)
    print(f"QC_DONE {a.id} recordings={units['n_recordings']} read={units['n_read']} units={units['verdict']} "
          f"layout={ch['layout_verdict']} outlier_recordings={ch['n_outlier_recordings']} problems={len(units['problems'])}")


if __name__ == '__main__':
    sys.exit(main())
