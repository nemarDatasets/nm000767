"""Pure helpers for the descriptive census columns (licence, access, people, places, ages, sex, setting, regions, files).
Every helper returns (value, provenance); '' means not found (the table writes 'unknown')."""
import csv
import json
import os
import re

# ------------------------------------------------------------------ licence
SPDX_URL = {
    'CC0-1.0': 'https://creativecommons.org/publicdomain/zero/1.0/',
    'PDDL-1.0': 'https://opendatacommons.org/licenses/pddl/1-0/', 'ODC-By-1.0': 'https://opendatacommons.org/licenses/by/1-0/',
    'ODbL-1.0': 'https://opendatacommons.org/licenses/odbl/1-0/', 'MIT': 'https://opensource.org/license/mit',
    'Apache-2.0': 'https://www.apache.org/licenses/LICENSE-2.0', 'GPL-3.0': 'https://www.gnu.org/licenses/gpl-3.0.html',
    'GPL-2.0': 'https://www.gnu.org/licenses/old-licenses/gpl-2.0.html', 'BSD-3-Clause': 'https://opensource.org/license/bsd-3-clause',
    'BSD-2-Clause': 'https://opensource.org/license/bsd-2-clause', 'Unlicense': 'https://unlicense.org/',
    'etalab-2.0': 'https://www.etalab.gouv.fr/licence-ouverte-open-licence',
}


def cc_url(spdx):
    m = re.match(r'CC-(BY(?:-NC)?(?:-SA|-ND)?)-(\d\.\d)$', spdx or '')
    return f'https://creativecommons.org/licenses/{m.group(1).lower()}/{m.group(2)}/' if m else ''


def spdx_from_text(x):
    """Licence string / URL -> SPDX-like id ('' when nothing recognisable)."""
    low = (x or '').strip().lower().replace('spdx:', '')
    if not low or low in ('unknown', 'none', 'n/a', 'notspecified', 'other', 'not specified', 'null', 'noassertion', 'other-closed'):
        return ''
    if 'etalab' in low:
        return 'etalab-2.0'
    if low in ('other-open', 'other-at', 'other-pd'):
        return 'other: ' + low
    if 'publicdomain/zero' in low or re.search(r'\bcc[- ]?0\b|cc-zero|cc0', low):
        return 'CC0-1.0'
    if 'public domain' in low or 'pddl' in low:
        return 'PDDL-1.0'
    if re.search(r'odc[- ]?by|opendatacommons.org/licenses/by', low):
        return 'ODC-By-1.0'
    if 'odbl' in low or 'open database' in low:
        return 'ODbL-1.0'
    ver = re.search(r'([1-4])\.0', low)
    v = ver.group(1) + '.0' if ver else '4.0'
    cc = re.search(r'creativecommons\.org/licenses/([a-z-]+)/(\d\.\d)', low)
    if cc:
        return 'CC-' + cc.group(1).upper() + '-' + cc.group(2)
    if re.search(r'cc[- ]?by|creative commons attribution|attribution', low):
        nc = re.search(r'\bnc\b|non[- ]?commercial', low)
        sa = re.search(r'\bsa\b|share[- ]?alike', low)
        nd = re.search(r'\bnd\b|no[- ]?deriv', low)
        return 'CC-BY' + ('-NC' if nc else '') + ('-SA' if sa else '-ND' if nd else '') + '-' + v
    for rx, lab in ((r'\bmit\b', 'MIT'), (r'apache', 'Apache-2.0'), (r'gpl\)?[- ]?v?3|general public license.{0,12}3', 'GPL-3.0'),
                    (r'gpl\)?[- ]?v?2|general public license.{0,12}2', 'GPL-2.0'), (r'bsd[- ]?3', 'BSD-3-Clause'), (r'bsd[- ]?2', 'BSD-2-Clause'), (r'unlicense', 'Unlicense')):
        if re.search(rx, low):
            return lab
    if 'custom' in low or 'see ' in low or 'terms' in low:
        return 'custom'
    return 'other: ' + x.strip()[:60]


def redistribution(spdx):
    if not spdx:
        return 'none stated'
    if spdx == 'other: other-open':
        return 'open (licence not named)'
    if spdx == 'custom' or spdx.startswith('other'):
        return 'custom'
    if '-NC' in spdx:
        return 'non-commercial' + ('; no-derivatives' if '-ND' in spdx else '')
    if '-ND' in spdx:
        return 'no-derivatives'
    return 'open'


