"""Dataset-level BIDS files: dataset_description.json, README, participants.tsv/json, coordsystem.json.

Every value comes from the census row (repository metadata, measured values, linked paper) or from the converted
files; nothing is guessed. Census values taken from the paper are labelled as paper values. Dates are written as
'Mon YYYY' at most (privacy gate).
"""
from __future__ import annotations

import csv
import io
import re

from . import bids_writer as bw

CONVERTER_URL = 'https://github.com/bruAristimunha/ieeg-discovery-agent/tree/fnirs-bids/scripts/fnirs_bids'
SPDX_OK = re.compile(r'^(CC0-1\.0|CC-BY(-NC)?(-SA|-ND)?-\d\.\d|MIT|GPL-\d\.\d(-only|-or-later)?|Apache-2\.0|ODbL-1\.0|'
                     r'etalab-2\.0|BSD-[23]-Clause|PDDL-1\.0|ODC-By-1\.0)$')
SPDX_FIX = {'GPL-3.0': 'GPL-3.0-only', 'GPL-2.0': 'GPL-2.0-only'}


_DATE_SCRUB = [re.compile(r'(?<!\d)((?:19|20)\d\d)[-/.](0[1-9]|1[0-2])[-/.]\d\d(?!\d)'),
               re.compile(r'(?<!\d)\d{1,2}[./-](0?[1-9]|1[0-2])[./-]((?:19|20)\d\d)(?!\d)'),
               re.compile(r'(?<!\d)((?:19|20)\d\d)(0[1-9]|1[0-2])(0[2-9]|[12]\d|3[01])(?!\d)')]


def scrub(text):
    """Full calendar dates in repository text (titles, descriptions) -> year-month only (privacy gate rule)."""
    t = text or ''
    t = _DATE_SCRUB[0].sub(lambda m: f'{m.group(1)}-{m.group(2)}', t)
    t = _DATE_SCRUB[1].sub(lambda m: f'{int(m.group(1)):02d}/{m.group(2)}', t)
    t = _DATE_SCRUB[2].sub(lambda m: f'{m.group(1)}{m.group(2)}', t)
    return t


def known(v):
    return v not in (None, '', 'unknown', 'none', 'n/a')


def licence(row):
    lic = (row.get('licence') or '').strip()
    lic = SPDX_FIX.get(lic, lic)
    if SPDX_OK.match(lic):
        return lic
    if not known(lic):
        return 'unknown'
    return 'LicenseRef-source-terms'


def doi_url(d):
    d = (d or '').strip()
    if not known(d):
        return None
    d = re.sub(r'^(https?://(dx\.)?doi\.org/|doi:)', '', d, flags=re.I)
    return f'https://doi.org/{d}'


# software / standard papers that releases cite as the tool that wrote the files, not the study paper
TOOL_DOIS = {'10.21105/joss.01896', '10.1038/sdata.2016.44', '10.1038/s41597-019-0104-8', '10.1038/s41597-019-0105-7',
             '10.1038/sdata.2018.110', '10.3389/fnins.2013.00267', '10.1016/j.neuroimage.2013.10.027',
             '10.21105/joss.03084', '10.1364/ao.48.00d280', '10.5281/zenodo.592483',
             '10.1016/j.neuroimage.2018.09.025'}   # TDDR motion correction (method code bundled in releases)


def paper_doi(row, cfg=None):
    cfg = cfg or {}
    if cfg.get('paper_doi'):
        if str(cfg['paper_doi']).strip().lower() in ('none', 'n/a', 'null', ''):
            return None, None     # reviewed: no associated paper
        return cfg['paper_doi'], 'dataset config (reviewed)'
    if row.get('paper_link_confidence') == 'confirmed' and known(row.get('paper_link_doi')) \
            and row['paper_link_doi'].lower() not in TOOL_DOIS:
        return row['paper_link_doi'], f"paper link (confirmed, {row.get('paper_link_route') or 'search'})"
    if known(row.get('paper_doi')) and row['paper_doi'].lower() not in TOOL_DOIS \
            and not row['paper_doi'].lower().startswith('10.13039/'):   # funder registry DOIs are not papers
        return row['paper_doi'], f"repository metadata ({row.get('paper_doi_src') or 'source'})"
    return None, None


