# Deployment Readiness

## Application topology

The current `render.yaml` defines **two separate Render web services**:

- `quotation-analyzer` — the existing Streamlit procurement workspace, built from the root `Dockerfile`; it remains a legacy/demo UI during the shared React migration.
- `quotation-analyzer-api` — the FastAPI service built from `Dockerfile.api`; it is the backend used by the shared React QuoteSense workspace through the Studio's same-origin proxy.

Both service definitions configure the Portfolio LLM Gateway. The Streamlit service requires both `LLM_GATEWAY_URL` (inference/status base ending in `/v1`) and `PORTFOLIO_SESSION_GATEWAY_URL` (Gateway root for server-side handoff exchange). The FastAPI service has the same pair. Each service has its own environment values and must be configured independently in Render.

**Historically checked Streamlit URL:** https://quotation-analyzer-9m4i.onrender.com

The Streamlit health observation below does not establish that the FastAPI service is deployed, healthy, or correctly connected to the Studio proxy.

## Historical live verification — November 25, 2026

- `https://quotation-analyzer-9m4i.onrender.com/_stcore/health` returned `ok`.
- The landing route responded with the Streamlit application shell.
- The correct hostname is the one configured in the AI Engineering Studio project catalogue. Do not substitute the older guessed `quotation-analyzer.onrender.com` hostname.

The health response confirms that the Streamlit service was reachable at that historical check. It does not prove a complete document-analysis, extraction, scoring, export workflow, or the FastAPI service's acceptance. Those require separate synthetic end-to-end tests.

## Hosted configuration

The Render manifest currently declares an OpenAI-compatible provider configuration using OpenRouter:

- `LLM_PROVIDER=openai`
- `OPENAI_BASE_URL=https://openrouter.ai/api/v1`
- `OPENAI_API_KEY` — set privately in Render
- `OPENAI_MODEL=openai/gpt-4o-mini`
- `EVALUATION_HARNESS_URL=https://ai-engineering-evaluation-harness.onrender.com`
- `EVALUATION_HARNESS_INGEST_TOKEN` — QuoteSense-specific ingestion token

The harness token is optional for the core quotation-analysis workflow; telemetry delivery is best-effort and must never be a dependency for document processing.

The Render manifest now configures the Gateway root for both Streamlit and FastAPI service definitions. This source/config check does not prove the live Studio project launch, per-app cookie, Gateway exchange, or inference path. Do not add provider credentials to the browser or commit secrets.

## Synthetic readiness checklist

1. Upload a synthetic PDF/DOCX quotation.
2. Confirm extraction and typed schema validation complete.
3. Verify deterministic score explanations, risk findings, and supplier comparison.
4. Review evidence traceability and confirm values can be traced back to source material.
5. Verify exports.
6. Test the model integration under the configured provider/session route.
7. Confirm a content-free telemetry event is accepted when its separate token is configured.

## Demo constraints

The free hosted application is a portfolio/demo service. Files are processed in temporary storage during a request and are not a durable audit repository. Use synthetic or approved sample quotations, not confidential supplier submissions. Persistent production procurement records, identity controls, retention, and operational recovery are not claimed.

## Local development

The repository Docker Compose stack supports the API, Streamlit UI, local LiteLLM, PostgreSQL, and Redis. The Render Blueprint defines the two application services above; it does not provision the local Compose database/queue services.