def licence_info(dc_rights, native_rights, bids_licence, repo_licence):
    """(spdx, url, redistribution, provenance) from DataCite rightsList > native API > BIDS License > repository field."""
    for rights, src in ((dc_rights, 'DataCite rightsList'), (native_rights, 'repository API')):
        for r in rights or []:
            cand = r.get('id') or r.get('uri') or r.get('rights') or ''
            sp = spdx_from_text(cand) or spdx_from_text(r.get('rights') or '') or spdx_from_text(r.get('uri') or '')
            if sp and sp not in ('custom',) and not sp.startswith('other'):
                url = r.get('uri') if (r.get('uri') or '').startswith('http') else (SPDX_URL.get(sp) or cc_url(sp))
                return sp, url or SPDX_URL.get(sp) or cc_url(sp), redistribution(sp), src
    for txt, src in ((bids_licence, 'BIDS dataset_description License'), (repo_licence, 'repository licence field')):
        sp = spdx_from_text(txt)
        if sp:
            return sp, SPDX_URL.get(sp) or cc_url(sp), redistribution(sp), src
    for rights, src in ((dc_rights, 'DataCite rightsList'), (native_rights, 'repository API')):
        for r in rights or []:
            if r.get('rights') or r.get('uri'):
                return 'custom', r.get('uri') or '', 'custom', src + ': ' + (r.get('rights') or '')[:60]
    return '', '', 'none stated', ''


# ------------------------------------------------------------------ access
LOGIN_GROUPS = {'kaggle': 'login', 'hf': 'login'}


def access_level(group, access_field, ledger_ok, cid=''):
    a = (access_field or '').strip().lower()
    if group in LOGIN_GROUPS or cid.startswith(('kaggle:', 'hf:')):
        return 'login', 'repository requires an account'
    if a in ('restricted', 'gated', 'embargoed', 'public_metadata_only', 'partly_restricted'):
        return 'restricted', f'repository access field ({a})'
    if a in ('open', 'public'):
        return 'open', 'repository access field'
    if ledger_ok:
        return 'open', 'downloaded without credentials'
    return '', ''


# ------------------------------------------------------------------ people / places
COUNTRIES = {
    'US': r'united states|\busa\b|u\.s\.a|\bus\b|california|massachusetts|new york|pennsylvania|texas|maryland|michigan|ohio|harvard|stanford|yale|mit\b|boston|washington university|university of [a-z]+ (?:at|in) ',
    'GB': r'united kingdom|\buk\b|england|scotland|wales|london|oxford|cambridge|birkbeck|ucl\b|university college london|edinburgh|glasgow',
    'DE': r'germany|deutschland|berlin|munich|münchen|tübingen|tuebingen|heidelberg|hamburg|leipzig|max planck|charit',
    'CN': r'china|beijing|shanghai|guangzhou|shenzhen|wuhan|hangzhou|nanjing|chinese academy|tsinghua|peking|zhejiang|fudan',
    'JP': r'japan|tokyo|kyoto|osaka|hokkaido|tohoku', 'KR': r'korea|seoul|daejeon|kaist', 'CA': r'canada|toronto|montreal|mcgill|vancouver|ontario|quebec|alberta|ottawa',
    'FR': r'france|paris|lyon|inserm|cnrs|sorbonne|grenoble|marseille', 'IT': r'italy|italia|milan|milano|rome|roma|padova|padua|bologna|turin|torino|trento',
    'NL': r'netherlands|amsterdam|utrecht|nijmegen|radboud|leiden|delft|maastricht|groningen|tilburg|twente|eindhoven', 'ES': r'spain|españa|madrid|barcelona|valencia|granada',
    'CH': r'switzerland|zurich|zürich|eth\b|geneva|lausanne|epfl|basel|bern', 'AT': r'austria|vienna|wien|graz|innsbruck|salzburg', 'BE': r'belgium|leuven|ghent|gent|brussels|antwerp',
    'AU': r'australia|sydney|melbourne|brisbane|queensland|monash|adelaide|perth', 'NZ': r'new zealand|auckland|otago|wellington', 'SG': r'singapore|nanyang|\bntu\b|\bnus\b',
    'TW': r'taiwan|taipei', 'HK': r'hong kong', 'IN': r'\bindia\b|delhi|mumbai|bangalore|bengaluru|iit\b|chennai', 'BR': r'brazil|brasil|são paulo|sao paulo|rio de janeiro',
    'SE': r'sweden|stockholm|karolinska|uppsala|lund|gothenburg', 'NO': r'norway|oslo|bergen|trondheim|ntnu', 'DK': r'denmark|copenhagen|aarhus', 'FI': r'finland|helsinki|aalto|turku|tampere',
    'PL': r'poland|warsaw|krakow|kraków', 'PT': r'portugal|lisbon|lisboa|porto|coimbra', 'IE': r'ireland|dublin|galway|cork', 'IL': r'israel|tel aviv|jerusalem|haifa|technion|weizmann',
    'TR': r'turkey|türkiye|istanbul|ankara', 'RU': r'russia|moscow|saint petersburg', 'IR': r'\biran\b|tehran', 'MX': r'mexico', 'CL': r'chile|santiago', 'AR': r'argentina|buenos aires',
    'ZA': r'south africa|cape town|johannesburg', 'SA': r'saudi arabia|riyadh|kaust', 'AE': r'united arab emirates|abu dhabi|dubai|khalifa', 'QA': r'qatar|doha', 'MY': r'malaysia|kuala lumpur',
    'TH': r'thailand|bangkok', 'PK': r'pakistan|islamabad|lahore', 'GR': r'greece|athens', 'CZ': r'czech|prague', 'HU': r'hungary|budapest', 'EE': r'estonia|tartu',
}
COUNTRY_RXC = [(k, re.compile(v, re.I)) for k, v in COUNTRIES.items()]


