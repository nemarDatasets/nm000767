#!/usr/bin/env bash
# convert_gate.sh <plan id> <code snapshot dir> [limit]: convert one dataset and run its gates (inside a Job).
# Tree: R6/work/<id>/bids ; reports: R6/work/<id>/conv/{conversion_report,gate_report}.json ; status: R6/work/<id>/STATE
# An existing non-empty tree is moved aside (bids.prev-<ts>), never deleted. One converter at a time per dataset (LOCK dir).
set -uo pipefail
R6=/voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104
ROOT=/voyager/ceph/groups/sdp190/bpinto/ieeg-nemar-20261005
ID=$1; SNAP=$2; LIM=${3:-0}
W=$R6/work/$ID; T=$W/bids; C=$W/conv
mkdir -p $W
say(){ echo "$(date -u +%FT%TZ) ${JOB_NAME:-?} $*" | tee -a $W/STATE; }
mkdir $W/LOCK 2>/dev/null || { say "SKIP locked by $(cat $W/LOCK/owner 2>/dev/null)"; exit 5; }
echo "${JOB_NAME:-?} ${RUNNER_SLOT:-} $(date -u +%FT%TZ)" > $W/LOCK/owner
trap 'mv $W/LOCK $W/LOCK.released-$(date -u +%m%d%H%M%S)-$$ 2>/dev/null' EXIT
COMMIT=$(cat $SNAP/COMMIT)
if [ -e $R6/ALLOWED_SNAPS ] && ! grep -qx "$(basename $SNAP)" $R6/ALLOWED_SNAPS; then say "SKIP stale snapshot $(basename $SNAP)"; exit 6; fi
[ -e $W/NEMAR_ID ] && { say "HOLD: NEMAR_ID exists, not reconverting"; exit 4; }
TS=$(date -u +%m%d%H%M%S)
[ -d $T ] && { mv $T $W/bids.prev-$TS; say "moved previous tree to bids.prev-$TS"; }
[ -d $C ] && mv $C $W/conv.prev-$TS
mkdir -p $C
PY=$ROOT/env/bin/python
cd $SNAP/scripts
CFG=fnirs_bids/configs/$ID.json
say "CONVERT start commit=$COMMIT cfg=$([ -e $CFG ] && echo $CFG || echo none)"
timeout ${CONVERT_TIMEOUT:-14400} $PY -m fnirs_bids.convert --id $ID --out $T --work $C --config $CFG --commit $COMMIT --limit $LIM > $C/convert.log 2>&1; rc=$?
say "CONVERT rc=$rc $(tail -1 $C/convert.log | cut -c1-300)"
grep -q '^CONVERT_DONE' $C/convert.log || { say "STATE convert_failed"; exit 1; }
$PY -m fnirs_bids.gate --bids $T --work $C > $C/gate.log 2>&1; grc=$?
say "GATE rc=$grc $(tail -1 $C/gate.log | cut -c1-300)"
du -sb $C/stage 2>/dev/null | awk '{print "stage_bytes="$1}' >> $W/STATE
if grep -q '^GATE_OK' $C/gate.log; then say "STATE gated_ok"; exit 0; else say "STATE gate_failed"; exit 2; fi
