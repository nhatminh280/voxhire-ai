# OEP dataset: download and layout

The dataset is **only for measuring**. It lives outside the repo, under `~/datasets/oep`, and is never copied into git,
never used for training and never printed beyond counts (no frames, no speech). Check the dataset's licence on its page
before downloading: it was not readable from the build machine (see `docs/orchestrator/thiet-ke-proctor-2-video-server.md`).
If it allows research use only, the numbers may go into the thesis and the product's thresholds must be tuned on synthetic
clips and own recordings instead.

## Citation

Y. Atoum, L. Chen, A. X. Liu, S. D. H. Hsu and X. Liu, "Automated Online Exam Proctoring", IEEE Transactions on
Multimedia, vol. 19, no. 7, pp. 1609-1624, 2017 (project page: http://cvlab.cse.msu.edu/project-OEP.html).

## Download

1. Get the "OEP database" from the project page (or a mirror that keeps the same folders). 24 subjects, about 25 GB.
2. Put it under `~/datasets/oep` so that each subject is `~/datasets/oep/subjectN/` (a nested `OEP database/subjectN/`
   folder is also found, and a `*.avi.zip` is unpacked into `--scratch` for the run only).
3. Put the file listing (name, size, date; one file per line, `OEP database/subject1/Yousef1.avi  145039944  2024-...`) at
   `~/datasets/oep/files.txt`. The tool treats a file as complete only when its size equals the listed one, so a partial
   download is skipped, not measured.
4. Only the webcam files `*1.avi` are used (the 24 `gt.txt` are small). A sensible partial download: `subject1`,
   `subject2`, `subject3` (actors) and `subject10`, `subject11` (real students).

## What a subject folder holds

| File | Used | Meaning |
|---|---|---|
| `gt.txt` | yes | ground truth, one cheating instance per line: `MMSS<TAB>MMSS<TAB>type` (start, end, type), often CRLF. `MMSS` = minutes and seconds, two digits each, from the start of the webcam video. Lines can come out of order and intervals can overlap. |
| `<user>1.avi` | yes | the webcam above the monitor (mpeg4, 640x480, 25 fps, about 10-15 minutes) |
| `<user>2.avi` | no | the wearcam on the glasses |
| `<user>.wav` | not yet | the audio of the session (the audio check of the server is not measured here) |

`READ_ME.txt` of the dataset: subjects 1-9, 17 and 20-24 are 15 **actors** who were told to cheat; subjects 10-16, 18 and
19 are 9 **real students** taking a real exam, for whom the proctor induced cheats (talking to them, walking up, handing
them a book). No subject is clean: false events are only counted outside the labelled intervals.

## Types in `gt.txt`

The types present are 1, 2, 3, 5 and 6. `READ_ME.txt` does not name them and the paper could not be read from the build
machine, so this tool calls them **"type N"**. The paper groups cheating as using a book/notes/paper, talking to or asking
someone in the room (or on a phone), another person present, a device and absence of the candidate. Which number is which
is **unknown**; do not read a meaning into the numbers in the tables below.

## Run

```bash
cd ai-services
python scripts/fetch_vision_models.py --dest <model dir>      # vision models (MediaPipe + D-FINE-S), Apache 2.0, never committed
(ulimit -v 8000000; .venv/bin/python -m evaluation.proctor_video.replay --oep ~/datasets/oep --subjects 1,2,3,10,11 \
    --models <model dir> --cache <cache dir> --scratch <scratch dir> --out <results.json> \
    --sweep eye_h_thresh+eye_v_thresh=0.25,0.35,0.5,9 --sweep gaze_yaw_deg=20,28,35)
```

The cache holds per-frame numbers only (no frames). Results are numbers and names only. Every recall is printed with its
chance level (events shifted at random); read a recall only against that. The CPU cost under a core limit is measured with
`python -m evaluation.proctor_video.cpu_check --cpus 0,2 ...` (two different physical cores; see its docstring).