def countries_from_text(affils):
    out = []
    for a in affils:
        for cc, rx in COUNTRY_RXC:
            if rx.search(a or '') and cc not in out:
                out.append(cc)
                break
    return out


def people(dc, native, oa_dataset, oa_paper, bids_desc):
    """(creators, institution, countries, provenance dict)."""
    prov = {}
    creators, affils = [], []
    for src, block in (('DataCite', dc), ('repository API', native)):
        if block and block.get('creators'):
            creators = [c.get('name') for c in block['creators'] if c.get('name')]
            affils = [a for c in block['creators'] for a in (c.get('affiliation') or []) if a]
            prov['creators'] = src
            break
    if not creators and bids_desc.get('Authors'):
        creators = [str(a) for a in bids_desc['Authors'] if a][:40]
        prov['creators'] = 'BIDS dataset_description Authors'
    if not creators and oa_dataset and oa_dataset.get('authors'):
        creators, prov['creators'] = oa_dataset['authors'], 'OpenAlex (dataset)'
    if not creators and oa_paper and oa_paper.get('authors'):
        creators, prov['creators'] = oa_paper['authors'], 'OpenAlex (paper authors)'
    inst = ''
    for src, lst in (('DataCite affiliation', affils), ('OpenAlex (dataset)', (oa_dataset or {}).get('institutions')),
                     ('OpenAlex (paper)', (oa_paper or {}).get('institutions'))):
        if lst:
            inst, prov['institution'] = lst[0], src
            break
    countries = []
    for src, lst in (('OpenAlex (dataset)', (oa_dataset or {}).get('countries')), ('OpenAlex (paper)', (oa_paper or {}).get('countries'))):
        if lst:
            countries, prov['country'] = list(lst), src
            break
    if not countries and affils:
        countries = countries_from_text(affils)
        if countries:
            prov['country'] = 'affiliation text'
    return creators, inst, countries, prov