def title(row):
    t = scrub((row.get('dataset_title') or row.get('dataset') or 'fNIRS dataset').strip())
    t = re.sub(r'\s+', ' ', t)
    if 'nirs' not in t.lower() and 'near-infrared' not in t.lower() and 'near infrared' not in t.lower():
        t = f'{t} (fNIRS)'
    return t[:250]


GENERIC_TITLE = re.compile(r'(?i)^(downloads?|data(set)?|files?|raw( data)?|fnirs( data)?|nirs( data)?|untitled)$')


def dataset_name(row, cfg, src_dd=None):
    if cfg.get('name'):
        return cfg['name']
    t = (row.get('dataset_title') or '').strip()
    if (not t or GENERIC_TITLE.match(t)) and src_dd and src_dd.get('Name'):
        row = dict(row, dataset_title=str(src_dd['Name']))
    return title(row)


def description(row, plan, commit, cfg, src_dd=None):
    authors = [a.strip() for a in (row.get('creators') or '').split(';') if known(a.strip())]
    if src_dd and isinstance(src_dd.get('Authors'), list) and any(str(a).strip() for a in src_dd['Authors']):
        authors = [str(a) for a in src_dd['Authors'] if str(a).strip()]      # depositor's own list beats account lists
    if cfg.get('authors'):
        authors = list(cfg['authors'])
    refs = []
    src = doi_url(row.get('doi'))
    if src:
        refs.append(src)
    if known(row.get('url')) and row['url'] not in refs:
        refs.append(row['url'])
    pd, _ = paper_doi(row, cfg)
    if pd and doi_url(pd) and doi_url(pd) not in refs:
        refs.append(doi_url(pd))
    refs = [r_ for r_ in refs if r_]
    low, uniq = set(), []
    for r_ in refs:
        if r_.lower() not in low:
            low.add(r_.lower())
            uniq.append(r_)
    refs = uniq
    d = {
        'Name': dataset_name(row, cfg, src_dd),
        'BIDSVersion': bw.BIDS_VERSION,
        'DatasetType': 'raw',
        'License': cfg.get('license') or licence(row),
        'Authors': authors or ['n/a'],
        'ReferencesAndLinks': refs,
        'GeneratedBy': [{'Name': 'fnirs_bids converter (ieeg-discovery-agent, scripts/fnirs_bids)',
                         'Version': commit, 'CodeURL': CONVERTER_URL,
                         'Description': 'Conversion of the public release to BIDS-NIRS for a private NEMAR copy'}],
        'SourceDatasets': [{k: v for k, v in (('DOI', (doi_url(row.get('doi')) or '').replace('https://doi.org/', 'doi:') or None),
                                              ('URL', row.get('url') if known(row.get('url')) else None)) if v}],
    }
    if pd:
        d['HowToAcknowledge'] = f'Please cite the original data release and the associated paper (doi:{pd}).'
    else:
        d['HowToAcknowledge'] = 'Please cite the original data release (see SourceDatasets).'
    return d


def coordsystem(rec, row, cfg):
    unit = (rec.length_unit or '').strip().lower()
    unit = {'millimeter': 'mm', 'millimeters': 'mm', 'centimeter': 'cm', 'meter': 'm'}.get(unit, unit)
    if unit not in ('m', 'mm', 'cm'):
        unit = 'n/a'
    if rec.pos_dim == 3:
        desc = cfg.get('coord_description') or (
            'Optode positions as stored in the source file probe (3-D). The source file does not state the coordinate '
            'frame, so it is reported as Other; positions were not transformed or replaced by a template.')
        system = cfg.get('coord_system', 'Other')
    elif rec.pos_dim == 2:
        desc = ('Only a flat 2-D probe layout (x, y; z absent or 0) is stored in the source file; z is n/a. These are '
                'layout coordinates, not anatomical positions, so no unit is given.')
        system, unit = 'Other', 'n/a'
    else:
        desc = 'The source file stores no optode positions; optodes.tsv coordinates are n/a.'
        system, unit = 'Other', 'n/a'
    return {'NIRSCoordinateSystem': system, 'NIRSCoordinateUnits': unit, 'NIRSCoordinateSystemDescription': desc}


