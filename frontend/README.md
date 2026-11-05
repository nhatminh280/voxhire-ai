# VoxHire Frontend

`frontend/` is the web UI for VoxHire. One app serves two groups of screens: the HR
workspace for creating and tracking interviews, and the live interview room a candidate
opens from their meeting link.

It is built with React + Vite, talks to the backend through `/api`, connects to LiveKit
for real-time audio/video, records the interview session, runs proctoring in the browser
and renders the coding/cognitive assignment.

## Use cases

- HR registers, logs in and creates a draft interview from a CV, JD, job title, language
  and time slot.
- HR reviews the generated plan on `/plan/:id` (briefs + phased question set), refines it
  by chat, and approves it — approval mints the meeting link and sends the invite.
- HR browses interviews with their status, score, report and candidate profile.
- HR observes a live interview on `/observe/:id` and controls it: skip a question,
  mute/unmute the candidate, speak through the interviewer, end the session.
- The candidate opens `/interview/:id`, reads the rules, enables camera/mic and joins the
  LiveKit room.
- The Interview Agent sends data messages to switch the UI between interview mode and
  assignment mode; others carry the live transcript (`ui:transcript`), question-set
  progress (`ui:phase_changed`) and forced mic control (`control:mic`).
- The candidate room shows the phase progress and a live transcript beside the call
  (agent, candidate and — with HR voice on — `hr` turns).
- The candidate solves a DSA task in Monaco, a project task in Sandpack, or a
  multiple-choice cognitive test.
- The candidate can use the AI coding assistant when the agent/backend enables it.
- The browser reports proctoring events: tab switches, a second monitor, gaze-away,
  multiple faces or a phone.
- At the end, the frontend uploads the recording and listens to SSE to update when the
  report is ready.

## Tech stack

| Area | Technology |
| --- | --- |
| UI | React 19, React DOM, plain CSS in `index.css` and `App.css` |
| Build / dev | Vite 8, `@vitejs/plugin-react`, ESLint |
| Realtime | `livekit-client` |
| Coding UI | Monaco Editor, CodeSandbox Sandpack |
| Markdown | `react-markdown`, `remark-gfm` |
| Proctoring | MediaPipe Tasks Vision, FaceLandmarker, ObjectDetector |
| Auth client | JWT Bearer token kept in `localStorage` |

## Architecture

```text
src/main.jsx
  |
  +-- /plan/:id       -> pages/PlanReview.jsx
  +-- /interview/:id  -> pages/InterviewRoom.jsx
  +-- /observe/:id    -> pages/ObserveRoom.jsx
  +-- /candidate/:id  -> pages/CandidateProfile.jsx
  +-- anything else   -> App.jsx

App.jsx
  |
  +-- Home.jsx        -> platform introduction
  +-- Interview.jsx   -> interview creation form
  +-- Result.jsx      -> results / report table
  +-- Login/Register  -> HR auth flow

InterviewRoom.jsx
  |
  +-- useLiveKit           -> join the room, receive data messages
  +-- useCameraRecorder    -> record and upload chunks / the final blob
  +-- useProctoring        -> detect cheating signals
  +-- PhaseSidebar         -> question-set progress (ui:phase_changed)
  +-- LiveTranscript       -> live transcript + backfill on (re)connect (ui:transcript)
  +-- AssignmentPanel      -> CodePanel | SandpackPanel | CognitivePanel

ObserveRoom.jsx (HR)
  |
  +-- useLiveKit (role=hr) -> subscribe-only observer; mic only with HR voice on
  +-- PhaseSidebar / LiveTranscript (same as the candidate room)
  +-- control bar          -> skip / mute / unmute / end, speak as interviewer
```

There is no router library; `src/main.jsx` picks the screen from `window.location.pathname`.

## Main routes