# ------------------------------------------------------------------ participants
NUM = r'(\d{1,3}(?:\.\d+)?)'
AGE_RANGE = re.compile(r'(?i)(?:aged?|age range(?: of)?|ages?|between|from)\s*(?:of\s*|from\s*|between\s*|:\s*)?' + NUM + r'\s*(?:-|–|—|to|and)\s*' + NUM + r'\s*(?:years?|yrs?|y\b|months?|weeks?)?')
AGE_MEAN = re.compile(r'(?i)(?:mean|average|m)\s*(?:age)?\s*(?:=|:|of|was|is)?\s*' + NUM + r'\s*(?:±|\+/-|\(sd|, sd|sd\s*=)?\s*(?:' + NUM + r')?\s*(?:years?|yrs?|y\b|months?)?')
AGE_MEAN2 = re.compile(r'(?i)(?:age|aged)[^.;]{0,25}?(?:mean|m)\s*(?:=|:)?\s*' + NUM)
SEX_F = re.compile(r'(?i)(\d{1,4})\s*(?:\(\s*\d+(?:\.\d+)?\s*%\s*\)\s*)?(?:females?|women|girls|f\b)')
SEX_M = re.compile(r'(?i)(\d{1,4})\s*(?:\(\s*\d+(?:\.\d+)?\s*%\s*\)\s*)?(?:males?|men|boys|m\b)')


def age_from_text(text):
    s = text or ''
    rng = ''
    for m in AGE_RANGE.finditer(s):
        a, b = float(m.group(1)), float(m.group(2))
        if 0 <= a < b <= 110:
            unit = 'months' if re.search(r'(?i)month', m.group(0)) else ('weeks' if re.search(r'(?i)week', m.group(0)) else 'years')
            rng = f'{m.group(1)}-{m.group(2)} {unit}'
            break
    mean = ''
    for rx in (AGE_MEAN2, AGE_MEAN):
        for m in rx.finditer(s):
            ctx = s[max(0, m.start() - 40): m.end() + 10].lower()
            v = float(m.group(1))
            if 'age' in ctx and 0 < v < 110:
                mean = m.group(1)
                break
        if mean:
            break
    return rng, mean


def sex_from_text(text):
    s = text or ''
    f = [int(m.group(1)) for m in SEX_F.finditer(s)]
    mm = [int(m.group(1)) for m in SEX_M.finditer(s)]
    f = [x for x in f if 0 < x < 3000]
    mm = [x for x in mm if 0 < x < 3000]
    if f and mm:
        return f'{f[0]} F / {mm[0]} M'
    if f:
        return f'{f[0]} F'
    if mm:
        return f'{mm[0]} M'
    return ''


def parse_participants_file(text):
    """(ages, sex counts) from a participants.tsv / csv."""
    delim = '\t' if text.count('\t') >= text.count(',') else ','
    rows = list(csv.DictReader(text.splitlines(), delimiter=delim))
    ages, sex = [], {}
    for r in rows:
        for k, v in r.items():
            kl = (k or '').strip().lower()
            if kl.startswith('age'):
                try:
                    a = float(v)
                    if 0 <= a < 120:
                        ages.append(a)
                except (TypeError, ValueError):
                    pass
            if kl in ('sex', 'gender'):
                x = (v or '').strip().upper()[:1]
                if x in ('F', 'M', 'W'):
                    x = 'F' if x in ('F', 'W') else 'M'
                    sex[x] = sex.get(x, 0) + 1
    return ages, sex


# ------------------------------------------------------------------ setting / regions
SETTING = [('MRI scanner', r'\bfmri\b|mri scanner|inside the scanner|simultaneous fmri'),
           ('clinical (bedside/ICU/hospital)', r'\bicu\b|intensive care|bedside|hospital|operating room|surgery|anesthes|anaesthes|neonatal unit|nicu'),
           ('mobile/wearable', r'mobile|wearable|portable|wireless|outdoor|real[- ]world|walking|gait|treadmill|cycling|free[- ]living|ambulatory'),
           ('naturalistic', r'naturalistic|real[- ]life|classroom|school|home[- ]based|at home|free (?:play|interaction|conversation)|museum|concert|driving|flight simulator|simulator')]
SETTING_RXC = [(k, re.compile(v, re.I)) for k, v in SETTING]


def recording_setting(text):
    hits = [k for k, rx in SETTING_RXC if rx.search(text or '')]
    if hits:
        return '; '.join(hits), 'text keywords'
    return 'lab (assumed)', 'no mobile/naturalistic/clinical terms in text'


