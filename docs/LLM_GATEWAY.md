# QuoteSense model-routing and Gateway contract

QuoteSense has three supported server-side routing modes. They are distinct deployment choices; do not describe the local LiteLLM proxy, the shared Portfolio Gateway, and direct OpenRouter fallback as one gateway.

## 1. Portfolio BYOK session — preferred when launched from Studio

When a user launches QuoteSense from the portfolio, the Studio resolves the workspace identity and exchanges the one-time launch code server-to-server. The reusable Gateway bearer stays on the server side:

- **Shared React workspace / FastAPI API:** the Studio BFF exchanges the launch code and stores the EvidenceFlow/QuoteSense-specific session in a project- and workspace-scoped HttpOnly cookie. Browser requests are same-origin. The Studio proxy forwards `X-LLM-Gateway-Token` to the FastAPI service; the token is placed in a request-scoped ContextVar and passed to `modules.llm_provider.LLMProvider`. It is not written into the browser, a job queue, telemetry, or logs.
- **Legacy Streamlit fallback:** the Streamlit server exchanges the launch code and keeps the resulting short-lived bearer in Streamlit server session state. This fallback remains available for rollback/demo use; it is not the active shared React workspace session boundary.

Both server deployments must set:

- `LLM_GATEWAY_URL=https://<gateway-host>/v1` — OpenAI-compatible inference endpoint. The path must end with `/v1`.
- `PORTFOLIO_SESSION_GATEWAY_URL=https://<gateway-host>` — Gateway root used for the server-side handoff exchange.
- `PORTFOLIO_SESSION_GATEWAY_ALLOWED_HOSTS` — explicit allowlist for that Gateway host.

When a valid Gateway token is present, `modules.llm_provider.LLMProvider` short-circuits local provider selection and sends inference to `LLM_GATEWAY_URL`. The Gateway session owns the actual provider/model selection and the response model metadata; a local `OPENAI_API_KEY`, Gemini key, or LiteLLM key is not needed for that request path. Do not configure a browser to call the Gateway directly.

## 2. Hosted direct OpenRouter fallback

The current Render Blueprint configures both `quotation-analyzer` (legacy Streamlit) and `quotation-analyzer-api` (FastAPI) with:

- `LLM_PROVIDER=openai`
- `OPENAI_BASE_URL=https://openrouter.ai/api/v1`
- `OPENAI_API_KEY` — private OpenRouter API key
- `OPENAI_MODEL=openai/gpt-4o-mini`
- `OLLAMA_ENABLED=false`

This is a direct OpenAI-compatible OpenRouter route used only when the request has no usable Portfolio Gateway session token. In this mode, `OPENAI_API_KEY` is required on the server. It is a deployment-level fallback, not a per-workspace BYOK session, and it does not inherit Gateway session ownership, revocation, or token-budget controls. Never expose the key to the browser.

For portfolio-launched requests, the request-scoped Gateway token takes precedence over this local OpenRouter configuration. If the Gateway session is invalid or revoked, fail the request; do not silently retry against the direct OpenRouter key.

## 3. Local Docker Compose / LiteLLM development route

The repository's local `docker-compose.yml` starts the `litellm` service and defaults the API container to `LLM_PROVIDER=litellm`. It uses:

- `LITELLM_BASE_URL=http://litellm:4000/v1`
- `LITELLM_API_KEY` (or the local `LITELLM_MASTER_KEY`)
- `LITELLM_MODEL=portfolio-free`
- `OPENROUTER_API_KEY` for the configured OpenRouter upstream
- optional `GEMINI_API_KEY` fallback
- optional Ollama only when explicitly enabled.

The current local LiteLLM routing policy is `portfolio-free` → OpenRouter `openrouter/free`, with the configured Gemini fallback. It is a developer/local routing layer. It is not the owner of Portfolio Gateway sessions. Do not point `PORTFOLIO_SESSION_GATEWAY_URL` at LiteLLM: code exchange must go to the shared Portfolio LLM Gateway root.

## Configuration ownership

| Variable | Purpose | Required when |
|---|---|---|
| `LLM_GATEWAY_URL` | Shared Portfolio Gateway inference API root ending in `/v1` | Portfolio Gateway session mode |
| `PORTFOLIO_SESSION_GATEWAY_URL` | Shared Gateway root for handoff exchange | Portfolio launch/session mode |
| `PORTFOLIO_SESSION_GATEWAY_ALLOWED_HOSTS` | Server-side destination allowlist | Portfolio launch/session mode |
| `OPENAI_BASE_URL` | Direct OpenAI-compatible route (hosted Render uses OpenRouter) | Direct OpenRouter fallback |
| `OPENAI_API_KEY` | Server-side key for the direct route | Direct OpenRouter fallback; not needed when every request uses a valid Gateway session |
| `OPENAI_MODEL` | Model for direct OpenRouter fallback | Direct OpenRouter fallback |
| `LITELLM_BASE_URL`, `LITELLM_API_KEY`, `LITELLM_MODEL` | Local LiteLLM proxy route | Local Compose mode |
| `OPENROUTER_API_KEY`, `GEMINI_API_KEY` | Provider credentials used by the local LiteLLM config or direct local provider modes | Only when the selected local route requires them |

## Operational safety

- The Gateway is authoritative for per-user provider credentials, project audience, workspace owner scope, session expiry/revocation and optional daily token allowances.
- The direct OpenRouter fallback and local LiteLLM route are different credentials/configurations; do not describe their calls as Gateway-authenticated BYOK.
- Gateway and provider credentials remain server-side. Never put them in React state, localStorage, sessionStorage, URLs, exported procurement data, or telemetry.
- Telemetry remains best-effort and content-free; Harness unavailability must not fail quotation processing.
- Render currently defines both Streamlit and FastAPI services, but the Streamlit service is suspended in the inspected Render account. The FastAPI service backs the active Studio/React workspace.