| Route | Screen | Purpose |
| --- | --- | --- |
| `/` | `App.jsx` | HR workspace with the Home, Interview and Result tabs |
| `/plan/:id` | `PlanReview.jsx` | HR reviews, refines and approves a draft plan |
| `/interview/:id` | `InterviewRoom.jsx` | The candidate's interview room |
| `/observe/:id` | `ObserveRoom.jsx` | HR live observer: watch + control |
| `/candidate/:id` | `CandidateProfile.jsx` | Candidate profile for HR |

The `Interview` and `Result` tabs require an HR login. Tokens come from the backend via
`/api/v1/auth/login` or `/api/v1/auth/register`.

## API client

Backend calls live mainly in:

- `src/utils/auth.js`: login, register, fetch the current user, logout.
- `src/utils/interviews.js`: draft / refine / approve interviews, regenerate the
  assignment, fetch slots, HR control and speak-as-interviewer, transcript backfill,
  report proctoring events, upload recordings, download PDFs, SSE events, coding
  assistant.
- `src/utils/roomMessages.js`: pure reducers for the room data messages (phase
  progress, transcript append, backfill merge + dedupe) — unit-tested with `node:test`.

In development, Vite proxies every `/api/*` request to the backend set in
`configs/frontend-services.yml`.

## Configuration

The frontend needs no `.env` of its own locally. Non-secret config lives in
`../configs/frontend-services.yml`:

```yaml
frontend:
  dev_port: 5173
  backend_url: "http://localhost:8000"

proctoring:
  enable_gaze: true
  enable_multi_face: true
  enable_phone: true
```

`vite.config.js` reads this YAML at startup, sets the dev port/proxy and exposes
`__PROCTORING__` for the `useProctoring` hook. Proctoring settings are baked in at build
time — changing them requires a rebuild.

## Running locally

```bash
cd frontend
npm install
npm run dev
```

Open <http://localhost:5173>.

Other scripts:

```bash
npm run build
npm run preview
npm run lint
npm run test      # node:test over src/utils/*.test.js
```

## Running with Docker Compose

From the repo root:

```bash
docker compose up -d --build frontend
```

The frontend container builds the app with Vite and serves it with nginx, which proxies
`/api` to the `backend` service on the Docker network.

## Layout

```text
frontend/
├── index.html
├── vite.config.js
├── nginx.conf.template
├── src/
│   ├── main.jsx
│   ├── App.jsx
│   ├── pages/
│   │   ├── Home.jsx
│   │   ├── Interview.jsx
│   │   ├── InterviewRoom.jsx
│   │   ├── ObserveRoom.jsx
│   │   ├── PlanReview.jsx
│   │   ├── Result.jsx
│   │   ├── CandidateProfile.jsx
│   │   ├── LoginPage.jsx
│   │   └── RegisterPage.jsx
│   ├── components/
│   │   ├── AssignmentPanel.jsx
│   │   ├── CodePanel.jsx
│   │   ├── SandpackPanel.jsx
│   │   ├── CognitivePanel.jsx
│   │   ├── CodeAssistant.jsx
│   │   ├── LinkBox.jsx
│   │   ├── LiveTranscript.jsx
│   │   └── PhaseSidebar.jsx
│   ├── hooks/
│   │   ├── useLiveKit.js
│   │   ├── useCameraRecorder.js
│   │   └── useProctoring.js
│   ├── utils/
│   │   ├── auth.js
│   │   ├── interviews.js
│   │   ├── roomMessages.js
│   │   └── roomMessages.test.js
│   ├── constants/
│   └── data/
└── public/
```

## Development notes

- Keep API calls in `src/utils/*` so auth/proxy logic doesn't spread around.
- `InterviewRoom.jsx` is a real-time screen with many async states; when changing it,
  check room joining, data messages, recording finalization and assignment restore.
- Proctoring is fire-and-forget; a failed event report must never disrupt the interview.
- `src/data/interviewRules.json` has an English and a Vietnamese version of the candidate
  rules — the Vietnamese one is shown for Vietnamese-language interviews.
