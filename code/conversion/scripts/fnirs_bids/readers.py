"""Readers for non-SNIRF fNIRS formats into the Recording model.

* read_homer_nirs(path): Homer2 .nirs (MATLAB v5 or v7.3): d, t, s, SD (Lambda, SrcPos, DetPos, MeasList, SpatialUnit),
  CondNames when present. Raw intensity `d` is converted; procResult and aux are left out (stated in README).
* read_nirx(hdr_path): NIRx NIRStar/NIRScout export (.hdr + .wl1 + .wl2 [+ .evt]). Channels are the S-D-Mask pairs in
  S-D-Key column order; events from the hdr [Markers] Events table, else from the .evt file.
"""
from __future__ import annotations

import configparser
import glob
import os
import re

import numpy as np

from .model import CW_AMPLITUDE, Channel, Recording, Stim


# ------------------------------------------------------------------ Homer .nirs
def _load_mat(path):
    try:
        import scipy.io as sio
        return sio.loadmat(path, squeeze_me=True, struct_as_record=False), 'v5'
    except (NotImplementedError, ValueError) as ex:   # v7.3 = HDF5
        if 'HDF' not in str(ex) and 'v7.3' not in str(ex) and 'Unknown mat file type' not in str(ex):
            raise
    import h5py
    out = {}
    with h5py.File(path, 'r') as f:
        def get(o):
            if hasattr(o, 'keys'):
                return {k: get(o[k]) for k in o.keys() if not k.startswith('#')}
            v = o[()]
            if isinstance(v, np.ndarray) and v.dtype.kind in 'iuf':
                return v.T  # MATLAB column-major
            if isinstance(v, np.ndarray) and v.dtype == object:
                return [get(f[r]) for r in v.ravel()]
            return v
        for k in f.keys():
            if not k.startswith('#'):
                out[k] = get(f[k])
    return out, 'v7.3'


def _field(sd, name):
    if isinstance(sd, dict):
        return sd.get(name)
    return getattr(sd, name, None)


def _cellstr(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, np.ndarray):
        return [str(x) if not isinstance(x, np.ndarray) else ''.join(map(chr, x.ravel().astype(int))) for x in v.ravel()]
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, np.ndarray) and x.dtype.kind in 'iu':
                out.append(''.join(map(chr, x.ravel().astype(int))))
            else:
                out.append(str(x))
        return out
    return [str(v)]


