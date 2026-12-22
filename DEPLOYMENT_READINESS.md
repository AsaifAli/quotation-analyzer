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


## Coordinated remediation verification — 22 December 2026

Latest implementation commit: `2b8a3592ac5c1aeeffc3441d21e27487950e7943`.

Latest inspected GitHub Actions run: [CI run 50876814852](https://github.com/AsaifAli/quotation-analyzer/actions/runs/50876814852), successful.

- Automated tests: **114 passed**.

Code/config remediations included in this run:

- Explicit zero amounts are preserved during extraction normalization; zero is not discarded by truthiness-based fallback.
- Supplier evidence is attached only when the excerpt actually contains the extracted supplier name. If no matching source passage exists, the evidence list remains empty rather than pointing at an unrelated first passage.
- The root-level legacy provider module is now a backward-compatible re-export of `modules.llm_provider`, so runtime and legacy imports share the same Gateway-aware implementation.
- The Render manifest gives both Streamlit and FastAPI services the Gateway root URL needed for their distinct server-side session exchange and inference calls.
- Procurement reconciliation tests cover the documented one-percent tolerance, review status for a material difference, partial-check status when components are missing and explicit zero components.

These are source/config and CI results, not a live hosted analysis or Studio session acceptance.

## Integration remediation — 22 December 2026

Current main code/test head: e845304944d9b107dacc65a7e6b2379b14682f68.
CI: [run 50888224781](https://github.com/AsaifAli/quotation-analyzer/actions/runs/50888224781) — **passed, 120 tests**.

Additional code-level integration work:

- Field-level quotation provenance is now carried through the legacy Streamlit fallback as well as the shared React/API data path.
- CSV exports preserve each quotation's `field_evidence` as machine-readable JSON. Excel exports place the field/source/location/excerpt relationships on a dedicated **Field Evidence** worksheet rather than serializing nested objects into cells.
- Export tests assert that source, location, quotation identity and field name survive round-trip.
- The FastAPI request boundary accepts the Studio's bounded correlation ID and passes it into `run.completed`, `run.failed` and `evaluation.completed` Harness events. The event remains content-free and best-effort.

Provenance is deliberately evidence-positive: a field is linked only when the captured source passage supports its value and belongs to the same quotation document. A missing link remains a review requirement; this code-level match is not a human procurement approval or live-document acceptance.

## Remaining production and external gates

1. Run synthetic multi-file PDF/DOCX/XLSX comparison through both the deployed FastAPI route and Streamlit rollback path; verify extraction, scoring, reconciliation, evidence links, exports and failure recovery.
2. Validate field-level provenance for every material commercial value against the original document/page. Supplier-name matching is a useful evidence filter, not proof that each extracted price/tax/term is source-grounded.
3. Test the `tax_included` business semantics against representative supplier quotations before changing reconciliation math; the current deterministic calculation reports its assumptions and flags missing data, but it should not silently infer tax treatment.
4. Verify the live Studio → Gateway session → FastAPI/Streamlit route and session revocation. The manifest alignment does not prove the external Studio proxy is deployed correctly.
5. The hosted demo still processes files temporarily and is not a durable procurement audit repository. Confidential procurement data, long-term retention and restore are not production-accepted.


## Demo constraints

The free hosted application is a portfolio/demo service. Files are processed in temporary storage during a request and are not a durable audit repository. Use synthetic or approved sample quotations, not confidential supplier submissions. Persistent production procurement records, identity controls, retention, and operational recovery are not claimed.

## Local development

The repository Docker Compose stack supports the API, Streamlit UI, local LiteLLM, PostgreSQL, and Redis. The Render Blueprint defines the two application services above; it does not provision the local Compose database/queue services.

## Coordinated portfolio remediation — current code and CI — 22 December 2026

Current main commit: `6fd12c213f7015992fcaa5257b46596b9507c678`.
GitHub Actions: [CI run 50888687573](https://github.com/AsaifAli/quotation-analyzer/actions/runs/50888687573) — **passed, 120 passed**.

Current source and tests carry evidence-positive field provenance through FastAPI/React and the legacy Streamlit fallback. CSV exports preserve field evidence as structured JSON; Excel exports include a dedicated Field Evidence worksheet; tests check identity/source/location/field through export. The FastAPI analysis flow includes the Studio correlation identifier in completion/failure/evaluation Harness events. Deterministic procurement checks preserve explicit zero values, exclude unlike/unknown currencies from cost comparison, and flag pricing reconciliation differences or missing components for review.

**Still partial/external:** validate every material commercial value against the original source page/sheet/cell on synthetic multi-document PDF/DOCX/XLSX workflows through both FastAPI and the Streamlit fallback. The precise semantics of `tax_included` must be checked against representative quotations before changing reconciliation arithmetic. The live Studio→Gateway session, app-cookie isolation, revocation and provider route have not been accepted end to end. Temporary upload processing is not a durable procurement audit repository; use only synthetic or approved sample data until retention and restore controls are designed and accepted.

## Routing contract and Render post-CI deployment gate — 22 December 2026

`docs/LLM_GATEWAY.md` now distinguishes the three actual server-side modes: per-client Portfolio Gateway BYOK, direct OpenRouter fallback, and local Docker Compose LiteLLM development. A valid request-scoped Gateway token takes precedence; revoked/invalid Gateway sessions do not silently fall back to direct OpenRouter. `OPENAI_API_KEY` is required only for the direct OpenRouter fallback and remains server-side. The root `llm_provider.py` remains a backward-compatible import facade; `modules/llm_provider.py` is the single implementation used by the active FastAPI path and Streamlit fallback.

The Render Blueprint now declares `autoDeployTrigger: checksPass` for both Streamlit and FastAPI services. The inspected active FastAPI Render service previously reported `autoDeployTrigger=commit`; a Blueprint sync or Render Settings change is still required to confirm that the live service has adopted the checks-pass trigger. Until that is verified, do not claim deployments are gated by CI in the existing service.
