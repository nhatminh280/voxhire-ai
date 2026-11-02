# STT benchmark on public Vietnamese data

Data preparation for choosing an STT for Vietnamese interview speech with English IT terms.
Sources checked on 2026-11-02. Separate venv, not shared with `ai-services/requirements*.txt`.

```bash
cd ai-services/evaluation/stt
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests -q
.venv/bin/python prepare.py   # ~6 min; downloads ~2 GB (ViMedCSS) + ~0.7 GB (MUSAN noise), writes ~150 MB
```

Needs `ffmpeg` in PATH. Output: `data/<set>/{clean,noisy,badmic}/*.wav` (16 kHz mono, gitignored),
`manifest.ids.jsonl` (committed, ids only: no transcripts or term lists), `manifest.jsonl` and
`manifest.gigaspeech2.jsonl` (full text, **local only**, gitignored). Rebuild the text manifests with `prepare.py`
(same seed gives the same ids).

## Sources

| Set | Source | Access | Licence | Notes |
|---|---|---|---|---|
| ViMedCSS (test) | `tensorxt/ViMedCSS` on Hugging Face (arXiv 2602.12911) | Open, not gated, no token | CC-BY-4.0 per the dataset card (card tells users to verify usage rights before redistribution or commercial use; audio comes from YouTube, "research purposes only") | Test = 1,614 utterances, 3.39 h. Every utterance has a code-switch term list (`cs_terms_list`); no per-span timestamps |
| GigaSpeech 2 (vi, test) | `speechcolab/gigaspeech2`, files `data/vi/test.tar.gz` (1.47 GB) + `data/vi/test.tsv` | **Gated (auto)**: HF account, form (name, email, organisation, address), two checkboxes, plus `HF_TOKEN` | Repo tag says `apache-2.0`, but the access terms say **non-commercial research and education only**; SpeechColab does not own the audio copyright; an employee of a for-profit company binds the employer too | **Not downloaded** (no token). See "What the user must do" |
| MUSAN noise | OpenSLR 17 (`openslr.org/resources/17/musan.tar.gz`, 11 GB, open). Used the HF mirror `corypaik/musan`, config `noise` (930 files, ~700 MB, not gated) | Open | CC BY 4.0 (mirror card; MUSAN itself is CC BY 4.0; noise comes from Freesound and SoundBible, per-file licences are under `licenses/noise/` in the mirror) | The official tar.gz lists `music/` first, so the noise part cannot be fetched alone; the mirror avoids an 11 GB download |

Caveats:
- ViMedCSS `en_spans` are annotator-marked "code-switch terms", many of them loanwords, transliterations
  or proper names (e.g. `Warburg`), not strictly English. The domain is medical, not IT.
- ViMedCSS clips are cut at whole seconds (1-17 s in this sample).
- MUSAN noise has no per-file labels, so **keyboard typing cannot be picked out**; no-speech clips are
  silence plus random MUSAN noise. Some MUSAN noise files may contain voices; not listened to.
- GigaSpeech 2 source text is already normalised (uppercase, no punctuation, numerals spelled out).
- Transcripts are not committed: the ViMedCSS card says to verify usage rights before redistribution and the company is for-profit;
  GigaSpeech 2 terms are non-commercial. Only `manifest.ids.jsonl` is in git.

## What the user must do to enable GigaSpeech 2

1. Log in to Hugging Face, open https://huggingface.co/datasets/speechcolab/gigaspeech2, fill the form,
   tick both boxes, submit (auto-approved). Read the terms: non-commercial only; the company is a for-profit
   company, so confirm that an internal benchmark is acceptable.
2. Create a read token (Settings > Access Tokens) and `export HF_TOKEN=...` (the script reads only this env var; the public ViMedCSS and MUSAN calls pass `token=False`, so no token and no
   `~/.cache/huggingface/token` is used there; never write the token to the repo).
3. `.venv/bin/python prepare.py --sets gigaspeech2` (downloads 1.47 GB). **The GigaSpeech 2 path has never been run**:
   it assumes `test.tsv` is `<id>\t<text>` and the tar holds `<id>.wav`; adjust `load_gigaspeech2` if not.

## Sampling and degraded variants

- Seed 13, 100 utterances per set (candidates sorted by `source_id` before drawing). Full manifest fields (`manifest.ids.jsonl` keeps only the non-text ones): `id`, `set`,
  `source_id`, `text` (raw, not normalised), `duration_s` (measured from the wav), `en_spans`, plus `snr_db`,
  `noise_id`, `noise_offset`.
- `noisy`: MUSAN noise mixed at SNR 5 or 10 dB, alternating by utterance order (5, 10, 5, ...); SNR is over
  whole-utterance power. Noise file and cut position are fixed by seed; short noise is looped.
- `badmic`: from `clean`; band-pass 300-3400 Hz (ffmpeg highpass/lowpass), mp3 32 kbps (libmp3lame), decoded to 16 kHz wav.
- `nonspeech`: 40 clips of 5-20 s, clean only: 5 digital silence, 5 hiss at -60 dBFS, 30 MUSAN noise.
- Degraded ids are `<id>__noisy` and `<id>__badmic`; `prepare.reference_id()` maps back to the reference id.
- Scoring normalisation: `normalize.normalize()` (NFC, lowercase, strip punctuation, keep tone marks, whitespace split).
  Apostrophes are dropped (`API's` becomes `apis`); `3.5` becomes `3 5`.

## Run Groq, score, report

```bash
.venv/bin/python run_groq.py --config groq-turbo --mode plain --dry-run   # cost estimate (10 s minimum per request)
.venv/bin/python run_groq.py --config groq-turbo --mode plain             # also groq-v3, vocab; resumes if interrupted
.venv/bin/python score.py                                                 # runs/scores.json
.venv/bin/python report.py --date 2026-11-02 --notes notes.md             # ../__document__/stt-benchmark/ket-qua-<date>.md
```

`runs/` (raw outputs and prompts built from dataset terms) is gitignored. The key is read from the repo-root `.env` and never printed.

## Run Kaggle (faster-whisper) and Azure

- Kaggle: `.venv/bin/python pack_kaggle.py` builds `kaggle_bundle.zip` (gitignored; holds transcripts, keep the Kaggle Dataset **private**),
  then run `kaggle_faster_whisper.ipynb` on a T4. Step by step in Vietnamese: `KAGGLE.md`.
- Azure: `export AZURE_SPEECH_KEY=... AZURE_SPEECH_REGION=...`, then `run_azure.py --mode plain --dry-run` and without `--dry-run`
  (price 1.00 USD per audio hour, see the comment in `run_azure.py`; without both variables it exits with code 2 before any network call).
- `score.py` and `report.py` merge every `runs/<config>-<mode>.jsonl`, so new configs show up in all tables on their own.