def _read_source_participants(meas, stager):
    for p in meas.get('participants') or []:
        try:
            lp = stager.resolve_many([p['path']])[p['path']]
            txt = open(lp, encoding='utf-8-sig', errors='replace').read()
            rows = list(csv.DictReader(io.StringIO(txt), delimiter='\t'))
            if rows and 'participant_id' in rows[0]:
                return rows
        except Exception:  # noqa: BLE001
            continue
    return []


DROP_COL = re.compile(r'(?i)name|birth|dob|date|email|phone|address|comment|note|remark|initial')
KEEP_COLS = {'age': 'age', 'sex': 'sex', 'gender': 'sex', 'handedness': 'handedness', 'group': 'group'}


def participants(subs, labeler, meas, stager, cfg, extra=None):
    src = _read_source_participants(meas, stager)
    by = {}
    for lab_, v in (extra or {}).items():
        by[lab_] = dict(v)
    for r in src:
        raw = re.sub(r'^sub-', '', r.get('participant_id', ''))
        lab = labeler.map.get(raw)
        if lab:
            # every source BIDS column except ones that can hold identifiers (names, dates, free text)
            src_cols = {KEEP_COLS.get(k.lower(), k): v for k, v in r.items()
                        if k and k != 'participant_id' and not DROP_COL.search(k)}
            # configured release table (extra) wins over the source participants.tsv (a review found a placeholder
            # age 25 for every subject in the source tsv while the release table held the real ages)
            by[lab] = {**src_cols, **{k: v for k, v in by.get(lab, {}).items() if v not in (None, '', 'n/a')}}
    ages = [str(v.get('age')).strip() for v in by.values() if v.get('age') not in (None, '', 'n/a')]
    if ages and all(re.fullmatch(r'0+(\.0+)?', a_) for a_ in ages):
        for v in by.values():        # every age 0: a placeholder in the source, not data
            v.pop('age', None)
    for v in by.values():
        a = v.get('age')
        if a not in (None, '', 'n/a') and not re.fullmatch(r'\d+(\.\d+)?', str(a).strip()):
            break
    else:
        a = None
    if a is not None:              # some ages are ranges/groups ('30-39'): keep them as age_group, not age
        for v in by.values():
            if 'age' in v:
                v['age_group'] = v.pop('age')
    cols = []
    for v in by.values():
        for k in v:
            if k not in cols:
                cols.append(k)
    rows = [[f'sub-{s}'] + [by.get(s, {}).get(c) or 'n/a' for c in cols] for s in subs]
    js = {'participant_id': {'Description': 'BIDS subject label (source code kept when it is a plain code; otherwise '
                                           'replaced by p### to avoid identifying names)'}}
    desc = {'age': ('Age as given in the source (participants.tsv, or the recording file header)', 'year'), 'sex': ('Sex as given in the source', None),
            'handedness': ('Handedness as given in the source', None), 'group': ('Group as given in the source', None),
            'age_group': ('Age or age range as given in the source (not numeric for every subject)', None)}
    for c in cols:
        if c not in desc:
            desc[c] = (f'{c} as given in the source per-subject table or folder layout', None)
    for c in cols:
        d, u = desc[c]
        js[c] = {'Description': d}
        if u:
            js[c]['Units'] = u
    return {'header': ['participant_id'] + cols, 'rows': rows, 'json': js, 'source_rows': len(src),
            'matched': len(by)}


def _v(row, k):
    return row.get(k) if known(row.get(k)) else None


EXT_FMT = {'snirf': ('.snirf',), 'nirs': ('.nirs',), 'nirx': ('.wl1', '.wl2', '.hdr', '.evt', '.inf', '.set', '.tpl',
           '.dat', '.avg'), 'table': ()}


