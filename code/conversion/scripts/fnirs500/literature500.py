"""Literature lane at larger scale (Europe PMC OA full text, fNIRS 2015-2026). Wraps scripts/fnirs/literature.py.

    python3 literature500.py search OUT
    python3 literature500.py fulltext OUT SHARD NSHARDS
    python3 literature500.py merge OUT

Differences from the bounded 1103 lane: no repository-name requirement (every OA fNIRS paper 2015-2026 with full text),
plus a brain-context "near-infrared spectroscopy" query and preprints. Cache: reads the previous lane's cache
(R/literature/cache) first, writes new bodies to OUT/cache.
"""
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'fnirs'))
import literature as L  # noqa: E402

OLD = Path('/voyager/ceph/groups/sdp190/bpinto/fnirs-discovery-20261103/literature/cache')
YEARS = ' AND PUB_YEAR:[2015 TO 2026]'
NIRS_BRAIN = ('("near-infrared spectroscopy" OR "near infrared spectroscopy" OR NIRS) AND (brain OR cortex OR cortical '
              'OR prefrontal OR cerebral OR hemodynamic OR haemodynamic OR neural OR cognitive OR infant OR hyperscanning)')
L.QUERIES = [L.STRICT + YEARS + ' AND OPEN_ACCESS:y AND HAS_FT:y',
             NIRS_BRAIN + YEARS + ' AND OPEN_ACCESS:y AND HAS_FT:y AND (HAS_DATA:y OR "data availability" OR '
             '"available" AND (osf OR zenodo OR figshare OR openneuro OR github OR mendeley OR dryad OR dataverse))',
             L.STRICT + YEARS + ' AND SRC:PPR',
             L.BROAD + ' AND ' + L.DESCRIPTOR + ' AND OPEN_ACCESS:y']
_orig = L.fetch


def fetch(url, cache_dir, retries_500=1):
    key = hashlib.sha256(url.encode()).hexdigest()
    old = OLD / (key + '.body')
    if old.exists() and '/search?' not in url:
        return 200, old.read_text(encoding='utf-8', errors='replace')
    return _orig(url, cache_dir, retries_500)


L.fetch = fetch

if __name__ == '__main__':
    cmd = sys.argv[1]
    {'search': lambda: L.search(sys.argv[2]), 'fulltext': lambda: L.fulltext(*sys.argv[2:5]),
     'merge': lambda: L.merge(sys.argv[2])}[cmd]()
