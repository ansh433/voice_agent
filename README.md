# MotorMitra Service Desk

**A bilingual voice service desk for booking and managing vehicle-service appointments.**

MotorMitra gives customers a browser-based conversation with Mita, an English, Hindi, and Hinglish voice agent for one fictional service shop in Andheri East, Mumbai. Customers authenticate before joining a private LiveKit room, then ask about services or book, reschedule, and cancel appointments through customer-scoped tools backed by PostgreSQL.

<p align="center"><img src="docs/images/voice-journey.svg" alt="MotorMitra journey from an authenticated browser voice session through Mita's tools to PostgreSQL" width="100%"></p>

---

## Highlights

- **Cascaded, interruptible voice pipeline.** Silero VAD and LiveKit turn detection feed Deepgram Nova-3 transcription, a Groq response model, and Sarvam Bulbul v3 speech synthesis. The caller can interrupt generated speech and continue the conversation.
- **Authenticated customer sessions.** A password login returns a signed customer JWT. The browser exchanges it for a 10-minute, room-scoped LiveKit token whose dispatch metadata carries the customer identity to the worker.
- **Five customer-scoped tools.** The main agent can list services, inspect the caller's appointments, and propose booking, rescheduling, or cancellation. Appointment identifiers and other customers' records are not exposed to the model.
- **Confirmation before every write.** A separate confirmation task reads back the exact action, service, date, and time. Only a clear answer on a later caller turn converts the unsaved offer into a confirmed command.
- **Business rules outside the model.** Python validates ownership, supported services, shop hours, future times, slot cadence, and optimistic versions. PostgreSQL enforces overlapping-slot constraints and atomic idempotent command replay.
- **Single-shop synthetic fixture.** The database contains one Andheri East branch, six one-hour services, and fictional customers, vehicles, appointments, and knowledge records for local testing.
- **Correlated runtime evidence.** Structured events cover session state, transcripts, tool execution, confirmation decisions, provider cleanup, and failures. OpenTelemetry traces can be exported to Langfuse when configured.

---

## System architecture

<p align="center"><img src="docs/images/architecture.svg" alt="MotorMitra architecture across the React browser, FastAPI authentication boundary, LiveKit Cloud, Python agent worker, model providers, and PostgreSQL" width="100%"></p>

| Layer | Responsibility |
|---|---|
| **React voice console** | Collects customer credentials, starts the LiveKit session, publishes microphone audio, plays agent audio, and displays connection and transcript state |
| **FastAPI boundary** | Authenticates the customer, verifies bearer JWTs, and issues short-lived room tokens with customer-scoped dispatch metadata |
| **LiveKit Cloud** | Hosts the private audio room and dispatches the named MotorMitra worker |
| **Agent worker** | Prewarms Silero VAD, verifies participant identity, creates one provider pipeline and database service per session, and owns cleanup |
| **Voice providers** | Deepgram Nova-3 STT, Groq LLM with optional key failover, and Sarvam Bulbul v3 TTS |
| **Business service** | Applies deterministic appointment, ownership, availability, confirmation, and versioning rules |
| **PostgreSQL** | Stores customers, services, shop hours, appointments, and command outcomes; prevents conflicting active appointments |
| **Observability** | Emits correlated structured logs and optionally exports OpenTelemetry spans to Langfuse |

---

## Confirmed appointment workflow

<p align="center"><img src="docs/images/appointment-workflow.svg" alt="Appointment workflow from caller intent through availability, exact offer confirmation, deterministic validation, and a PostgreSQL transaction" width="100%"></p>

Booking, rescheduling, and cancellation share one write boundary. The main agent may construct an offer, but it cannot save it. The confirmation task reads the same typed offer that will be written, classifies the caller's next response, and invokes the save callback only for a clear confirmation.

| Stage | Guarantee |
|---|---|
| **Resolve** | Service names map to the six configured services; existing appointments are selected only from the authenticated customer |
| **Check** | Dates are parsed by code, shop hours are applied in `Asia/Kolkata`, and unavailable slots return up to three real alternatives |
| **Offer** | Action, service, date, time, command, and originating turn are captured as an immutable value; nothing is saved yet |
| **Confirm** | Accept, decline, change, and unclear responses are handled separately; same-turn confirmation is rejected |
| **Execute** | The command is marked confirmed and passes through the domain service with an idempotency key and expected version |
| **Commit** | A transaction records the appointment and command outcome; exclusion constraints reject overlapping active slots |

---

## Tech stack

| Area | Technology |
|---|---|
| Voice orchestration | LiveKit Agents 1.8, Silero VAD, LiveKit turn detector |
| Speech-to-text | Deepgram Nova-3, multilingual streaming mode |
| Language model | Groq, configurable model, up to four failover keys |
| Text-to-speech | Sarvam Bulbul v3 |
| Backend | Python 3.12+, FastAPI, Pydantic 2, asyncpg, PyJWT |
| Frontend | React 19, TypeScript 6, Vite 8, LiveKit React components |
| Data | PostgreSQL 16 with `btree_gist` exclusion constraints |
| Observability | Structured Python logging, OpenTelemetry, optional Langfuse |
| Tooling | uv, Ruff, basedpyright, pytest, Vitest, ESLint |

---

## Project structure

