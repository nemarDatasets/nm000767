"""Generic reader for fNIRS signal tables (CSV/TSV/TXT, XLSX, MATLAB arrays) driven by a per-dataset config.

Config block `table` (all keys from inspection of the release; nothing defaulted silently):
  kind          csv | xlsx | mat
  sep           column separator for csv (default: sniffed among , ; tab space)
  skiprows      rows to skip before the header (csv/xlsx), default 0
  header        True when the first (non-skipped) row holds column names (default True)
  sheet         xlsx sheet name or index (default 0)
  mat_var       MATLAB variable holding the (time x channel) array; 'a.b' walks struct fields
  transpose     True when the array is channel x time
  time_col      column name/index of the time vector in seconds, or null
  time_scale    factor to convert time_col to seconds (e.g. 0.001 for ms), default 1
  fs            sampling rate in Hz when there is no time column (with fs_source: where it is stated)
  columns       regex selecting signal columns by name (csv/xlsx) or list of 0-based indices
  kind_map      {"HbO": regex, "HbR": regex, "HbT": regex, "raw:<wavelength>": regex} -> channel data type by column name;
                a single key applies to every selected column
  channel_regex regex with one group = channel number in the column name (default: order of appearance per kind)
  pair_regex    regex with two groups = source, detector in the column name (optional)
  unit          unit stated by the source for the signal values (else n/a), unit_source: where it is stated
  marker_col    column with event codes (non-zero rows become events, trial_type = code), optional
The source/detector indices of a table without a probe layout are the channel numbers (S<k>_D<k>); README says so.
"""
from __future__ import annotations

import csv
import io
import re

import numpy as np

from .model import CW_AMPLITUDE, PROCESSED, Channel, Recording, Stim


def _sniff(text):
    head = text[:20000]
    best, nb = ',', 0
    for s in (',', ';', '\t', ' '):
        n = min((len(l.split(s)) for l in head.splitlines()[1:6] if l.strip()), default=0)
        if n > nb:
            best, nb = s, n
    return best


def _read_csv(path, cfg):
    raw = open(path, 'rb').read().decode('utf-8-sig', errors='replace')
    lines = raw.splitlines()[int(cfg.get('skiprows', 0)):]
    sep = cfg.get('sep') or _sniff('\n'.join(lines))
    if sep == ' ':
        rows = [l.split() for l in lines if l.strip()]
    else:
        rows = [r for r in csv.reader(io.StringIO('\n'.join(lines)), delimiter=sep) if any(x.strip() for x in r)]
    if cfg.get('header', True):
        names, body = [x.strip() for x in rows[0]], rows[1:]
    else:
        body = rows
        names = [f'col{i}' for i in range(len(rows[0]))]
    return names, body


def _read_xlsx(path, cfg):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sh = cfg.get('sheet', 0)
    ws = wb[wb.sheetnames[sh]] if isinstance(sh, int) else wb[sh]
    rows = [list(r) for r in ws.iter_rows(values_only=True)][int(cfg.get('skiprows', 0)):]
    rows = [r for r in rows if any(v is not None and str(v).strip() for v in r)]
    if cfg.get('header', True):
        names, body = [str(x).strip() if x is not None else '' for x in rows[0]], rows[1:]
    else:
        body = rows
        names = [f'col{i}' for i in range(len(rows[0]))]
    return names, [['' if v is None else v for v in r] for r in body]


def _num(body, ncol):
    a = np.full((len(body), ncol), np.nan)
    for i, r in enumerate(body):
        for j in range(min(ncol, len(r))):
            v = r[j]
            if isinstance(v, (int, float)):
                a[i, j] = float(v)
            else:
                s = str(v).strip()
                if s and s.lower() not in ('nan', 'n/a', 'na'):
                    try:
                        a[i, j] = float(s.replace(',', '.') if s.count(',') == 1 and '.' not in s else s)
                    except ValueError:
                        pass
    return a


def _mat_array(path, var, transpose):
    from .readers import _load_mat
    m, _ = _load_mat(path)
    o = m
    for part in var.split('.'):
        o = o[part] if isinstance(o, dict) else getattr(o, part)
    a = np.asarray(o, dtype=float)
    if a.ndim == 1:
        a = a[:, None]
    return a.T if transpose else a