def read_homer_nirs(path, stim_from_aux: bool = False) -> Recording:
    m, ver = _load_mat(path)
    d = np.asarray(m['d'], dtype=np.float64)
    t = np.asarray(m['t'], dtype=np.float64).ravel()
    if d.ndim == 1:
        d = d[:, None]
    if d.shape[0] != len(t) and d.shape[1] == len(t):
        d = d.T
    sd = m['SD']
    lam = [float(x) for x in np.atleast_1d(np.asarray(_field(sd, 'Lambda'), dtype=float)).ravel()]
    ml = np.atleast_2d(np.asarray(_field(sd, 'MeasList'), dtype=float))
    if ml.shape[1] < 4 and ml.shape[0] >= 4:
        ml = ml.T
    if ml.shape[0] != d.shape[1]:
        raise ValueError(f'MeasList has {ml.shape[0]} rows, d has {d.shape[1]} columns')
    chans = [Channel(int(r[0]), int(r[1]), int(r[3]), CW_AMPLITUDE) for r in ml]
    sp = _field(sd, 'SrcPos')
    dp = _field(sd, 'DetPos')
    sp = None if sp is None else np.atleast_2d(np.asarray(sp, dtype=float))
    dp = None if dp is None else np.atleast_2d(np.asarray(dp, dtype=float))
    ns = int(np.asarray(_field(sd, 'nSrcs')).ravel()[0]) if _field(sd, 'nSrcs') is not None else 0
    nd = int(np.asarray(_field(sd, 'nDets')).ravel()[0]) if _field(sd, 'nDets') is not None else 0
    ns = max(ns, int(ml[:, 0].max()), 0 if sp is None else sp.shape[0])
    nd = max(nd, int(ml[:, 1].max()), 0 if dp is None else dp.shape[0])
    dim = 0
    if sp is not None and dp is not None and sp.size and dp.size and (np.abs(sp).sum() + np.abs(dp).sum()) > 0 \
            and sp.shape[0] == ns and dp.shape[0] == nd and np.isfinite(sp).all() and np.isfinite(dp).all():
        dim = sp.shape[1] if sp.shape[1] in (2, 3) else 0
    if not dim:
        sp = dp = None
    unit = _field(sd, 'SpatialUnit')
    unit = '' if unit is None else (unit if isinstance(unit, str) else ''.join(_cellstr(unit)))
    stims = []
    s = m.get('s')
    names = _cellstr(m.get('CondNames'))
    if s is not None and np.asarray(s).ndim == 0:
        s = None                      # scalar placeholder: no stimulus matrix in this file
    if s is not None:
        s = np.asarray(s, dtype=float)
        if s.ndim == 1:
            s = s[:, None]
        if s.shape[0] != len(t) and s.shape[1] == len(t):
            s = s.T
        if s.shape[0] == len(t):
            for k in range(s.shape[1]):
                idx = np.flatnonzero(s[:, k])
                if not len(idx):
                    continue                  # condition without onsets: no empty stim group
                nm = names[k] if k < len(names) and names[k].strip() else f'condition_{k + 1}'
                dd = np.column_stack([t[idx], np.zeros(len(idx)), s[idx, k]]) if len(idx) else np.zeros((0, 3))
                stims.append(Stim(nm, dd, duration_known=False))
    if stim_from_aux and not stims and m.get('aux') is not None:
        # dataset config: the markers are binary pulses in aux rows (s is empty); onsets = rising edges, trial_type aux<k>
        aux = np.asarray(m['aux'], dtype=float)
        if aux.ndim == 1:
            aux = aux[:, None]
        if aux.shape[0] != len(t) and aux.shape[1] == len(t):
            aux = aux.T
        for k in range(aux.shape[1]):
            col = aux[:, k]
            if not set(np.unique(col).tolist()) <= {0.0, 1.0}:
                continue
            on = np.flatnonzero(np.diff(np.concatenate([[0.0], col])) > 0)
            if len(on):
                stims.append(Stim(f'aux{k + 1}', np.column_stack([t[on], np.zeros(len(on)), np.ones(len(on))]),
                                  duration_known=False))
    rec = Recording(d, t, chans, lam, ns, nd, sp, dp, dim, unit.strip(), stims=stims, source_format='homer_nirs')
    if stim_from_aux and stims and stims[0].name.startswith('aux'):
        rec.notes.append('events from rising edges of binary .nirs aux marker rows (s is empty in the source); '
                         'trial_type aux<k> = aux row k')
    rec.notes.append(f'Homer .nirs MATLAB {ver}')
    if m.get('aux') is not None and np.asarray(m.get('aux')).size:
        rec.notes.append('aux channels in the source (.nirs aux) are not converted')
    if m.get('procResult') is not None:
        rec.notes.append('procResult (processed output) in the source is not converted')
    return rec


# ------------------------------------------------------------------ NIRx
def _hdr(path):
    txt = open(path, encoding='latin-1').read()
    # multi-line values between '#' markers (S-D-Mask, Events, Gains) -> keep as raw blocks
    blocks = {}
    # the closing '#' must start its own line; an empty block (Events="#\n#") stays empty (the old pattern let \s*
    # swallow the newline and ran into the next block: invented events, lost S-D-Mask; review osf_fth7a)
    blk = re.compile(r'^([A-Za-z0-9_\- ]+)="?#[ \t]*\r?\n(.*?)^[ \t]*#"?[ \t]*\r?$', re.S | re.M)
    for mm in blk.finditer(txt):
        blocks[mm.group(1).strip()] = mm.group(2).rstrip('\r\n')
    flat = blk.sub(lambda m: m.group(1) + '=BLOCK', txt)
    kv = {}
    try:
        cp = configparser.ConfigParser(strict=False, interpolation=None)
        cp.optionxform = str
        cp.read_string(flat)
        for sec in cp.sections():
            for k, v in cp.items(sec):
                kv[k] = v.strip().strip('"')
    except configparser.Error:
        # headers with stray continuation lines (a quoted note split over lines, a bare number after a block):
        # read plain key=value lines and skip the rest
        kv = {}
        for line in flat.splitlines():
            mm = re.match(r'^\s*([A-Za-z0-9_\- ]+?)\s*=\s*(.*)$', line)
            if mm and not line.lstrip().startswith(('#', ';', '[')):
                kv.setdefault(mm.group(1), mm.group(2).strip().strip('"'))
    return kv, blocks


def _rows(block):
    out = []
    for line in (block or '').splitlines():
        line = line.strip()
        if line:
            try:
                out.append([float(x) for x in re.split(r'[\s,;]+', line) if x])
            except ValueError:
                continue                  # block delimiters ('#"') and text lines are not data rows
    return out