```text
.
├── src/
│   ├── agent/             # LiveKit worker, voice pipeline, prompts, tools, confirmation
│   ├── configuration/     # Environment-backed Pydantic settings
│   ├── domain/            # Immutable models, policies, service and repository protocols
│   ├── evaluation/        # Scenario execution and result reporting
│   ├── observability/     # Structured events and optional Langfuse tracing
│   ├── storage/           # Async PostgreSQL pool and repository implementation
│   └── web_api/           # Health, password login, JWT verification and room tokens
├── web/
│   ├── src/               # React landing page and managed LiveKit session console
│   └── public/            # Browser assets
├── db/
│   ├── migrations/        # Forward and rollback SQL migrations
│   ├── scripts/           # Existing-database upgrade command
│   ├── schema.sql         # Fresh-database entrypoint
│   ├── seed.sql           # Deterministic synthetic fixture
│   └── verify.sql         # Fixture and constraint checks
├── evals/                 # Versioned scenario catalogs and local run artifacts
├── tests/
│   ├── unit/              # Domain, agent, auth, token and speech behavior
│   ├── integration/       # Real PostgreSQL reads, writes and conflict behavior
│   └── scenarios/         # Opt-in text conversations against the configured Groq model
├── docker-compose.yml
├── pyproject.toml
└── uv.lock
```

---

## Getting started

**Requirements:** Python 3.12+, [`uv`](https://docs.astral.sh/uv/), Node.js with npm, Docker, and Docker Compose.

Create the local configuration and install dependencies:

```bash
cp .env.example .env
uv sync
npm --prefix web ci
```

Fill in the application, LiveKit, Deepgram, Groq, and Sarvam values in `.env`. There is no offline voice-provider mode; a live browser conversation requires valid credentials for all four external services.

Start PostgreSQL. A fresh volume loads the schema, deterministic fixture, and constraint verification automatically:

```bash
docker compose up -d postgres postgres_test
```

For an existing development volume, apply the idempotent upgrade script:

```bash
docker compose --profile tools run --rm migrate
```

Run the API, worker, and browser client in separate terminals:

```bash
# FastAPI login and LiveKit token boundary
uv run uvicorn web_api.app:create_app --factory --host 127.0.0.1 --port 8000

# LiveKit agent worker
uv run python -m agent.main dev --no-reload

# React voice console
npm --prefix web run dev -- --host 127.0.0.1
```

Open <http://localhost:5173>. The API health endpoint is available at <http://localhost:8000/healthz>.

---

## Configuration

All Python services load the repository-root `.env` file.

| Variable | Purpose |
|---|---|
| `DATABASE_URL`, `TEST_DATABASE_URL` | Development and disposable-test PostgreSQL URLs; the test database name must end in `_test` |
| `APP_JWT_SECRET` | Customer JWT signing secret, at least 32 characters |
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVEKIT_AGENT_NAME` | LiveKit connection, token signing, and worker dispatch |
| `DEEPGRAM_API_KEY` | Streaming speech-to-text credential |
| `GROQ_API_KEY` … `GROQ_API_KEY_4`, `GROQ_MODEL` | Response-model credential, optional failover keys, and model selection |
| `SARVAM_API_KEY`, `SARVAM_TTS_MODEL`, `SARVAM_TTS_SPEAKER`, `SARVAM_TTS_LANGUAGE` | Speech-synthesis credential and voice selection |
| `DEV_CUSTOMER_ID` | Synthetic customer used when testing through the LiveKit console |
| `SHOP_PHONE_NUMBER` | Contact read to callers for breakdowns or requests the agent cannot complete |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Optional trace export credentials; both are required to enable export |

---

## Testing

Start the disposable PostgreSQL service before integration tests:

```bash
docker compose up -d postgres_test
```

Run the Python quality gates and deterministic test suites:

```bash
uv run ruff format --check .
uv run ruff check .
uv run basedpyright src
uv run pytest -q -m unit
uv run pytest -q -m integration
uv run pytest -q
```

Run the frontend gates:

```bash
npm --prefix web run lint
npm --prefix web run typecheck
npm --prefix web run test
npm --prefix web run build
```

The scenario suite calls the configured Groq model and is excluded from the default pytest command:

```bash
uv run pytest -q -m scenario
```

| Suite | Covers |
|---|---|
| **Unit** | Domain rules, appointment tools, confirmation decisions, prompt construction, speech cleaning, provider failover, password auth, and room-token claims |
| **Integration** | Real PostgreSQL availability, idempotent writes, concurrent conflicts, optimistic versions, cancellation replay, and storage error translation |
| **Scenario** | Multi-turn English, Hindi, and Hinglish text conversations against the live Groq model |
| **Frontend** | Sign-in behavior, token-source wiring, session states, user controls, and component rendering |

---

## API overview

| Method | Endpoint | Authentication | Purpose |
|---|---|---|---|
| `GET` | `/healthz` | None | Return API liveness |
| `POST` | `/auth/login` | Phone and password body | Exchange customer credentials for an application JWT |
| `POST` | `/api/token` | `Authorization: Bearer <JWT>` | Create a private LiveKit room token and dispatch Mita with the customer identity |

FastAPI also exposes its generated OpenAPI document and interactive API interface at the standard `/openapi.json` and `/docs` paths while the service is running.