def release_other_files(meas, fmt, cfg):
    """Counts of file types in the release (census inventory) outside the converted format."""
    ex = meas.get('exts') or {}
    conv = EXT_FMT.get(fmt, ())
    skip = {'json', 'tsv', 'txt', 'md', 'readme', 'verified'}
    out = {k: v for k, v in sorted(ex.items(), key=lambda kv: -kv[1])
           if ('.' + k.lower()) not in conv and k.lower() not in skip}
    return out


def readme(row, plan, report, fmt, tasks, cfg, part, meas=None, src_dd=None):
    L = []
    t = dataset_name(row, cfg, src_dd)
    L.append(f'# {t}\n')
    L.append('Private NEMAR copy of a public fNIRS data release, converted to BIDS-NIRS (BIDS 1.10, SNIRF). '
             'It is not for publication by this deposit; please obtain and cite the original release.\n')
    if cfg.get('description') or cfg.get('no_source_description'):
        # reviewed replacement: the repository text was not about this dataset (e.g. a bundled tool's README)
        if cfg.get('description'):
            L.append('## Description (from the source, reviewed)\n')
            L.append(scrub(str(cfg['description'])) + '\n')
    elif _v(row, 'description_short'):
        L.append('## Original description (repository metadata, shortened)\n')
        dsc = scrub(row['description_short'].strip())
        if dsc.endswith('...'):
            dsc = dsc[:-3].rstrip() + ' [...]'
        L.append(dsc + '\n')
    L.append('## Source\n')
    L.append(f"- Repository: {row.get('repository')} ({row.get('cid')})")
    if doi_url(row.get('doi')):
        L.append(f"- Dataset DOI: {doi_url(row.get('doi'))}")
    if _v(row, 'url'):
        L.append(f"- URL: {row['url']}")
    if _v(row, 'creators'):
        L.append(f"- Creators (repository metadata): {row['creators']}" if not cfg.get('authors') else
                 f"- Authors (from the source dataset description; the repository account list differs): {'; '.join(cfg['authors'])}")
    if _v(row, 'publication_year'):
        L.append(f"- Publication year: {row['publication_year']}")
    lic = cfg.get('license') or row.get('licence') or 'unknown'
    L.append(f"- Licence stated by the source: {lic}" + (f" ({row['licence_url']})" if _v(row, 'licence_url') else '')
             + ('' if known(lic) else ' (no licence stated; private copy, not for redistribution)'))
    if not cfg.get('license') and (lic == 'custom' or (known(lic) and licence(row) == 'LicenseRef-source-terms')):
        L.append('- The source uses its own terms (not an SPDX licence); dataset_description.json therefore says '
                 'LicenseRef-source-terms. Read the terms at the source before any reuse.')
    pd, how = paper_doi(row, cfg)
    if pd:
        pt = scrub(_v(row, 'paper_link_title') or _v(row, 'paper_title') or '') or None
        L.append(f"- Associated paper: doi:{pd}" + (f" ({pt})" if pt else '') + f" [{how}]")
    elif row.get('paper_link_confidence') in ('probable', 'possible') and known(row.get('paper_link_doi')) \
            and not cfg.get('no_candidate_paper') and row['paper_link_doi'].lower() not in TOOL_DOIS:
        L.append(f"- Candidate paper (census link {row['paper_link_confidence']}, not confirmed): "
                 f"doi:{row['paper_link_doi']}" + (f" ({row['paper_link_title']})" if known(row.get('paper_link_title')) else ''))
    L.append('')
    L.append('## Contents of this copy\n')
    L.append(f"- Recordings converted: {report['n_ok']} of {report['n_selected']} selected ({fmt} files in the "
             f"release); subjects: {report['subjects']}; total duration: {report['hours']} h.")
    if report['formats_seen']:
        fs = {k: v for k, v in report['formats_seen'].items() if v and k != 'duplicates_by_fingerprint'}
        L.append(f"- fNIRS recording files found by the census, by format: {fs}. Only the {fmt} files were converted.")
        if report['formats_seen'].get('duplicates_by_fingerprint'):
            L.append(f"- {report['formats_seen']['duplicates_by_fingerprint']} files hold the same data as another file "
                     '(same signal fingerprint) and were converted once.')
    if report['formats_seen'].get('added_from_listing'):
        L.append(f"- {report['formats_seen']['added_from_listing']} {fmt} files missing from the census inventory (same "
                 'name and size as another file but different content) were found in the archive listing and converted.')
    other = release_other_files(meas or {}, fmt, cfg)
    if other:
        L.append(f"- Other files in the release, not converted (file type: count, from the census inventory): {other}. "
                 'They stay available from the source repository.')
    if cfg.get('not_converted_note'):
        L.append('- ' + cfg['not_converted_note'])
    if report['formats_seen'].get('duplicates_across_entities'):
        L.append(f"- {report['formats_seen']['duplicates_across_entities']} recording(s) appear byte-identical under two "
                 'different subject/session folders of the release; each is kept once (first by path order), so its '
                 'true subject/session cannot be told from the release.')
    L.append(f"- Tasks (BIDS task labels): {', '.join(tasks)}.")
    if _v(row, 'device'):
        L.append(f"- Device (census): {row['device']}.")
    if _v(row, 'wavelengths'):
        L.append(f"- Wavelengths (census, nm): {row['wavelengths']}.")
    nsc = sum(1 for r in report['recordings'] if r.get('channels_from_source'))
    if cfg.get('signal_type'):
        L.append(f"- Signal type: {cfg['signal_type']}")
    elif nsc:
        L.append(f"- Signal type: channels.tsv type/units/status of {nsc} runs are those stated by the source BIDS "
                 'channels.tsv (the SNIRF dataType is kept as exported by the authors).')
    elif _v(row, 'units'):
        L.append(f"- Signal type (census): {row['units']}.")
    types = {}
    for r in report['recordings']:
        for k, v in (r.get('types') or {}).items():
            types[k] = types.get(k, 0) + v
    if types:
        if not nsc:
            L.append(f"- BIDS channel types in the converted files (channel count over all runs): {types}. "
                     'channels.tsv units are n/a unless the SNIRF file states a dataUnit.')
    L.append('')
    L.append('## Participants\n')
    cols = [c for c in part['header'] if c != 'participant_id']
    if cols:
        tail = (f" Columns {', '.join(cols)} come from the source participants.tsv or the recording file headers "
                f"({part['matched']} subjects).")
    elif cfg.get('participants_note') or cfg.get('participants_csv'):
        tail = ' Only participant_id is given as a column; see the notes below for what the release states about the participants.'
    elif part.get('source_rows'):
        tail = ' The source participants.tsv has no demographic columns, so only participant_id is given.'
    else:
        tail = ' No per-subject demographic table was found in the release, so only participant_id is given.'
    L.append(f"- participants.tsv lists the {report['subjects']} converted subjects." + tail)
    if cfg.get('participants_note'):
        L += ['- ' + x for x in cfg['participants_note']]
    else:
        for k, lab in (('participants_paper', 'participants'), ('age_range_paper', 'age range'),
                       ('age_mean_paper', 'mean age'), ('sex_split_paper', 'sex split'),
                       ('clinical_condition_paper', 'clinical condition')):
            if _v(row, k):
                q = str(row.get(k + '_src') or '').split(' | ')[-1].strip()
                if q.startswith('"'):    # only the quoted paper sentence (its scope as stated), never a bare number
                    L.append(f"- Paper text on {lab} (scope as stated in the paper, which may cover a subgroup or "
                             f"a larger sample than this release): {scrub(q[:260])}")
    for k, lab in (('age_range', 'age range'), ('sex_split', 'sex split'), ('population', 'population')):
        if k == 'age_range' and re.fullmatch(r'\s*0+(\.0+)?\s*-\s*0+(\.0+)?\s*', str(row.get(k) or '')):
            continue             # an all-zero age range is a placeholder of the source, not a value
        if cfg.get('participants_note') and k in ('age_range', 'sex_split'):
            continue             # the configured participant statement (with evidence) replaces census estimates
        if _v(row, k) and not _v(row, k + '_paper') and 'assumed' not in str(row.get(k)).lower():
            L.append(f"- Census value, {lab}: {row[k]} (source: {row.get(k.split('_')[0] + '_src') or 'census'}).")
    L.append('')
    L.append('## Conversion\n')
    if fmt == 'snirf':
        L.append('- SNIRF files were copied object by object (signals, time, probe, stimuli and auxiliary groups '
                 'unchanged). Only /nirs/metaDataTags was rewritten: SubjectID set to the BIDS label, MeasurementDate '
                 'reduced to year-month-01 (or set to unknown when the tag held no date), and tags outside a technical '
                 'allow-list (units, manufacturer, model, software version, measurement time of day) dropped.')
        nren = sum(1 for r in report['recordings'] if (r.get('edits') or {}).get('renamed_block'))
        if nren:
            L.append(f'- In {nren} files the single data block was named /nirs1 in the source; it is stored as /nirs '
                     '(the name SNIRF readers open), content unchanged.')
    elif fmt == 'nirs':
        L.append('- Homer .nirs files (MATLAB) were written to SNIRF 1.1: raw intensity `d` -> dataTimeSeries '
                 '(dataType 1), `t` -> time, SD.MeasList -> measurementList, SD.Lambda -> wavelengths, SD.SrcPos/DetPos '
                 '-> probe positions when non-zero, `s` onsets -> stim groups (CondNames when present). Durations are '
                 'not stored in Homer `s`, so events.tsv duration is n/a.')
    elif fmt == 'nirx':
        L.append('- NIRx exports (.hdr + .wl1/.wl2) were written to SNIRF 1.1: channels are the S-D-Mask pairs in '
                 'S-D-Key order, time = sample index / SamplingRate, events from the header marker table (or .evt '
                 'file); durations are n/a.')
    elif fmt == 'table':
        rd = cfg.get('reader', 'table')
        desc = {'shimadzu_txt': 'Shimadzu LABNIRS/FOIRE text exports', 'nirskit_mat': 'NIRS-KIT-style MATLAB structs',
                'homer_mat': 'Homer-format MATLAB files (.mat)', 'hitachi_csv': 'Hitachi ETG csv exports',
                'table': 'signal tables'}.get(rd, 'signal tables')
        hdr_pairs = any('pairs from the export header' in str(r.get('notes')) for r in report['recordings'])
        probe = ('Source/detector indices are the probe pairs listed in the export header; no positions are stored '
                 '(optodes n/a).') if hdr_pairs else \
            ('The tables carry no probe pair list, so source/detector indices are the channel numbers of the export '
             '(S<k>_D<k>), not optode identities; no positions are stored (optodes n/a).')
        L.append(f'- {desc} were written to SNIRF 1.1. Hemoglobin columns became processed channels (SNIRF dataType '
                 '99999 with dataTypeLabel HbO/HbR/HbT; BIDS types NIRSCWHBO/NIRSCWHBR, HbT as MISC); values are '
                 'unchanged. ' + probe + ' Event codes from the marker (or Task) column became stim groups.')
        if cfg.get('table_note'):
            L.append('- ' + cfg['table_note'])
    L.append('- Subject labels: plain source codes are kept; other source codes (names, initials, dates in folder '
             'names) are replaced by p###. The source-file -> BIDS mapping is kept by the depositor and not included.')
    L.append('- No signal was filtered, resampled, cropped or rescaled. The conversion was checked by re-reading every '
             'output SNIRF and comparing samples, time vector and channel list with the source file (all equal), and '
             'by counting events independently in the source.')
    nm = sum(1 for r in report['recordings'] if r.get('ok') and r.get('mne_ok'))
    L.append(f"- {nm} of {report['n_ok']} converted files open with mne.io.read_raw_snirf (MNE-Python).")
    L.append('- Original files are not included under sourcedata/ in this copy (they keep acquisition dates and '
             'source folder names that this copy removes); they remain available from the source repository.')
    notes = sorted({n for r in report['recordings'] for n in (r.get('notes') or [])})
    if notes:
        L.append('- Notes from the readers: ' + '; '.join(notes) + '.')
    L.append('')
    L.append('## Optode positions\n')
    dims = {r.get('pos_dim') for r in report['recordings'] if r.get('ok')}
    if dims == {2}:
        L.append('- The source files store a flat 2-D probe layout (z = 0 or 2-D arrays only). optodes.tsv gives x, y '
                 'of that layout with z n/a; these are layout coordinates, not anatomical positions.')
    elif dims == {0}:
        L.append('- The converted recording files carry no optode positions. Probe layouts or positions kept in other '
                 'files of the release (for example probeInfo.mat or layout files) are not converted; optodes.tsv '
                 'lists the optodes with n/a coordinates.')
    else:
        if any(r.get('coordsystem_from_source') for r in report['recordings']):
            L.append(f"- Positions stored in the source files were kept as they are (dimensions seen: {sorted(dims)}); "
                     'coordsystem.json carries the coordinate system stated by the source BIDS coordsystem.json.')
        elif cfg.get('coord_description'):
            L.append(f"- Positions stored in the source files were kept as they are (dimensions seen: {sorted(dims)}). "
                     f"Coordinate frame: {cfg['coord_description']}")
        else:
            L.append(f"- Positions stored in the source files were kept as they are (dimensions seen: {sorted(dims)}). "
                     'The coordinate frame is not stated in the files, so coordsystem.json says Other.')
    if _v(row, 'position_label'):
        L.append(f"- Census position class: {row['position_label']}.")
    L.append('')
    L.append('## Events\n')
    ne = sum(r.get('events_tsv') or 0 for r in report['recordings'] if r.get('ok'))
    L.append(f"- {ne} events over all runs, one events.tsv per run with events; trial_type is the stimulus name in the "
             'source file.')
    srct = sum(1 for r in report['recordings'] if r.get('events_from') == 'source_events_tsv')
    if srct:
        L.append(f'- For {srct} runs the source BIDS events.tsv was copied as is (it is the curated event list).')
    dup = sum((r.get('events_stats') or {}).get('duplicate_rows', 0) for r in report['recordings'] if r.get('events_from') != 'source_events_tsv')
    ph = sum((r.get('events_stats') or {}).get('placeholder_rows', 0) for r in report['recordings'] if r.get('events_from') != 'source_events_tsv')
    if dup:
        L.append(f'- {dup} stimulus rows repeat another row exactly (the source files carry duplicate stim groups, as '
                 'Homer3 exports do); each event is listed once in events.tsv. The SNIRF files keep the source stim groups.')
    if ph:
        L.append(f'- {ph} placeholder stimulus entries (a condition with no trials stored as a single 0) are not events '
                 'and are not listed.')
    if ne == 0:
        L.append('- The fNIRS files of this release carry no event markers.' +
                 (' ' + cfg['events_note'] if cfg.get('events_note') else ''))
    elif cfg.get('events_note'):
        L.append('- ' + cfg['events_note'])
    if _v(row, 'conditions'):
        L.append(f"- Condition labels found by the census: {row['conditions'][:400]}.")
    L.append('')
    gaps = []
    nsu = report.get('n_source_unusable') or 0
    if nsu:
        gaps.append(f"{nsu} source file(s) are unusable as released (no signal data, truncated or corrupt file; see the "
                    "error list below) and are not included")
    if report['n_fail'] - nsu:
        gaps.append(f"{report['n_fail'] - nsu} selected recordings could not be converted (see the depositor's conversion report)")
    if not pd:
        gaps.append('no associated paper identified')
    if not known(row.get('licence')) and not cfg.get('license'):
        gaps.append('no licence stated by the source')
    if cfg.get('known_gaps'):
        gaps += cfg['known_gaps']
    if gaps:
        L.append('## Known gaps\n')
        L += [f'- {g}.' for g in gaps]
        L.append('')
    txt = '\n'.join(L) + '\n'
    return ' '.join(w if ('http' in w or 'doi' in w.lower()) else scrub(w) for w in txt.split(' '))