def read_nirx(hdr_path) -> Recording:
    kv, blocks = _hdr(hdr_path)
    base = hdr_path[:-4]
    if 'SamplingRate' not in kv:
        raise ValueError('Truncated NIRx header: no SamplingRate entry (source file incomplete)')
    fs = float(kv['SamplingRate'])
    ns, nd = int(kv['Sources']), int(kv['Detectors'])
    wl = [float(x) for x in re.split(r'[\s,]+', kv['Wavelengths'].strip()) if x]
    key = kv.get('S-D-Key', '')
    pairs = [tuple(int(v) for v in p.split(':')[0].split('-')) for p in key.strip(',').split(',') if p.strip()]
    mask = np.array(_rows(blocks.get('S-D-Mask')), dtype=int) if blocks.get('S-D-Mask') else None
    if not pairs:
        pairs = [(s, d) for s in range(1, ns + 1) for d in range(1, nd + 1)]
    sel = [i for i, (s, d) in enumerate(pairs)
           if mask is None or (s - 1 < mask.shape[0] and d - 1 < mask.shape[1] and mask[s - 1, d - 1] == 1)]
    cols = []
    chans = []
    data = []
    for w in range(1, len(wl) + 1):
        fn = f'{base}.wl{w}'
        try:
            a = np.loadtxt(fn, ndmin=2)
        except ValueError:
            # NIRx exports may end with a single-value end-of-recording line (e.g. '-1.000000e+00'); keep the rows
            # that have the full column count, and only when the odd rows are at the end (review zenodo_4501987)
            rows_ = [l.split() for l in open(fn, encoding='latin-1') if l.strip()]
            ncol = max(set(len(r) for r in rows_), key=[len(r) for r in rows_].count)
            bad = [i for i, r in enumerate(rows_) if len(r) != ncol]
            if not bad or min(bad) < len(rows_) - len(bad):
                raise
            a = np.array([[float(x) for x in r] for r in rows_[:min(bad)]], ndmin=2)
            if w == 1:
                notes_trail = f'{len(bad)} trailing line(s) with another column count (end marker) dropped from .wl files'
        if a.shape[1] != len(pairs) and a.shape[1] == ns * nd:
            # export with every source-detector combination (source-major), the S-D-Key lists only a subset
            full = [(si, di) for si in range(1, ns + 1) for di in range(1, nd + 1)]
            if w == 1:
                pairs = full
                sel = [i for i, (s_, d_) in enumerate(pairs)
                       if mask is None or (s_ - 1 < mask.shape[0] and d_ - 1 < mask.shape[1] and mask[s_ - 1, d_ - 1] == 1)]
        if a.shape[1] != len(pairs):
            raise ValueError(f'{os.path.basename(fn)} has {a.shape[1]} columns, S-D-Key has {len(pairs)}')
        data.append(a)
    n = min(a.shape[0] for a in data)
    if any(a.shape[0] != n for a in data):
        raise ValueError('wavelength files differ in length')
    for i in sel:                       # MNE order: pair-major, wavelength-minor
        s, d = pairs[i]
        for w in range(len(wl)):
            chans.append(Channel(s, d, w + 1, CW_AMPLITUDE))
            cols.append(data[w][:, i])
    x = np.column_stack(cols) if cols else np.zeros((n, 0))
    t = np.arange(n) / fs
    stims = []
    ev = _rows(blocks.get('Events'))
    src = 'hdr'
    if not ev and os.path.exists(base + '.evt'):
        src = 'evt'
        for r in _rows(open(base + '.evt').read()):
            code = int(sum(int(b) << k for k, b in enumerate(r[1:9])))
            ev.append([r[0] / fs, code, r[0]])
    codes = {}
    for r in ev:
        if len(r) >= 3:
            onset = r[2] / fs if src == 'hdr' else r[0]
            codes.setdefault(int(r[1]), []).append(onset)
    for c in sorted(codes):
        on = np.array(codes[c])
        stims.append(Stim(str(c), np.column_stack([on, np.zeros(len(on)), np.ones(len(on))]), duration_known=False))
    rec = Recording(x, t, chans, wl, ns, nd, stims=stims, source_format='nirx')
    dev = kv.get('Device') or ''
    rec.meta['ManufacturerName'] = 'NIRx Medizintechnik GmbH'
    if dev:
        rec.meta['Model'] = dev
    rec.notes.append(f'NIRx export: events from {src}; positions (probeInfo.mat) not converted')
    if 'notes_trail' in locals():
        rec.notes.append(notes_trail)
    if any(k.startswith('ShortBundles') and kv[k].strip() not in ('0', '') for k in kv):
        rec.notes.append('short-separation bundles declared in the header')
    return rec


def nirx_hdrs(folder):
    return sorted(glob.glob(os.path.join(folder, '*.hdr')))
