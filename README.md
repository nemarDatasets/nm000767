[![DOI](https://img.shields.io/badge/DOI-10.82901%2Fnemar.nm000767-blue)](https://doi.org/10.82901/nemar.nm000767)

# Hemispheric asymmetries in repetition enhancement and suppression effects in the newborn brain

fNIRS of repetition enhancement and suppression to ABB and ABC speech sequences in newborns (Bouchon et al. 2015).

[![Paper DOI](https://img.shields.io/badge/Paper%20DOI-10.1371%2Fjournal.pone.0140160-blue)](https://doi.org/10.1371/journal.pone.0140160)

NEMAR copy of a public fNIRS data release, converted to BIDS-NIRS (BIDS 1.10, SNIRF). Please cite the original release.

## Original description (repository metadata, shortened)

Raw data for PONE-D-14-28355R1 This figshare file contains the raw data underlying the study in the manuscript entitled "Hemispheric asymmetries in repetition enhancement and suppression effects in the newborn brain" sumitted to PlosOne by Bouchon, Nazzi and Gervain. Please find enclosed NIRS*.csv [...]


## Citation and contact

Bouchon, Camillia, Nazzi, Thierry, Gervain, Judit. "Hemispheric asymmetries in repetition enhancement and suppression effects in the newborn brain". https://figshare.com/articles/dataset/Raw_data_for_PONE_D_14_28355R1/1406984. This deposit is a signal-identical BIDS conversion of that release.

## Source

- Repository: figshare (figshare:1406984)
- Dataset DOI: https://doi.org/10.6084/m9.figshare.1406984.v2
- URL: https://figshare.com/articles/dataset/Raw_data_for_PONE_D_14_28355R1/1406984
- Authors (from the source dataset description; the repository account list differs): Bouchon, Camillia; Nazzi, Thierry; Gervain, Judit
- Publication year: 2015
- Licence stated by the source: CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/legalcode)
- Associated paper: doi:10.1371/journal.pone.0140160 (Hemispheric Asymmetries in Repetition Enhancement and Suppression Effects in the Newborn Brain) [paper link (confirmed, reverse;title)]


## Licence and ethics status (2026-12-02)

- Licence recorded for this deposit: CC-BY-4.0 (matching the CC-BY-4.0 licence stated on the pinned Figshare v2 source record, doi:10.6084/m9.figshare.1406984.v2).
- Ethics approvals recorded in dataset_description.json: The CERES (Comité d ’Evaluation des Projets de Recherche en Santé) has approved this study under the approval nr. 2011-13-2.; has approved this study under the approval nr. 2011-13-2.


## At a glance

- 24 participant(s); 24 SNIRF recording(s); task(s): abbabc; device (sidecar): NIRx NIRScout 816; sampling 10.0 Hz (conversion is signal-identical; details in Conversion below).

## Contents of this copy

- Recordings converted: 24 of 24 selected (table files in the release); subjects: 24; total duration: 5.919 h.
- fNIRS recording files found by the census, by format: {'table': 24}. Only the table files were converted.
- Other files in the release, not converted (file type: count, from the census inventory): {'csv': 24}. They stay available from the source repository.
- All 24 csv files of the release are converted; the release holds no other files.
- Tasks (BIDS task labels): abbabc.
- BIDS channel types in the converted files (channel count over all runs): {'NIRSCWAMPLITUDE': 1152}. channels.tsv units are n/a unless the SNIRF file states a dataUnit.

## Participants

- participants.tsv lists the 24 converted subjects. No per-subject demographic table was found in the release, so only participant_id is given.
- Paper text on participants (scope as stated in the paper, which may cover a subgroup or a larger sample than this release): "An additional 23 infants were tested, but their data were excluded due to the infant becoming awake or fussy and failing to complete the procedure (11) includin"
- Paper text on age range (scope as stated in the paper, which may cover a subgroup or a larger sample than this release): "Twenty-four full-term, healthy neonates (ranging in age from 1 to 3 days, mean age: 1.8 days;"
- Paper text on mean age (scope as stated in the paper, which may cover a subgroup or a larger sample than this release): "Twenty-four full-term, healthy neonates (ranging in age from 1 to 3 days, mean age: 1.8 days;"

## Conversion

- signal tables were written to SNIRF 1.1. The released columns are raw light intensities, and they became CW amplitude channels: SNIRF dataType 1 (continuous-wave amplitude) for all 48 channels of every file (24 channels x 2 wavelengths, 760 and 850 nm), BIDS channel type NIRSCWAMPLITUDE in channels.tsv; values are unchanged. The exported recordings are raw light intensity, not processed haemoglobin: the release holds no HbO/HbR values and none were computed here. The tables carry no probe pair list, so source/detector indices are the channel numbers of the export (S<k>_D<k>), not optode identities; no positions are stored (optodes n/a). Event codes from the Mark column became stim groups.
- NIRx NIRScout 816 recordings exported in a Hitachi ETG-style csv template: 40 header lines ending with 'Data', then a header row 'Probe1,CH1(760.0),CH1(850.0),...,CH24(850.0),Mark,Time,BodyMovement,RemovalMark,PreScan' and one row per sample. Columns CH<k>(<wavelength>) are raw light intensities (unit not stated) for 24 channels x 2 wavelengths. The Hitachi probe layout fields of the template (Mode 3x3, Wave[nm] 695,830, Age, Date) do not describe this NIRScout montage and are not used, so source/detector indices are the channel numbers.
- Subject labels: day-level dated source codes are replaced by synthetic BIDS labels (`sub-p001`..`sub-p024`). The raw source-code crosswalk (`sourcedata/subject_map.tsv`) is omitted from this public release so neonatal BIDS labels are not linked to day-level dated source codes.
- No signal was filtered, resampled, cropped or rescaled. The conversion was checked by re-reading every output SNIRF and comparing samples, time vector and channel list with the source file (all equal), and by counting events independently in the source.
- Notes from the readers: signal table without a probe layout: source/detector indices are the table channel numbers; time = sample index / 10 Hz (file header 'Sampling Period[s],0.1' (all 24 files); the Time column steps 0.1 s).

## Optode positions

- The converted recording files carry no optode positions. Probe layouts or positions kept in other files of the release (for example probeInfo.mat or layout files) are not converted; optodes.tsv lists the optodes with n/a coordinates.
- Census position class: (e) none.

## Events

- 6912 events over all runs, one events.tsv per run with events; trial_type is the stimulus name in the source file.
- Events come from the Mark column. Per the figshare description, each word (CVCVCV stimulus) is marked twice, at its onset and at its offset, with the same code: ABC blocks: 4 = 1st word (block onset), 1 = words 2-5, 5 = 6th word (block end); ABB blocks: 6 = 1st word (block onset), 2 = words 2-5, 7 = 6th word (block end). trial_type is the raw Mark code; onset and offset marks are both kept as separate rows (duration n/a), so each word appears as two consecutive rows with the same code (24 blocks x 6 words x 2 marks = 288 rows per recording). Onsets are relative to the first data row, which the source Time column labels 0:00.1.

## Known gaps

- sampling: the export header states 0.1 s (10 Hz) and the Time column steps 0.1 s; the paper states acquisition at 10.417 Hz. The converted files use the exported 10 Hz.
- no source/detector pairs or optode positions in the release (the Hitachi template's 3x3 layout is not the NIRScout montage): S<k>_D<k> = channel k; the paper states 4 sources and 5 detectors per hemisphere (8 sources, 10 detectors), so the optode counts in nirs.json (24/24) are channel placeholders.
- intensity unit not stated.
- the Hitachi template header fields (patient Age 'Xd', Date 2009-03, Wave[nm] 695,830) are placeholders and are not converted.
- BodyMovement, RemovalMark and PreScan columns are not converted.
- word onset and offset marks are not paired into events with durations (both kept as rows).
- 5 of 24 source files carry a 'modif' suffix (depositor-modified; the nature of the change is not stated); they are converted as released.

## Source data, code and quality checks (version 1.0.1)

- sourcedata/: source provenance notes (`sourcedata/README`), source licence (`sourcedata/LICENCE-source.txt`), hash-only exclusion list (`sourcedata/figshare_1406984/EXCLUDED.tsv`), and plain text of the open-access paper (`sourcedata/paper/10.1371_journal.pone.0140160.txt`). All 24 raw CSV source files, `figshare_1406984/MANIFEST.tsv`, and `sourcedata/subject_map.tsv` are omitted so no day-level dated neonatal source codes or filenames are retained in this public release; the pinned Figshare v2 release (`doi:10.6084/m9.figshare.1406984.v2`) remains cited.
- code/: the conversion code and inputs used for this copy, run.sh to reproduce it from sourcedata/, review and gate reports.
- code/processing/: one-command fNIRS processing (`python code/processing/fnirs_pipeline.py --config code/processing/config.py`), see code/processing/README.
- code/qc/: unit check OK; channel layout CONSISTENT, 2 outlier recordings.
- sourcedata/paper/10.1371_journal.pone.0140160.txt: plain text of the open-access paper (CC-BY; see sourcedata/paper/LICENSE.txt). The PDF is not included in this copy; the paper is cited by DOI.

## Paper and verification

- Paper: Camillia Bouchon (first author) (2015). Hemispheric Asymmetries in Repetition Enhancement and Suppression Effects in the Newborn Brain. PLoS ONE. https://doi.org/10.1371/journal.pone.0140160
- Association with this dataset: confirmed (data statement: data on Figshare doi 10.6084/m9.figshare.1406984 / deposit ReferencesAndLinks https://doi.org/10.6084/m9.figshare.1406984.v2 and doi 10.1371/jou [...]; N: 24 neonates analysed (23 more tested and excluded) / deposit 24 sub-* folders, 24 recordings; task: ABB vs ABC repetition grammars (speech sequences) / deposit TaskName abbabc; device: NIRScout 816 (NIRx), 760/850 nm, 10.417 Hz; 4 sources and 5 detectors per hemisphere, 24 channels / deposit 10 Hz export, 760/850 nm, 24 channels (table [...]; authors: Bouchon C, Nazzi T, Gervain J (PLOS ONE) / deposit Authors: Bouchon, Camillia; Nazzi, Thierry; Gervain, Judit).
- Checked against this deposit at commit 5c0ed1049d72 (match in code/paper_match/match.json; every fact with deposit value, paper value, verdict, quote and source/page in code/paper_match/MATCH.md).
- Copy in this deposit: sourcedata/paper/10.1371_journal.pone.0140160.txt (CC-BY; see sourcedata/paper/LICENSE.txt). The PDF is not included.
- Agrees (4): device.wavelengths_nm (760, 850); device.sampling_rate_hz (10.417); placement.n_channels (24); participants.n (24).
- Filled in from the paper (4): CapManufacturer = EasyCap in *_nirs.json (24 files) (doi:10.1371/journal.pone.0140160, page 6, paragraph 39); Manufacturer = NIRx in *_nirs.json (24 files) (doi:10.1371/journal.pone.0140160, page 6, paragraph 39); ManufacturersModelName = NIRScout 816 in *_nirs.json (24 files) (doi:10.1371/journal.pone.0140160, page 6, paragraph 39); EthicsApprovals = The CERES (Comité d ’Evaluation des Projets de Recherche en Santé) has approved this study under the approval nr. 2011-1 [...] in dataset_description.json (doi:10.1371/journal.pone.0140160, page 5, paragraph 31).
- Stated by the paper, not in the BIDS metadata of this deposit (documented in MATCH.md, not written into data or participant files) (6): placement.sd_distance_mm (30); placement.regions (left and right temporal areas, left and right frontal areas, fronto-temporal are [...]); participants.age_mean (1.8); participants.age_range (1, 3); participants.age_unit (days); participants.population (infants).
- Disagrees (2): placement.n_sources: deposit 24, paper 8; placement.n_detectors: deposit 24, paper 10. The data were kept; see Known issues.
- Ethics (paper): "The CERES (Comité d ’Evaluation des Projets de Recherche en Santé) has approved this study under the approval nr. 2011-13-2." "has approved this study under the approval nr. 2011-13-2" (doi:10.1371/journal.pone.0140160, page 5, paragraph 31); consent: "All parents of infants gave informed written consent prior to beginning the experiment.".

## Known issues

- Paper/report check, placement.n_sources: the paper states 8 (doi:10.1371/journal.pone.0140160, page 6, paragraph 39); the deposited data show 24 (match note: 4 sources per hemisphere). The data were kept as released (raw data are the reference).
- Paper/report check, placement.n_detectors: the paper states 10 (doi:10.1371/journal.pone.0140160, page 6, paragraph 39); the deposited data show 24 (match note: 5 detectors per hemisphere). The data were kept as released (raw data are the reference).
## SNIRF container notes
- Optode positions are stored as NaN in the SNIRF probe: the conversion kept only positions stored inside the original recording files, and these carried none (earlier versions of these files held zeros, which are not positions). Positions kept elsewhere in the original release (for example probe or layout files) may still be recovered.
- All 24 files open with `mne.io.read_raw_snirf` (MNE-Python 1.13.2) and pass the pysnirf2 validator; the data arrays are identical to the previous version.
