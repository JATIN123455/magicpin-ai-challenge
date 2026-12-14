# Vera AI Merchant Assistant

A deterministic FastAPI implementation of the Vera merchant `research_digest` engagement flow. Messages use only the category digest, merchant profile, and trigger context supplied to the API; no external or paid AI service is called. Seed files are provided for local tests and are **not** preloaded by the service: the judge or caller supplies versioned contexts.

The implementation intentionally sends only merchant-scoped `research_digest` triggers. Unsupported trigger kinds, expired triggers, mismatched categories, and incomplete context produce no outbound action.

## Run locally

```bash
python -m pip install -r requirements.txt
uvicorn bot:app --host 0.0.0.0 --port 8080
```

The API is available at `http://localhost:8080`; OpenAPI documentation is at `/docs`.

## API

- `POST /v1/context` — accepts `{ "scope": "category|merchant|customer|trigger", "context_id": "...", "version": 1, "payload": {} }`. A strictly newer version replaces the stored payload; equal or older versions return HTTP 409.
- `POST /v1/tick` — accepts `{ "now": "ISO-8601 timestamp", "available_triggers": ["trigger-id"] }`. Returns `{ "actions": [...] }`; a merchant/suppression-key pair is sent at most once.
- `POST /v1/reply` — accepts the conversation and merchant IDs, merchant message, and turn number. Returns a `send`, `wait`, or `end` action. Replies are grounded in the latest stored digest; opt-outs suppress future messages.
- `GET /v1/healthz` — reports service status, uptime, and counts of loaded contexts.
- `GET /v1/metadata` — reports team and implementation metadata. Set `TEAM_NAME`, comma-separated `TEAM_MEMBERS`, `CONTACT_EMAIL`, and ISO-8601 `SUBMITTED_AT` as environment variables when submitting.

All contexts and conversation state are in memory. Run a single application worker and avoid restarts during a judging session.

## Tests

```bash
python -m unittest discover -s tests -v
```

For an end-to-end HTTP smoke test, start the server and run:

```bash
python smoke_test.py
```

Set `BOT_URL` to use a different local base URL. The included `judge_simulator.py` invokes a separately configured LLM scorer and is not required by this deterministic bot.

## Render deployment

The included `render.yaml` configures a Python web service with:

- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn bot:app --host 0.0.0.0 --port $PORT`
- Health check: `/v1/healthz`

Connect the repository to Render and deploy the `vera-merchant-bot` service. Keep the instance single-worker because contexts and deduplication state are in memory.