REGIONS = [('prefrontal', r'prefrontal|\bpfc\b|dlpfc|vlpfc|mpfc|ofc\b|orbitofrontal|forehead|frontopolar'),
           ('frontal', r'\bfrontal (?:cortex|lobe|areas?|regions?)|inferior frontal|\bifg\b|broca'),
           ('motor/sensorimotor', r'motor cortex|sensorimotor|\bm1\b|premotor|supplementary motor|\bsma\b|precentral|somatosensory'),
           ('temporal', r'temporal (?:cortex|lobe|areas?|regions?)|superior temporal|\bstg\b|auditory cortex|temporo'),
           ('parietal', r'parietal|\bipl\b|\btpj\b|temporo[- ]?parietal|angular gyrus|supramarginal'),
           ('occipital/visual', r'occipital|visual cortex|primary visual'),
           ('whole head', r'whole[- ]head|whole[- ]brain|full[- ]head|high[- ]density|\bhd[- ]dot\b')]
REGION_RXC = [(k, re.compile(v, re.I)) for k, v in REGIONS]


def brain_regions(text, n_channels=None):
    hits = [k for k, rx in REGION_RXC if rx.search(text or '')]
    if hits:
        return '; '.join(hits), 'text keywords'
    return '', ''


# ------------------------------------------------------------------ files
CHECKSUM_FILE = re.compile(r'(?i)(md5|sha1|sha256|sha512|checksum)')
CHECKSUM_REPOS = {'zenodo': 'md5 in repository API', 'figshare': 'md5 in repository API', 'figshare_collection': 'md5 in repository API',
                  'dataverse': 'md5 in repository API', 'dryad': 'sha256/md5 in repository API', 'osf': 'md5/sha256 in repository API',
                  'openneuro': 'git-annex keys (SHA256)', 'dandi': 'sha256 in repository API', 'physionet': 'SHA256SUMS.txt'}


def checksums(group, exts, names, verified_files):
    if verified_files:
        return 'yes', f'repository checksums verified for {verified_files} files at download'
    if any(CHECKSUM_FILE.search(e or '') for e in exts) or any(CHECKSUM_FILE.search(os.path.basename(n)) for n in names):
        return 'yes', 'checksum file in the deposit'
    if group in CHECKSUM_REPOS:
        return 'yes', CHECKSUM_REPOS[group]
    return 'no', 'no checksum file and none in the repository API'


def events_available(res, summ):
    recs = res.get('recordings') or []
    if any(r.get('conditions') or r.get('n_events') or r.get('n_conditions') for r in recs):
        return 'yes', 'stim/markers inside the recordings'
    if (res.get('kind_counts') or {}).get('events') or res.get('events_types'):
        return 'yes', 'BIDS events.tsv'
    ex = res.get('exts') or {}
    if any(ex.get(k) for k in ('evt', 'tri', 'mrk', 'vmrk', 'eve')):
        return 'yes', 'event/trigger files (.evt/.tri/.mrk)'
    if recs:
        return 'no', 'none found in the opened recordings'
    return '', ''


def bids_compliant(res, bids_desc):
    if bids_desc.get('BIDSVersion'):
        return 'yes', f"dataset_description.json BIDSVersion {bids_desc.get('BIDSVersion')}"
    paths = [r.get('path', '') for r in res.get('recordings') or []] + [s.get('path', '') for s in res.get('sidecars') or []]
    if res.get('sidecars') or any(re.search(r'(^|[/!])sub-[^/]+/(ses-[^/]+/)?nirs/', p) for p in paths):
        return 'partial', 'BIDS layout (sub-*/nirs) without dataset_description BIDSVersion'
    if res.get('state') == 'measured':
        return 'no', 'no BIDS layout in the files'
    return '', ''


def read_dataset_description(target_dir):
    """Top-level (or one level down) dataset_description.json of a downloaded record; {} when absent."""
    if not target_dir or not os.path.isdir(target_dir):
        return {}
    cands = [os.path.join(target_dir, 'dataset_description.json')]
    try:
        for d in sorted(os.listdir(target_dir))[:50]:
            cands.append(os.path.join(target_dir, d, 'dataset_description.json'))
    except OSError:
        pass
    for p in cands:
        if os.path.isfile(p):
            try:
                return json.load(open(p, errors='replace'))
            except Exception:  # noqa: BLE001
                return {'_unreadable': True}
    return {}


def short_description(*texts, n=300):
    for t in texts:
        t = re.sub(r'<[^>]+>', ' ', t or '')
        t = re.sub(r'\s+', ' ', t).strip()
        if len(t) >= 30:
            return t[:n].rsplit(' ', 1)[0] + ('...' if len(t) > n else '')
    return ''
