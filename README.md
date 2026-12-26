# VoxHire AI

AI services for **VoxHire**, an interview platform that runs a screening interview by voice and produces an evaluation report for HR.

This repository contains the AI side only (`ai-services/`):

- **Interview orchestrator and voice agent**: speech-to-text, turn handling, question policy, text-to-speech, LiveKit integration.
- **Planning, Inspector (evaluation), Guard and question suggestion** agents.
- **Proctoring**: phone and gaze checks on recorded video.
- **Evaluation harnesses and reports** used to choose models (`ai-services/evaluation/`, `ai-services/__document__/`).

See [`ai-services/README.md`](ai-services/README.md) for setup.

## Data and attribution

- The coding-question bank in `ai-services/bank/` is derived in part from [deepmind/code_contests](https://github.com/google-deepmind/code_contests) (CC BY 4.0).
- Evaluation datasets (for example vi-asr-tech-test, OEP, ViMedCSS) are **not** included; each has its own licence, so download them from their sources.

## Licence

[MIT](LICENSE)