def read_table(path, cfg) -> Recording:
    k = cfg['kind']
    if k == 'mat':
        a = _mat_array(path, cfg['mat_var'], cfg.get('transpose', False))
        names = [f'col{i}' for i in range(a.shape[1])]
    else:
        names, body = (_read_csv if k == 'csv' else _read_xlsx)(path, cfg)
        a = _num(body, len(names))
    # signal columns
    colsel = cfg.get('columns')
    if isinstance(colsel, list):
        idx = [int(i) for i in colsel]
    else:
        rx = re.compile(colsel or r'.')
        idx = [i for i, n in enumerate(names) if rx.search(n)]
    tcol = cfg.get('time_col')
    if tcol is not None:
        ti = tcol if isinstance(tcol, int) else names.index(tcol)
        idx = [i for i in idx if i != ti]
    mcol = cfg.get('marker_col')
    mi = None
    if mcol is not None:
        mi = mcol if isinstance(mcol, int) else names.index(mcol)
        idx = [i for i in idx if i != mi]
    if not idx:
        raise ValueError('no signal columns selected')
    # rows: drop trailing rows that are entirely empty in the signal columns
    keep = ~np.all(np.isnan(a[:, idx]), axis=1)
    last = int(np.flatnonzero(keep)[-1]) + 1 if keep.any() else 0
    a = a[:last]
    if tcol is not None:
        t = a[:, ti] * float(cfg.get('time_scale', 1.0))
        if np.isnan(t).any():
            raise ValueError('time column has missing values')
    else:
        fs = float(cfg['fs'])
        t = np.arange(a.shape[0]) / fs
    x = a[:, idx]
    kmap = cfg.get('kind_map') or {'raw:0': '.'}
    kinds = []
    for i in idx:
        nm = names[i]
        hits = [key for key, rxs in kmap.items() if re.search(rxs, nm)] if len(kmap) > 1 else list(kmap)
        if len(hits) != 1:
            raise ValueError(f'column {i} matches {len(hits)} kinds')
        kinds.append(hits[0])
    crx = re.compile(cfg['channel_regex']) if cfg.get('channel_regex') else None
    prx = re.compile(cfg['pair_regex']) if cfg.get('pair_regex') else None
    counters = {}
    chans = []
    wl = sorted({float(kd.split(':')[1]) for kd in kinds if kd.startswith('raw:') and kd != 'raw:0'})
    for i, kd in zip(idx, kinds):
        nm = names[i]
        if prx:
            m = prx.search(nm)
            if not m:
                raise ValueError(f'pair_regex does not match column {i}')
            s, d = int(m.group(1)), int(m.group(2))
        else:
            if crx:
                m = crx.search(nm)
                if not m:
                    raise ValueError(f'channel_regex does not match column {i}')
                ch = int(m.group(1))
            else:
                counters[kd] = counters.get(kd, 0) + 1
                ch = counters[kd]
            s = d = ch
        if kd.startswith('raw:'):
            w = float(kd.split(':')[1])
            chans.append(Channel(s, d, wl.index(w) + 1 if w else 0, CW_AMPLITUDE, '', cfg.get('unit', '')))
        else:
            chans.append(Channel(s, d, 0, PROCESSED, kd, cfg.get('unit', '')))
    stims = []
    if mi is not None:
        codes = a[:, mi]
        on = np.flatnonzero(np.nan_to_num(codes) != 0)
        for c in sorted(set(codes[on].tolist())):
            sel = on[codes[on] == c]
            stims.append(Stim(str(int(c)) if float(c).is_integer() else str(c),
                              np.column_stack([t[sel], np.zeros(len(sel)), np.ones(len(sel))]), duration_known=False))
    ns = max(c.source for c in chans)
    nd = max(c.detector for c in chans)
    rec = Recording(x, t, chans, wl or [], ns, nd, stims=stims, source_format='table:' + k)
    rec.notes.append('signal table without a probe layout: source/detector indices are the table channel numbers'
                     if not prx else 'source/detector indices from the column names')
    if tcol is None:
        rec.notes.append(f"time = sample index / {cfg['fs']} Hz ({cfg.get('fs_source', 'fs source not given')})")
    return rec
