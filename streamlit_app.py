
"""Portfolio-ready Streamlit dashboard for quotation intelligence."""

import base64
import json
import math
import os
import tempfile
import time
import html
from typing import Any

import pandas as pd
import plotly.express as px
import requests
import streamlit as st

from modules.ai_agent import QuotationIntelligenceAgent
from modules.scoring import build_comparison_matrix, count_risk_findings
from modules.report import analysis_json, analysis_xlsx, quotations_csv
import config
from ui_theme import apply_theme
from sidebar_toggle import render_sidebar_toggle
from upload_limits import validate_uploaded_files

st.set_page_config(
    page_title="QuoteSense · Procurement Intelligence",
    page_icon="📑",
    layout="wide",
    initial_sidebar_state="expanded",
)
apply_theme()
render_sidebar_toggle()

# Portfolio handoff: exchange a short-lived, single-use code server-side.
# The resulting bearer token stays in Streamlit session state, never in the URL.
from llm_gateway_context import set_llm_gateway_token
from gateway_handoff import GatewayHandoffError, exchange_handoff_code

_HANDOFF_PARAM = "portfolio_llm_handoff"
_LEGACY_HANDOFF_PARAM = "portfolio_llm_session"
_GATEWAY_STATUS_CACHE_SECONDS = 8


def _clear_gateway_session(*, clear_query_params: bool = True) -> None:
    """Clear the portfolio gateway token and related cached status."""
    for key in (
        "portfolio_llm_session",
        "portfolio_llm_session_expires_at",
        "gateway_status",
        "gateway_session",
        "gateway_status_checked_at",
        "gateway_debug",
    ):
        st.session_state.pop(key, None)

    if clear_query_params:
        for param in (_HANDOFF_PARAM, _LEGACY_HANDOFF_PARAM):
            try:
                if param in st.query_params:
                    del st.query_params[param]
            except Exception:
                pass

    set_llm_gateway_token("")


def _decode_jwt_claims(token: str) -> dict[str, Any]:
    """Decode JWT payload for display-only metadata; never trust these claims for auth."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    except Exception:
        return {}


def _gateway_status(token: str) -> tuple[bool, dict[str, Any]]:
    if not token or not config.LLM_GATEWAY_URL.strip():
        return False, {}

    now = time.time()
    cached_at = float(
        st.session_state.get("gateway_status_checked_at", 0) or 0
    )

    if (
        now - cached_at < _GATEWAY_STATUS_CACHE_SECONDS
        and "gateway_status" in st.session_state
    ):
        return (
            bool(st.session_state["gateway_status"]),
            dict(st.session_state.get("gateway_session", {}) or {}),
        )

    url = (
        f"{config.LLM_GATEWAY_URL.strip().rstrip('/')}"
        "/demo/session/status"
    )

    try:
        response = requests.get(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
            },
            timeout=5,
        )

        # Temporary gateway diagnostic metadata.
        st.session_state["gateway_debug"] = {
            "status_code": response.status_code,
        }

        if response.ok:
            data = response.json()
            st.session_state["gateway_status"] = True
            st.session_state["gateway_session"] = data
            st.session_state["gateway_status_checked_at"] = now
            return True, data

        if response.status_code in {401, 403}:
            _clear_gateway_session()

        st.session_state["gateway_status"] = False
        st.session_state["gateway_session"] = {}
        st.session_state["gateway_status_checked_at"] = now
        return False, {}
    except (requests.RequestException, ValueError):
        st.session_state["gateway_debug"] = {
            "status_code": None,
        }

        # Keep the local token available if the status endpoint is temporarily
        # unavailable. The actual completion request remains authoritative.
        st.session_state["gateway_status"] = bool(token)
        st.session_state["gateway_session"] = {}
        st.session_state["gateway_status_checked_at"] = now
        return bool(token), {}


def _handle_portfolio_handoff() -> None:
    # Clear state left by the old direct-JWT implementation.
    # Do not delete a new one-time code from the URL here.
    if st.session_state.get("_portfolio_handoff_protocol") != "v1":
        _clear_gateway_session(clear_query_params=False)
        st.session_state["_portfolio_handoff_protocol"] = "v1"
        st.session_state.pop("gateway_handoff_error", None)

    # Never accept the old reusable JWT query parameter.
    if _LEGACY_HANDOFF_PARAM in st.query_params:
        _clear_gateway_session()
        st.session_state["gateway_handoff_error"] = (
            "This QuoteSense link uses an older session format. "
            "Return to the portfolio, reconnect your provider, and launch again."
        )
        return

    # No new launch code: retain the current Streamlit session if still valid.
    if _HANDOFF_PARAM not in st.query_params:
        token = str(
            st.session_state.get("portfolio_llm_session", "") or ""
        ).strip()

        expiry = st.session_state.get(
            "portfolio_llm_session_expires_at"
        )

        if token:
            try:
                expired = (
                    expiry is None
                    or time.time() >= float(expiry)
                )
            except (TypeError, ValueError, OverflowError):
                expired = True

            if expired:
                _clear_gateway_session()
                st.session_state["gateway_handoff_error"] = (
                    "Your QuoteSense AI session has expired. "
                    "Return to the portfolio and launch a fresh session."
                )
        return

    code = str(
        st.query_params.get(_HANDOFF_PARAM, "") or ""
    ).strip()

    # Remove the one-time code before performing the network exchange.
    try:
        del st.query_params[_HANDOFF_PARAM]
    except Exception:
        _clear_gateway_session(clear_query_params=False)
        st.session_state["gateway_handoff_error"] = (
            "The QuoteSense launch code could not be removed from the URL. "
            "Return to the portfolio and launch again."
        )
        return

    # A new launch invalidates any previously stored app session.
    _clear_gateway_session(clear_query_params=False)
    st.session_state["gateway_handoff_error"] = ""

    if not code:
        st.session_state["gateway_handoff_error"] = (
            "The QuoteSense launch code is missing. "
            "Return to the portfolio and launch again."
        )
        return

    try:
        result = exchange_handoff_code(
            code,
            project="quotesense",
        )
    except GatewayHandoffError as exc:
        st.session_state["gateway_handoff_error"] = str(exc)
        return

    st.session_state["portfolio_llm_session"] = (
        result["access_token"]
    )

    st.session_state["portfolio_llm_session_expires_at"] = (
        time.time() + result["expires_in"]
    )

    st.session_state.pop("gateway_status_checked_at", None)
    st.session_state.pop("gateway_status", None)
    st.session_state.pop("gateway_session", None)
    st.session_state.pop("gateway_debug", None)


_handle_portfolio_handoff()

if st.session_state.get("gateway_handoff_error"):
    st.error(st.session_state["gateway_handoff_error"])

portfolio_token = str(
    st.session_state.get("portfolio_llm_session", "") or ""
).strip()

set_llm_gateway_token(portfolio_token)

gateway_mode = bool(config.LLM_GATEWAY_URL.strip())
local_claims = _decode_jwt_claims(portfolio_token) if portfolio_token else {}

server_session_active, server_session = (
    _gateway_status(portfolio_token)
    if gateway_mode and portfolio_token
    else (False, {})
)

if (
    gateway_mode
    and portfolio_token
    and not server_session_active
    and not st.session_state.get("portfolio_llm_session")
):
    portfolio_token = ""
    local_claims = {}

session_active = (
    server_session_active
    if gateway_mode
    else bool(portfolio_token)
)

session_provider = str(
    server_session.get("provider")
    or local_claims.get("provider")
    or ""
)

session_model = str(
    server_session.get("model")
    or local_claims.get("model")
    or ""
)


def get_agent(gateway_token: str = ""):
    """Build an agent with explicit gateway-session injection."""
    return QuotationIntelligenceAgent(
        gateway_token=gateway_token
    )


def money(v, currency=""):
    try:
        amount = float(v)
        if not math.isfinite(amount):
            return "N/A"
        return f"{currency or ''} {amount:,.2f}".strip()
    except (TypeError, ValueError, OverflowError):
        return "N/A"


def _safe_score(value: Any) -> float | None:
    try:
        if value is None:
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _supplier_name(quote: dict) -> str:
    return str(
        quote.get("supplier")
        or quote.get("vendor")
        or "Unknown supplier"
    )


def _top_score(scores: list[dict]) -> dict | None:
    return scores[0] if scores else None



def _render_header(
    agent: QuotationIntelligenceAgent,
    session_active: bool,
    gateway_mode: bool,
    session_provider: str = "",
    session_model: str = "",
) -> None:
    status_label = (
        "Session active"
        if session_active
        else (
            "Session invalid"
            if gateway_mode and portfolio_token
            else (
                "Session required"
                if gateway_mode
                else "Ready"
            )
        )
    )

    status_class = "" if session_active else (
        " warn" if gateway_mode else ""
    )

    st.markdown(
        f"""
        <div class="qs-product-bar">
          <div class="qs-brand-mark">$</div>
          <div class="qs-brand-copy">
            <div class="qs-brand-title">QuoteSense</div>
            <div class="qs-brand-sub">
              Procurement intelligence · evidence-backed quotation decisions
            </div>
          </div>
          <div class="qs-product-meta">
            <span class="qs-mini-chip">Structured extraction</span>
            <span class="qs-mini-chip">Deterministic scoring</span>
            <span class="qs-mini-chip">Risk + recommendation</span>
          </div>
          <div class="qs-ready-pill{status_class}">
            <span></span> {status_label}
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_hero() -> None:
    st.markdown(
        """
        <div class="qs-hero">
          <div class="qs-hero-copy">
            <div class="qs-kicker">QUOTATION INTELLIGENCE</div>
            <div class="qs-hero-title">
              Turn supplier quotations into a decision.
            </div>
            <div class="qs-hero-sub">
              Extract commercial terms, normalize suppliers, score trade-offs,
              surface risk, and produce an evidence-backed recommendation —
              without hiding the deterministic logic behind the ranking.
            </div>
            <div class="qs-hero-chips">
              <span>Evidence-backed</span>
              <span>Deterministic ranking</span>
              <span>Multi-document</span>
              <span>Human-review friendly</span>
            </div>
          </div>
          <div class="qs-hero-panel">
            <div class="qs-hero-panel-kicker">DECISION FLOW</div>
            <div class="qs-flow-item">
              <span>01</span>
              <div><strong>Extract</strong>
                <small>Terms, prices, timelines, validity</small>
              </div>
            </div>
            <div class="qs-flow-item">
              <span>02</span>
              <div><strong>Score</strong>
                <small>Transparent multi-criteria ranking</small>
              </div>
            </div>
            <div class="qs-flow-item">
              <span>03</span>
              <div><strong>Decide</strong>
                <small>Risks, trade-offs and recommendation</small>
              </div>
            </div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_pipeline(has_result: bool) -> None:
    states = [
        ("01", "Extract", "Structured terms + source evidence.", True),
        ("02", "Score", "Deterministic multi-criteria ranking.", has_result),
        ("03", "Decide", "Risks, trade-offs + recommendation.", has_result),
    ]

    cols = st.columns(3, gap="medium")

    for col, (num, title, sub, done) in zip(cols, states):
        with col:
            state_class = "done" if done else "pending"
            icon = "✓" if done else "○"

            st.markdown(
                f"""
                <div class="qs-step {state_class}">
                  <div class="qs-step-head">
                    <span class="qs-step-num">{num}</span>
                    <strong>{title}</strong>
                    <span class="qs-step-state">{icon}</span>
                  </div>
                  <div class="qs-step-sub">{sub}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )


def _render_empty_state(uploaded: list | None) -> None:
    if uploaded:
        return

    st.markdown(
        """
        <div class="qs-ready-grid">
          <div class="qs-ready-card main">
            <div class="qs-empty-kicker">READY TO ANALYZE</div>
            <div class="qs-empty-title">
              Bring the quotations. Keep the decision logic visible.
            </div>
            <div class="qs-empty-copy">
              Upload supplier files, choose the criteria that matter,
              and QuoteSense will turn unstructured quotations into a
              transparent procurement comparison.
            </div>
            <div class="qs-empty-actions">
              <span>Upload</span><span>→</span>
              <span>Extract</span><span>→</span>
              <span>Score</span><span>→</span>
              <span>Recommend</span>
            </div>
          </div>
          <div class="qs-ready-card">
            <div class="qs-card-kicker">WHAT YOU GET</div>
            <strong>Comparable supplier terms</strong>
            <small>
              Cost, timeline, validity and key commercial features in one view.
            </small>
          </div>
          <div class="qs-ready-card">
            <div class="qs-card-kicker">WHY IT MATTERS</div>
            <strong>Risk before commitment</strong>
            <small>
              Validation gaps and supplier-specific risks are surfaced
              before the recommendation.
            </small>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_workspace_status(
    uploaded: list | None,
    result: dict | None,
    criteria_count: int,
) -> None:
    file_count = len(uploaded or [])
    analyzed = len((result or {}).get("quotations", []) or [])

    if result:
        status = "Analysis complete"
        status_tone = "complete"
        primary_count = analyzed
        secondary = "recommendation ready"
    elif file_count:
        status = "Ready to analyze"
        status_tone = "ready"
        primary_count = file_count
        secondary = "files ready"
    else:
        status = "Awaiting quotations"
        status_tone = "waiting"
        primary_count = 0
        secondary = "not analyzed yet"

    st.markdown(
        f"""
        <div class="qs-workspace-strip {status_tone}">
          <div>
            <span class="qs-status-dot"></span>
            <strong>{status}</strong>
          </div>
          <span>{primary_count} quotation(s)</span>
          <span>{secondary}</span>
          <span>{criteria_count} criteria</span>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_summary_metrics(result: dict) -> None:
    quotes = result.get("quotations", []) or []
    scores = result.get("scores", []) or []
    validation = result.get("validation", []) or []

    if isinstance(validation, dict):
        validation = validation.get("validation", []) or []

    completeness_scores = [
        score
        for item in validation
        if isinstance(item, dict)
        for score in [_safe_score(item.get("completeness_score"))]
        if score is not None and 0 <= score <= 100
    ]
    avg = (
        sum(completeness_scores) / len(completeness_scores)
        if completeness_scores
        else None
    )

    best = _top_score(scores)

    best_score = _safe_score(
        best.get("score") if best else None
    )

    best_label = (
        f"{best_score:.1f}/100"
        if best_score is not None
        else "N/A"
    )

    # The supplier shown under the deterministic score must be the
    # supplier that actually owns that score, not the qualitative winner.
    best_supplier = (
        str(best.get("supplier") or "Unknown")
        if best
        else "No ranked supplier"
    )

    cards = [
        (
            str(len(quotes)),
            "Quotations",
            "Documents analyzed",
            "neutral",
        ),
        (
            str(len(result.get("documents", []) or [])),
            "Documents",
            "Source files",
            "neutral",
        ),
        (
            f"{avg:.1f}%" if avg is not None else "N/A",
            "Completeness",
            "Average extracted coverage",
            "good" if avg is not None and avg >= 85 else "warn",
        ),
        (
            best_label,
            "Top deterministic score",
            best_supplier,
            "good" if best else "neutral",
        ),
    ]

    cols = st.columns(4, gap="small")

    for col, (value, label, sub, tone) in zip(cols, cards):
        with col:
            st.markdown(
                f"""
                <div class="qs-metric {tone}">
                  <div class="qs-metric-value">{value}</div>
                  <div class="qs-metric-label">{label}</div>
                  <div class="qs-metric-sub">
                    {html.escape(str(sub))}
                  </div>
                </div>
                """,
                unsafe_allow_html=True,
            )


def _render_supplier_snapshot(result: dict) -> None:
    scores = result.get("scores", []) or []
    quotes = result.get("quotations", []) or []
    matrix = result.get("comparison_matrix") or build_comparison_matrix(quotes, scores)
    offers = matrix.get("suppliers", []) or []

    if not offers:
        return

    ranked = sorted(
        offers,
        key=lambda item: (
            _safe_score(item.get("score"))
            if _safe_score(item.get("score")) is not None
            else -1
        ),
        reverse=True,
    )
    rows = []
    for rank, item in enumerate(ranked, start=1):
        score = _safe_score(item.get("score"))
        delta = item.get("percent_above_lowest")
        rows.append({
            "#": rank,
            "Quotation": item.get("quote_label") or item.get("supplier") or "Unknown",
            "Supplier": item.get("supplier") or "Unknown",
            "Score": round(score, 1) if score is not None else "Not scored",
            "Quoted total": money(item.get("total_cost"), item.get("currency")),
            "vs lowest": f"{delta:.1f}% above" if delta is not None else "—",
            "Delivery": item.get("delivery_timeline") or "—",
            "Validity": item.get("validity_period") or "—",
        })

    st.markdown(
        '<div class="qs-section-kicker">SUPPLIER RANKING · ALL BIDS</div>',
        unsafe_allow_html=True,
    )
    st.dataframe(
        pd.DataFrame(rows),
        use_container_width=True,
        hide_index=True,
    )

    if not matrix.get("cost_comparable", False):
        reason = matrix.get(
            "cost_comparability_reason",
            "Supplier prices cannot currently be compared reliably.",
        )
        st.info(
            f"Price ranking is unavailable: {reason} "
            "No currency conversion or unlike-currency comparison is performed."
        )


def _render_comparison_workspace(result: dict) -> None:
    """Render the procurement matrix returned by the deterministic engine."""
    quotations = result.get("quotations", []) or []
    scores = result.get("scores", []) or []
    matrix = result.get("comparison_matrix") or build_comparison_matrix(quotations, scores)
    offers = matrix.get("suppliers", []) or []
    line_items = matrix.get("line_items", []) or []
    reconciliation = matrix.get("pricing_reconciliation", []) or []

    if not offers:
        st.info("No quotation comparison data is available yet.")
        return

    comparable = bool(matrix.get("cost_comparable"))
    lowest_price = matrix.get("lowest_price")
    lowest_quote = next(
        (
            item for item in offers
            if item.get("total_cost") == lowest_price and lowest_price is not None
        ),
        {},
    )
    scored_quotes = [
        item for item in offers
        if _safe_score(item.get("score")) is not None
    ]
    best_scored_quote = max(
        scored_quotes,
        key=lambda item: _safe_score(item.get("score")),
        default={},
    )
    best_score = _safe_score(best_scored_quote.get("score"))

    metric_cols = st.columns(5, gap="small")
    metric_cols[0].metric("Quotes compared", len(offers))
    metric_cols[1].metric(
        "Lowest comparable offer",
        money(lowest_price, matrix.get("currency")) if comparable else "Not comparable",
        help=lowest_quote.get("quote_label") or lowest_quote.get("supplier") or "",
    )
    metric_cols[2].metric(
        "Highest weighted score",
        f"{best_score:.1f} / 100" if best_score is not None else "Not scored",
        help=best_scored_quote.get("quote_label") or best_scored_quote.get("supplier") or "",
    )
    metric_cols[3].metric(
        "Price spread",
        money(matrix.get("price_spread"), matrix.get("currency"))
        if comparable and matrix.get("price_spread") is not None
        else "—",
    )
    metric_cols[4].metric("Distinct line items", len(line_items))

    if comparable:
        st.success(
            f"Total prices can be compared in {matrix.get('currency')}. "
            "The lowest offer is a price reference, not an automatic award decision."
        )
    else:
        st.warning(
            matrix.get("cost_comparability_reason")
            or "Total prices are not directly comparable. Review currency and missing-price information."
        )

    if (
        lowest_quote
        and best_scored_quote
        and lowest_quote.get("quote_label") != best_scored_quote.get("quote_label")
    ):
        st.info(
            "The lowest-priced quotation and highest-scoring quotation are different. "
            "Review the commercial trade-offs before selecting a supplier."
        )

    unpriced_quotes = [
        item for item in offers
        if _safe_score(item.get("total_cost")) is None
    ]
    if unpriced_quotes:
        labels = ", ".join(
            str(item.get("quote_label") or item.get("supplier") or "Unknown")
            for item in unpriced_quotes
        )
        st.warning(
            f"No numeric grand total was extracted for: {labels}. "
            "These quotations are excluded from the total-price ranking; verify the source documents."
        )

    st.markdown(
        '<div class="qs-section-kicker qs-section-spaced">QUOTE-BY-QUOTE COMPARISON</div>',
        unsafe_allow_html=True,
    )
    supplier_rows = []
    for item in offers:
        delta = item.get("percent_above_lowest")
        supplier_rows.append({
            "Quotation": item.get("quote_label") or item.get("supplier") or "Unknown",
            "Supplier": item.get("supplier") or "Unknown",
            "Reference": item.get("quote_reference") or "—",
            "Source file": item.get("source_document") or "—",
            "Quoted total": money(item.get("total_cost"), item.get("currency")),
            "vs lowest": f"{delta:.1f}% above" if delta is not None else "—",
            "Score": (
                f"{_safe_score(item.get('score')):.1f} / 100"
                if _safe_score(item.get("score")) is not None
                else "Not scored"
            ),
            "Delivery": item.get("delivery_timeline") or "—",
            "Payment terms": item.get("payment_terms") or "—",
            "Warranty": item.get("warranty") or "—",
            "Support": item.get("support") or "—",
            "Validity": item.get("validity_period") or "—",
        })
    st.dataframe(
        pd.DataFrame(supplier_rows),
        use_container_width=True,
        hide_index=True,
    )

    st.markdown(
        '<div class="qs-section-kicker qs-section-spaced">LINE-ITEM & SCOPE COMPARISON</div>',
        unsafe_allow_html=True,
    )
    if not line_items:
        st.info(
            "No itemized rows were extracted. Supplier totals and commercial terms "
            "are still available above; check the source quotations for missing scope."
        )
    else:
        line_summary = []
        line_offer_rows = []
        for item in line_items:
            item_offers = item.get("offers", []) or []
            currency = next(
                (offer.get("currency") for offer in item_offers if offer.get("currency")),
                "",
            )
            line_summary.append({
                "Item / scope": item.get("description") or "Unlabelled item",
                "Offers found": len(item_offers),
                "Unit prices comparable": "Yes" if item.get("unit_price_comparable") else "No",
                "Lowest unit price": (
                    money(item.get("lowest_unit_price"), currency)
                    if item.get("lowest_unit_price") is not None else "—"
                ),
                "Highest unit price": (
                    money(item.get("highest_unit_price"), currency)
                    if item.get("highest_unit_price") is not None else "—"
                ),
                "Not listed in quotation(s)": ", ".join(item.get("not_listed_by") or []) or "—",
            })
            for offer in item_offers:
                line_offer_rows.append({
                    "Item / scope": item.get("description"),
                    "Quotation": offer.get("quote_label") or offer.get("supplier"),
                    "Supplier": offer.get("supplier"),
                    "Reference": offer.get("quote_reference") or "—",
                    "Quantity": offer.get("quantity"),
                    "Unit": offer.get("unit") or "—",
                    "Unit price": money(offer.get("unit_price"), offer.get("currency")),
                    "Line total": money(offer.get("total_price"), offer.get("currency")),
                    "Notes": offer.get("notes") or "—",
                    "Comparable unit price": "Yes" if item.get("unit_price_comparable") else "No",
                })

        st.dataframe(
            pd.DataFrame(line_summary),
            use_container_width=True,
            hide_index=True,
        )
        if line_offer_rows:
            with st.expander("Inspect every extracted line-item offer", expanded=False):
                st.dataframe(
                    pd.DataFrame(line_offer_rows),
                    use_container_width=True,
                    hide_index=True,
                )
        st.caption(
            "Only exact normalized item descriptions are automatically aligned; similar wording stays separate. "
            "A line item marked “not listed” is not automatically treated as excluded. "
            "Confirm scope and wording in the cited source document."
        )

    st.markdown(
        '<div class="qs-section-kicker qs-section-spaced">PRICE RECONCILIATION</div>',
        unsafe_allow_html=True,
    )
    if reconciliation:
        reconciliation_rows = []
        for item in reconciliation:
            currency = item.get("currency")
            tax_included = item.get("tax_included")
            reconciliation_rows.append({
                "Quotation": item.get("quote_label") or item.get("supplier") or "Unknown",
                "Supplier": item.get("supplier") or "Unknown",
                "Reference": item.get("quote_reference") or "—",
                "Subtotal": money(item.get("subtotal"), currency),
                "Tax": money(item.get("tax_amount"), currency),
                "Shipping": money(item.get("shipping_cost"), currency),
                "Discount": money(item.get("discount_amount"), currency),
                "Other charges": money(item.get("additional_charges"), currency),
                "Stated total": money(item.get("stated_total"), currency),
                "Calculated total": money(
                    item.get("calculated_total_from_reported_components"), currency
                ) if item.get("calculated_total_from_reported_components") is not None else "—",
                "Difference": money(item.get("difference"), currency)
                if item.get("difference") is not None else "—",
                "Tax treatment": (
                    "Included" if tax_included is True
                    else "Excluded" if tax_included is False
                    else "Not stated"
                ),
                "Check": str(item.get("status") or "unknown").replace("_", " ").title(),
            })
        st.dataframe(
            pd.DataFrame(reconciliation_rows),
            use_container_width=True,
            hide_index=True,
        )
        st.caption(
            "Reconciliation uses only components explicitly reported in each quotation. "
            "Partial checks are not treated as a confirmed match."
        )
    else:
        st.info("There is not enough stated price-component data to reconcile totals.")


def _render_market_context(result: dict) -> None:
    market = result.get("market") or {}
    if not market:
        st.info(
            "Market context was not requested for this run. "
            "It is optional and never replaces the supplier's own quotation evidence."
        )
        return

    insights = market.get("insights") or {}
    if insights.get("status") != "success":
        st.info(
            insights.get("message")
            or "External market context is unavailable. The supplier comparison remains valid."
        )
        return

    sources = insights.get("results") or []
    if not sources:
        st.info("The market lookup completed but returned no source results.")
        return

    st.caption(
        "External context is directional only. Verify scope, geography, tax, date and "
        "product specifications before treating a market reference as comparable."
    )
    for item in sources:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "Market reference")
        content = str(item.get("content") or item.get("snippet") or "")
        url = str(item.get("url") or "")
        with st.container(border=True):
            st.markdown(f"**{title}**")
            if content:
                st.write(content)
            if url.startswith(("https://", "http://")):
                st.link_button("Open source", url)


def _evidence_confidence(result: dict) -> tuple[str, str]:
    """Estimate extraction confidence from validated field coverage only."""
    quotes = result.get("quotations", []) or []
    validation = result.get("validation", []) or []

    if isinstance(validation, dict):
        validation = validation.get("validation", []) or []

    validation = [item for item in validation if isinstance(item, dict)]

    if not quotes:
        return "Low", "No quotations are available for evidence assessment."

    if not validation:
        return "Low", "Extraction validation data is unavailable."

    if len(validation) < len(quotes):
        return (
            "Low",
            f"Extraction validation covers {len(validation)} of {len(quotes)} quotations.",
        )

    completeness_scores = [
        score
        for item in validation
        for score in [_safe_score(item.get("completeness_score"))]
        if score is not None and 0 <= score <= 100
    ]

    if len(completeness_scores) < len(quotes):
        return "Low", "One or more quotations have no valid completeness score."

    missing_count = 0
    for item in validation:
        missing_fields = item.get("missing_fields") or []
        if isinstance(missing_fields, str):
            missing_fields = [missing_fields]
        if isinstance(missing_fields, (list, tuple, set)):
            missing_count += sum(
                1
                for field in missing_fields
                if field is not None and str(field).strip()
            )

    average_completeness = sum(completeness_scores) / len(completeness_scores)

    if len(quotes) >= 3 and average_completeness >= 90 and missing_count <= 2:
        return (
            "High",
            "Three or more quotations have strong validated field coverage.",
        )

    if len(quotes) >= 2 and average_completeness >= 80 and missing_count <= 5:
        return (
            "High",
            "All quotations have good validated field coverage.",
        )

    if average_completeness >= 80 and missing_count <= 4:
        return (
            "Moderate",
            "Extracted fields are reasonably complete, but the comparison set is limited.",
        )

    return (
        "Low",
        "Material quotation fields are missing or extracted coverage is limited.",
    )


def _render_decision_cockpit(result: dict) -> None:
    scores = result.get("scores", []) or []
    quotes = result.get("quotations", []) or []
    risks = result.get("risks", []) or []

    rec = (
        (result.get("recommendation", {}) or {})
        .get("recommendations", {})
        or {}
    )

    primary = rec.get("primary_recommendation", {}) or {}
    best = _top_score(scores)

    deterministic_supplier = str(
        (best or {}).get("supplier") or "No scored supplier"
    )

    qualitative_supplier = str(
        primary.get("supplier") or ""
    ).strip()

    recommendation_differs = bool(
        qualitative_supplier
        and best
        and qualitative_supplier.casefold()
        != deterministic_supplier.casefold()
    )

    if qualitative_supplier:
        supplier = qualitative_supplier

        supplier_heading = (
            "QUALITATIVE RECOMMENDATION"
            if recommendation_differs
            else "RECOMMENDED SUPPLIER"
        )
    elif best:
        supplier = deterministic_supplier
        supplier_heading = "TOP DETERMINISTIC RANKING"
    else:
        supplier = "No recommendation"
        supplier_heading = "RECOMMENDATION STATUS"

    score = _safe_score(
        (best or {}).get("score")
    )

    if primary.get("reason"):
        reason = str(primary["reason"])
    elif best:
        reason = (
            "This supplier has the highest deterministic score "
            "based on the available configured criteria."
        )
    else:
        reason = "No supplier recommendation was returned."

    confidence, confidence_reason = _evidence_confidence(result)

    risk_count = count_risk_findings(risks)

    score_label = (
        f"{score:.1f} / 100"
        if score is not None
        else "Not scored"
    )

    score_tone = (
        "good"
        if score is not None and score >= 85
        else (
            "warn"
            if score is not None and score >= 70
            else "neutral"
        )
    )

    confidence_class = (
        "good"
        if confidence == "High"
        else (
            "warn"
            if confidence == "Moderate"
            else "danger"
        )
    )

    components = []

    if best:
        component_map = [
            ("Cost", best.get("cost_score")),
            ("Completeness", best.get("completeness_score")),
            ("Timeline", best.get("timeline_score")),
            ("Terms", best.get("terms_score")),
            ("Risk", best.get("risk_score")),
        ]

        for label, value in component_map:
            val = _safe_score(value)

            if val is not None:
                components.append((label, val))

    strong = sorted(
        components,
        key=lambda item: item[1],
        reverse=True,
    )[:3]

    strengths_html = "".join(
        (
            f'<span class="qs-reason-chip">'
            f'<span>✓</span>{html.escape(label)} {value:.0f}'
            f'</span>'
        )
        for label, value in strong
    )

    risk_html = (
        '<span class="qs-risk-count">'
        '✓ No material risks surfaced'
        '</span>'
        if not risk_count
        else (
            '<span class="qs-risk-count danger">'
            f'⚠ {risk_count} risk item(s) require review'
            '</span>'
        )
    )

    st.markdown(
        f"""
        <div class="qs-decision-hero">
          <div class="qs-decision-main">
            <div class="qs-reco-kicker">
              {html.escape(supplier_heading)}
            </div>
            <div class="qs-decision-supplier">
              🥇 {html.escape(supplier)}
            </div>
            <div class="qs-decision-reason">
              {html.escape(reason)}
            </div>
            <div class="qs-strengths-label">
              Deterministic strengths · {html.escape(deterministic_supplier)}
            </div>
            <div class="qs-reason-row">{strengths_html}</div>
          </div>
          <div class="qs-score-panel {score_tone}">
            <div class="qs-score-label">
              TOP DETERMINISTIC SCORE
            </div>
            <div class="qs-score-value">{score_label}</div>
            <div class="qs-score-sub">
              Score belongs to {html.escape(deterministic_supplier)}.
              Calculated from the configured criteria.
            </div>
          </div>
        </div>
        <div class="qs-decision-meta-grid">
          <div class="qs-decision-meta-card {confidence_class}">
            <span>EVIDENCE CONFIDENCE</span>
            <strong>{confidence}</strong>
            <small>{html.escape(confidence_reason)}</small>
          </div>
          <div class="qs-decision-meta-card">
            <span>SUPPLIER SET</span>
            <strong>{len(quotes)}</strong>
            <small>quotation(s) compared</small>
          </div>
          <div class="qs-decision-meta-card {'danger' if risk_count else 'good'}">
            <span>RISK REVIEW</span>
            <strong>{risk_count}</strong>
            <small>
              {'item(s) require review' if risk_count else 'no material risks surfaced'}
            </small>
          </div>
          <div class="qs-decision-meta-card">
            <span>SOURCE COVERAGE</span>
            <strong>{len(result.get('documents', []) or [])}</strong>
            <small>source file(s) analyzed</small>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if recommendation_differs:
        st.warning(
            f"The qualitative recommendation names {supplier}, while "
            f"{deterministic_supplier} has the highest deterministic score "
            f"({score_label}). Review the qualitative rationale and "
            "supplier evidence before making a procurement decision.",
            icon="⚖️",
        )

    st.markdown(
        f'<div class="qs-section-kicker qs-section-spaced">'
        f'SCORING BREAKDOWN — {html.escape(deterministic_supplier)}'
        f'</div>',
        unsafe_allow_html=True,
    )

    weights = (
        (best or {}).get("weights")
        or result.get("weights")
        or {}
    )

    if best and components:
        cols = st.columns(len(components), gap="small")

        for col, (label, value) in zip(cols, components):
            weight = _safe_score(weights.get(label.lower(), 0)) or 0.0

            with col:
                st.markdown(
                    f"""
                    <div class="qs-score-breakdown">
                      <div class="qs-score-breakdown-top">
                        <strong>{html.escape(label)}</strong>
                        <span>{value:.0f}</span>
                      </div>
                      <div class="qs-score-track">
                        <span style="width:{max(0, min(100, value)):.1f}%"></span>
                      </div>
                      <small>
                        {weight * 100:.0f}% weight ·
                        contribution {value * weight:.1f}
                      </small>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )

    st.markdown(
        f'<div class="qs-section-kicker qs-section-spaced">'
        f'WHY {html.escape(deterministic_supplier.upper())} '
        f'SCORED HIGHEST'
        f'</div>',
        unsafe_allow_html=True,
    )

    reason_cols = st.columns(3, gap="small")

    for col, (label, value) in zip(reason_cols, strong):
        with col:
            st.markdown(
                f"""
                <div class="qs-why-card">
                  <span>✓</span>
                  <strong>{html.escape(label)}</strong>
                  <small>
                    Deterministic component score: {value:.0f}/100.
                  </small>
                </div>
                """,
                unsafe_allow_html=True,
            )

    if not strong:
        st.caption(
            "The available result does not contain component-level "
            "scoring details."
        )

    st.markdown(
        f'<div class="qs-risk-inline">{risk_html}</div>',
        unsafe_allow_html=True,
    )


def _render_recommendation(
    result: dict,
    *,
    show_award_checklist: bool = True,
) -> None:
    rec = (
        (result.get("recommendation", {}) or {})
        .get("recommendations", {})
        or {}
    )

    primary = rec.get("primary_recommendation", {}) or {}

    if not primary:
        st.info(
            "No qualitative recommendation was requested or generated."
        )
        return

    supplier = html.escape(
        str(primary.get("supplier") or "Recommended supplier")
    )

    reason = html.escape(
        str(
            primary.get("reason")
            or "Recommendation details are available below."
        )
    )

    st.markdown(
        f"""
        <div class="qs-recommendation-card">
          <div class="qs-reco-kicker">RECOMMENDED OPTION</div>
          <div class="qs-reco-title">{supplier}</div>
          <div class="qs-reco-copy">{reason}</div>
          <div class="qs-reco-foot">
            Evidence-backed qualitative recommendation ·
            numeric ranking remains deterministic
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    matrix_offers = (
        (result.get("comparison_matrix") or {}).get("suppliers")
        or []
    )
    recommended_bids = [
        item for item in matrix_offers
        if str(item.get("supplier") or "").strip().casefold()
        == str(primary.get("supplier") or "").strip().casefold()
    ]
    if len(recommended_bids) > 1:
        quote_labels = ", ".join(
            str(item.get("quote_label") or item.get("supplier") or "Bid")
            for item in recommended_bids
        )
        st.info(
            f"The recommendation is supplier-level. Multiple bids from {primary.get('supplier')} "
            f"are present ({quote_labels}); compare their individual scores and scope before choosing a revision."
        )

    alternatives = rec.get("alternatives", []) or []
    if alternatives:
        st.markdown(
            '<div class="qs-section-kicker qs-section-spaced">ALTERNATIVE BIDS</div>',
            unsafe_allow_html=True,
        )
        for index, alternative in enumerate(alternatives, start=1):
            if not isinstance(alternative, dict):
                continue
            alternative_supplier = str(
                alternative.get("supplier") or f"Alternative {index}"
            )
            alternative_reason = str(
                alternative.get("reason") or "No additional explanation was provided."
            )
            confidence = str(alternative.get("confidence") or "Not stated")
            with st.container(border=True):
                st.markdown(f"**{index}. {alternative_supplier}**")
                st.write(alternative_reason)
                st.caption(f"Qualitative confidence: {confidence}")

    risk_assessment = rec.get("risk_assessment", []) or []
    if risk_assessment:
        st.markdown(
            '<div class="qs-section-kicker qs-section-spaced">DECISION CONSIDERATIONS</div>',
            unsafe_allow_html=True,
        )
        for item in risk_assessment:
            if item is not None and str(item).strip():
                st.warning(str(item))

    action_items = rec.get("action_items", []) or []
    if action_items and show_award_checklist:
        st.markdown(
            '<div class="qs-section-kicker qs-section-spaced">BEFORE AWARDING</div>',
            unsafe_allow_html=True,
        )
        for index, item in enumerate(action_items, start=1):
            if item is not None and str(item).strip():
                st.checkbox(str(item), key=f"qs-award-check-{index}")

    with st.expander("Inspect full recommendation payload", expanded=False):
        st.json(rec)


def _render_risks(result: dict) -> None:
    # Empty supplier risk records are not actual risk findings.
    risks = [
        risk
        for risk in (result.get("risks") or [])
        if isinstance(risk, dict)
        and count_risk_findings([risk]) > 0
    ]

    validation = result.get("validation", []) or []

    if not risks:
        st.markdown(
            """
            <div class="qs-success-card">
              <span>✓</span>
              <div>
                <strong>No material risks surfaced.</strong>
                <div>
                  Validation data is still available below for inspection.
                </div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        for risk in risks:
            level = str(
                risk.get("level") or "medium"
            ).lower()

            tone = (
                "danger"
                if level in {"critical", "high"}
                else "warn"
            )

            supplier = html.escape(
                str(risk.get("supplier") or "Supplier")
            )

            level_display = html.escape(level.upper())

            risk_items = risk.get("items") or []

            if isinstance(risk_items, str):
                risk_items = [risk_items]

            items = "".join(
                f"<li>{html.escape(str(item))}</li>"
                for item in risk_items
                if item is not None and str(item).strip()
            )

            if not items:
                continue

            st.markdown(
                f"""
                <div class="qs-risk-card {tone}">
                  <div class="qs-risk-top">
                    <strong>{supplier}</strong>
                    <span>{level_display}</span>
                  </div>
                  <ul>{items}</ul>
                </div>
                """,
                unsafe_allow_html=True,
            )

    anomalies = result.get("price_anomalies", []) or []
    if anomalies:
        st.markdown(
            '<div class="qs-section-kicker qs-section-spaced">PRICE ANOMALIES</div>',
            unsafe_allow_html=True,
        )
        anomaly_rows = []
        for anomaly in anomalies:
            deviation = _safe_score(anomaly.get("deviation_percent"))
            direction = str(anomaly.get("direction") or "unknown").title()
            anomaly_rows.append({
                "Supplier": anomaly.get("supplier") or "Unknown",
                "Quoted price": money(
                    anomaly.get("total_cost"), anomaly.get("currency")
                ),
                "Comparison median": money(
                    anomaly.get("median_cost"), anomaly.get("currency")
                ),
                "Deviation": (
                    f"{abs(deviation):.1f}% {direction.lower()}"
                    if deviation is not None else "—"
                ),
                "Review": (
                    "Check scope, quantity and specifications"
                    if direction.lower() == "high"
                    else "Confirm unusually low price and omissions"
                    if direction.lower() == "low"
                    else "Manual review required"
                ),
            })
        st.dataframe(
            pd.DataFrame(anomaly_rows),
            use_container_width=True,
            hide_index=True,
        )
        st.caption(
            "An anomaly is a prompt for human review, not proof of overpricing, "
            "underpricing or supplier misconduct."
        )
    else:
        st.caption("No eligible price outliers were detected in comparable quotations.")

    if isinstance(validation, dict):
        validation = validation.get("validation", []) or []

    if validation:
        st.markdown(
            '<div class="qs-section-kicker qs-section-spaced">'
            'VALIDATION</div>',
            unsafe_allow_html=True,
        )

        st.dataframe(
            pd.DataFrame(validation),
            use_container_width=True,
            hide_index=True,
        )


def _render_evidence(result: dict) -> None:
    evidence = result.get("evidence", []) or []

    if not evidence:
        st.info("No document-level evidence records were returned for this analysis.")
    else:
        for item in evidence:
            location = item.get("location", "Source")
            source = item.get("source", "Evidence")

            with st.expander(
                f"{location} · {source}",
                expanded=False,
            ):
                st.markdown(item.get("text", ""))

    quotations = result.get("quotations", []) or []
    if quotations:
        st.markdown("### Field-level source evidence")
        st.caption(
            "Each reference links an extracted commercial field to the source "
            "passage that positively matched it. Missing references remain "
            "unverified and require review in the original quotation."
        )
        for index, quotation in enumerate(quotations, 1):
            supplier = quotation.get("supplier") or "Unknown supplier"
            quote_ref = quotation.get("quote_reference") or f"Quotation {index}"
            field_evidence = quotation.get("field_evidence")
            if not isinstance(field_evidence, dict):
                field_evidence = {}
            with st.expander(f"{supplier} · {quote_ref}", expanded=False):
                if not field_evidence:
                    st.warning(
                        "No material quotation fields were positively matched "
                        "to the captured source passages. Review the original document."
                    )
                    continue
                for field, references in field_evidence.items():
                    st.markdown(f"**{str(field).replace('_', ' ')}**")
                    if not isinstance(references, list) or not references:
                        st.caption("Not verified against a source passage.")
                        continue
                    for reference in references:
                        if not isinstance(reference, dict):
                            continue
                        source = reference.get("source") or "Source document"
                        location = reference.get("location") or "Location not recorded"
                        st.caption(f"{source} · {location}")
                        excerpt = reference.get("excerpt")
                        if isinstance(excerpt, str) and excerpt:
                            st.write(excerpt)


def _render_document_coverage(result: dict) -> None:
    """Show which uploaded sources actually contributed quotation records."""
    documents = result.get("documents", []) or []
    if not documents:
        return

    rows = []
    for document in documents:
        quotations = document.get("quotations", []) or []
        status = document.get("extraction_status") or (
            "extracted" if quotations else "needs_review"
        )
        rows.append({
            "Source file": document.get("source") or "Unknown file",
            "Quotations extracted": len(quotations),
            "Status": str(status).replace("_", " ").title(),
            "Extraction passes": document.get("extraction_attempts", 0),
            "Readable characters": document.get("characters", 0),
            "Truncated": "Yes" if document.get("truncated") else "No",
        })

    issues = result.get("extraction_issues", []) or []
    with st.expander(
        f"Document extraction audit · {len(documents)} source file(s)",
        expanded=bool(issues),
    ):
        st.dataframe(
            pd.DataFrame(rows),
            use_container_width=True,
            hide_index=True,
        )
        for issue in issues:
            source = issue.get("source") or "A source file"
            message = issue.get("message") or (
                "No quotation record was extracted. "
                "Review the document and try again."
            )
            st.warning(f"{source}: {message}")


def _render_export_center(result: dict) -> None:
    st.markdown(
        '<div class="qs-section-kicker qs-section-spaced">'
        'EXPORT ANALYSIS'
        '</div>',
        unsafe_allow_html=True,
    )

    st.caption(
        "Download the extracted supplier data, deterministic scoring, "
        "validation results and risk findings."
    )

    excel_col, csv_col, json_col = st.columns(3, gap="small")

    with excel_col:
        st.download_button(
            "Excel workbook",
            data=analysis_xlsx(result),
            file_name="quotesense-analysis.xlsx",
            mime=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            icon=":material/table_view:",
            use_container_width=True,
            key="qs-export-excel",
        )

    with csv_col:
        st.download_button(
            "Supplier CSV",
            data=quotations_csv(result),
            file_name="quotesense-suppliers.csv",
            mime="text/csv",
            icon=":material/csv:",
            use_container_width=True,
            key="qs-export-csv",
        )

    with json_col:
        st.download_button(
            "Full analysis JSON",
            data=analysis_json(result),
            file_name="quotesense-analysis.json",
            mime="application/json",
            icon=":material/data_object:",
            use_container_width=True,
            key="qs-export-json",
        )


def main():
    agent = get_agent(portfolio_token)

    _render_header(
        agent,
        session_active,
        gateway_mode,
        session_provider,
        session_model,
    )

    _render_hero()

    with st.sidebar:
        st.markdown(
            '<div class="qs-sidebar-brand">'
            '<span class="qs-sidebar-mark">$</span>'
            '<div><strong>QUOTESENSE</strong>'
            '<small>PROCUREMENT INTELLIGENCE</small></div>'
            '</div>',
            unsafe_allow_html=True,
        )

        st.markdown(
            '<div class="qs-sidebar-title">Decision workspace</div>',
            unsafe_allow_html=True,
        )

        session_chip = (
            "<span>Session · active</span>"
            if session_active
            else (
                "<span>Session · required</span>"
                if gateway_mode
                else ""
            )
        )

        st.markdown(
            f'<div class="qs-meta-chips">'
            f'<span>Provider · {session_provider or agent.llm.provider}</span>'
            f'<span>Model · {session_model or agent.llm.model}</span>'
            f'{session_chip}</div>',
            unsafe_allow_html=True,
        )

        st.markdown(
            '<div class="qs-sidebar-note">'
            'Configure criteria, upload supplier quotations, then run '
            'the transparent scoring pipeline.'
            '</div>',
            unsafe_allow_html=True,
        )

        query = st.text_area(
            "Analysis request",
            (
                "Compare the quotations, explain trade-offs, identify "
                "risks, and recommend the strongest option."
            ),
            height=120,
        )

        criteria = st.multiselect(
            "Criteria",
            [
                "cost",
                "completeness",
                "timeline",
                "terms",
                "risk",
            ],
            [
                "cost",
                "completeness",
                "timeline",
                "terms",
                "risk",
            ],
        )

        with st.expander("Scoring weights", expanded=False):
            st.caption(
                "Set the relative importance of each factor. QuoteSense "
                "normalizes these values before deterministic scoring."
            )
            weight_values = {}
            for criterion, default_weight in config.DEFAULT_WEIGHTS.items():
                weight_values[criterion] = st.slider(
                    criterion.replace("_", " ").title(),
                    min_value=0,
                    max_value=100,
                    value=int(round(default_weight * 100)),
                    step=5,
                    format="%d%%",
                    key=f"qs-weight-{criterion}",
                ) / 100
            weight_total = sum(weight_values.values())
            if weight_total > 0:
                effective = {
                    key: value / weight_total
                    for key, value in weight_values.items()
                }
                st.caption(
                    "Effective mix · "
                    + " · ".join(
                        f"{key.title()} {value:.0%}"
                        for key, value in effective.items()
                    )
                )
            else:
                st.warning("Set at least one scoring weight above zero.")

        do_market = st.checkbox(
            "Include optional market context",
            value=False,
            help="Adds external references where the server-side market-search provider is configured.",
        )
        market_query = st.text_input(
            "Market category / region",
            placeholder="e.g. enterprise printers, India",
            disabled=not do_market,
        )
        if do_market and not config.TAVILY_API_KEY:
            st.caption(
                "No server-side market-search key is configured. "
                "Quotation analysis will still run without external context."
            )

        run = st.button(
            "🚀 Analyze quotations",
            type="primary",
            use_container_width=True,
            disabled=(gateway_mode and not session_active),
            help=(
                "Launch QuoteSense from the portfolio to start a secure AI session."
                if gateway_mode and not session_active
                else (
                    "Run quotation extraction, scoring, validation "
                    "and recommendation."
                )
            ),
        )

        if gateway_mode and not session_active:
            debug = st.session_state.get("gateway_debug") or {}
            auth_rejected = debug.get("status_code") in {401, 403}

            if portfolio_token or auth_rejected:
                st.error(
                    "The portfolio AI session is invalid or expired. "
                    "Start a fresh AI session in the portfolio and "
                    "launch QuoteSense again."
                )

                if debug:
                    with st.expander(
                        "Debug: gateway response (temporary)",
                        expanded=True,
                    ):
                        st.text_area(
                            "Raw diagnostic (copy this)",
                            value=(
                                f"URL: {debug.get('url')}\n"
                                f"Status: {debug.get('status_code')}\n"
                                f"Server: {debug.get('server', '')}\n"
                                f"Cache-Control: {debug.get('cache_control', '')}\n"
                                f"CF-Cache-Status: {debug.get('cf_cache_status', '')}\n"
                                f"Age: {debug.get('age', '')}\n"
                                f"ETag: {debug.get('etag', '')}\n"
                                f"Body: {debug.get('body')}"
                            ),
                            height=220,
                        )
            else:
                st.warning(
                    "Portfolio AI session required. Launch QuoteSense "
                    "from your portfolio to enable analysis."
                )

            st.link_button(
                "Open portfolio",
                "https://asaifali-portfolio.vercel.app",
                use_container_width=True,
            )

        st.divider()

        st.markdown(
            '<div class="qs-sidebar-kicker">SYSTEM</div>',
            unsafe_allow_html=True,
        )

        st.markdown(
            f'<div class="qs-sidebar-health">'
            f'<div><span class="qs-status-dot"></span> '
            f'{"Gateway session active" if session_active else "Local / session ready"}'
            f'</div>'
            f'<small>{session_provider or agent.llm.provider} · '
            f'{session_model or agent.llm.model}</small>'
            f'<small>'
            f'{len(st.session_state.get("result", {}).get("quotations", []) or []) if st.session_state.get("result") else 0} '
            f'analyzed quotations</small>'
            f'</div>',
            unsafe_allow_html=True,
        )

        st.markdown(
            '<div class="qs-sidebar-kicker qs-sidebar-workflow">'
            'WORKFLOW</div>',
            unsafe_allow_html=True,
        )

        st.markdown(
            '<div class="qs-side-step">01 · Extract supplier terms</div>',
            unsafe_allow_html=True,
        )

        st.markdown(
            '<div class="qs-side-step">02 · Score deterministically</div>',
            unsafe_allow_html=True,
        )

        st.markdown(
            '<div class="qs-side-step">'
            '03 · Explain risk + recommendation</div>',
            unsafe_allow_html=True,
        )

    st.markdown(
        """
        <div class="qs-upload-head">
          <div>
            <div class="qs-upload-kicker">SUPPLIER INPUT</div>
            <div class="qs-upload-title">
              Drop supplier quotations here
            </div>
            <div class="qs-upload-copy">
              Add one or more source files. QuoteSense will extract terms,
              normalize suppliers, and keep the decision logic inspectable.
            </div>
          </div>
          <div class="qs-upload-badge">
            <span>PDF</span>
            <span>DOCX</span>
            <span>TXT</span>
            <span>XLSX</span>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    uploaded = st.file_uploader(
        "Supplier quotation files",
        type=[
            extension.lstrip(".")
            for extension in config.SUPPORTED_FORMATS
        ],
        accept_multiple_files=True,
        label_visibility="collapsed",
        help=(
            f"PDF, DOCX, TXT or XLSX. Up to {config.MAX_FILE_SIZE_MB} MB "
            f"per file, {config.MAX_UPLOAD_FILES} files, and "
            f"{config.MAX_TOTAL_UPLOAD_SIZE_MB} MB combined."
        ),
    )

    upload_error = validate_uploaded_files(
        uploaded or [],
        max_files=config.MAX_UPLOAD_FILES,
        max_file_bytes=config.MAX_FILE_SIZE_MB * 1024 * 1024,
        max_total_bytes=config.MAX_TOTAL_UPLOAD_SIZE_MB * 1024 * 1024,
    )
    if uploaded:
        with st.expander(f"Review uploaded files · {len(uploaded)} selected", expanded=True):
            st.dataframe(
                pd.DataFrame([
                    {
                        "File": item.name,
                        "Format": os.path.splitext(item.name)[1].upper().lstrip("."),
                        "Size": f"{getattr(item, 'size', 0) / (1024 * 1024):.2f} MB",
                    }
                    for item in uploaded
                ]),
                use_container_width=True,
                hide_index=True,
            )
    if upload_error and not run:
        st.error(upload_error)

    _render_workspace_status(
        uploaded,
        st.session_state.get("result"),
        len(criteria),
    )

    result = st.session_state.get("result")

    _render_pipeline(bool(result))

    if not uploaded:
        _render_empty_state(uploaded)

        if result:
            st.info(
                "No documents are currently selected. Showing the "
                "results from the last completed analysis."
            )

            if st.button(
                "Clear previous results",
                icon=":material/delete_sweep:",
            ):
                st.session_state.pop("result", None)
                st.rerun()

    else:
        st.markdown(
            f'<div class="qs-file-state">'
            f'<strong>{len(uploaded)} quotation(s) ready</strong>'
            f'<span>Review the files, then run analysis.</span>'
            f'</div>',
            unsafe_allow_html=True,
        )

        current_files = [
            item.name
            for item in uploaded
        ]

        previous_files = (
            result.get("uploaded_files", [])
            if result
            else []
        )

        if result and current_files != previous_files and not run:
            st.warning(
                "These documents have not been analyzed yet. "
                "Click Analyze quotations to replace the previous result set."
            )

    if run:
        if gateway_mode and not session_active:
            st.warning(
                "Your portfolio AI session is missing or has expired. "
                "Launch QuoteSense from the portfolio and try again."
            )

        elif not uploaded:
            st.warning(
                "Please upload at least one quotation before starting an analysis."
            )

        elif upload_error:
            st.error(upload_error)

        elif sum(weight_values.values()) <= 0:
            st.error("At least one scoring weight must be greater than zero.")

        else:
            paths = []
            metadata = []

            try:
                for item in uploaded:
                    suffix = os.path.splitext(item.name)[1].lower()
                    fd, path = tempfile.mkstemp(suffix=suffix)
                    paths.append(path)

                    try:
                        with os.fdopen(fd, "wb") as tmp:
                            tmp.write(item.getvalue())
                    except Exception:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                        raise

                    metadata.append(item.name)

                progress = st.progress(
                    0,
                    text="Extracting quotations…",
                )

                with st.spinner(
                    "Running multi-document quotation pipeline…"
                ):
                    progress.progress(
                        35,
                        text="Extracting structured fields…",
                    )

                    result = agent.process_documents(
                        paths,
                        query=query,
                        criteria=criteria,
                        weights=weight_values,
                        do_market=do_market,
                        market_query=market_query.strip(),
                    )

                    progress.progress(
                        78,
                        text="Scoring suppliers and validating terms…",
                    )

                    result["uploaded_files"] = metadata
                    result["analysis_settings"] = {
                        "criteria": list(criteria),
                        "weights": result.get("weights") or weight_values,
                        "market_context_requested": bool(do_market),
                    }
                    st.session_state["result"] = result

                    progress.progress(
                        100,
                        text="Recommendation ready",
                    )

                progress.empty()

                st.toast(
                    "Quotation analysis complete",
                    icon="✅",
                )

            except Exception as exc:
                message = str(exc)
                normalized = message.lower()

                if (
                    "401" in normalized
                    or "unauthorized" in normalized
                    or "demo session" in normalized
                    or "bearer" in normalized
                ):
                    _clear_gateway_session()

                    st.error(
                        "Portfolio AI session expired or is no longer valid. "
                        "Return to the portfolio and launch QuoteSense again "
                        "to start a fresh secure session."
                    )

                    st.link_button(
                        "Return to portfolio",
                        "https://asaifali-portfolio.vercel.app",
                        use_container_width=True,
                    )

                else:
                    st.error(f"Analysis failed: {message}")

            finally:
                cleanup_failed = False
                for path in paths:
                    try:
                        os.unlink(path)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        cleanup_failed = True

                if cleanup_failed:
                    st.warning(
                        "QuoteSense could not remove one or more temporary "
                        "upload files. Please check the app host's temporary "
                        "storage permissions."
                    )

    result = st.session_state.get("result")

    if not result:
        return

    st.markdown(
        '<div class="qs-results-title">Decision cockpit</div>',
        unsafe_allow_html=True,
    )

    _render_summary_metrics(result)
    _render_document_coverage(result)
    _render_decision_cockpit(result)
    _render_supplier_snapshot(result)
    _render_export_center(result)

    tabs = st.tabs(
        [
            "Decision",
            "Compare",
            "Quotations",
            "Scoring",
            "Risks & Validation",
            "Recommendation",
            "Market Context",
            "Evidence",
            "Raw",
        ]
    )

    with tabs[0]:
        _render_recommendation(result, show_award_checklist=False)

        if result.get("analysis_settings"):
            with st.expander("Analysis settings used", expanded=False):
                st.json(result["analysis_settings"])

        if result.get("processing_trace"):
            with st.expander("Processing timeline", expanded=False):
                st.dataframe(
                    pd.DataFrame(result["processing_trace"]),
                    use_container_width=True,
                    hide_index=True,
                )

        if result.get("metrics"):
            with st.expander(
                "Execution metrics",
                expanded=False,
            ):
                st.json(result["metrics"])

    with tabs[1]:
        _render_comparison_workspace(result)

    with tabs[2]:
        quotes = result.get("quotations", []) or []
        matrix = result.get("comparison_matrix") or build_comparison_matrix(
            quotes, result.get("scores", []) or []
        )
        quote_rows = matrix.get("suppliers", []) or []
        rows = []
        for index, quote in enumerate(quotes):
            comparison = quote_rows[index] if index < len(quote_rows) else {}
            rows.append({
                "Quotation": comparison.get("quote_label") or _supplier_name(quote),
                "Supplier": _supplier_name(quote),
                "Reference": quote.get("quote_reference") or "—",
                "Source file": quote.get("source_document") or "—",
                "Quoted total": money(quote.get("total_cost"), quote.get("currency")),
                "Subtotal": money(quote.get("subtotal"), quote.get("currency")),
                "Tax": money(quote.get("tax_amount"), quote.get("currency")),
                "Tax included": (
                    "Yes" if quote.get("tax_included") is True
                    else "No" if quote.get("tax_included") is False
                    else "Not stated"
                ),
                "Shipping": money(quote.get("shipping_cost"), quote.get("currency")),
                "Discount": money(quote.get("discount_amount"), quote.get("currency")),
                "Payment terms": quote.get("payment_terms") or quote.get("terms_conditions") or "—",
                "Warranty": quote.get("warranty") or "—",
                "Support": quote.get("support") or "—",
                "Delivery": quote.get("delivery_timeline") or "—",
                "Validity": quote.get("validity_period") or "—",
                "Exclusions": ", ".join(quote.get("exclusions") or []) or "—",
                "Line items": len(quote.get("line_items") or []),
            })
        if rows:
            st.dataframe(
                pd.DataFrame(rows),
                use_container_width=True,
                hide_index=True,
            )

        for index, quote in enumerate(quotes):
            comparison = quote_rows[index] if index < len(quote_rows) else {}
            label = comparison.get("quote_label") or _supplier_name(quote)
            with st.expander(f"Inspect source quotation · {label}"):
                st.write({
                    "Source file": quote.get("source_document"),
                    "Quote reference": quote.get("quote_reference"),
                    "Project / scope": quote.get("project_description"),
                    "Additional charges": quote.get("additional_charges"),
                    "Terms and conditions": quote.get("terms_conditions"),
                    "Exclusions": quote.get("exclusions") or [],
                })
                if quote.get("line_items"):
                    st.dataframe(
                        pd.DataFrame(quote.get("line_items") or []),
                        use_container_width=True,
                        hide_index=True,
                    )

        st.download_button(
            "Download extracted quotations",
            json.dumps(quotes, indent=2),
            "quotations.json",
            "application/json",
            icon=":material/download:",
        )

    with tabs[3]:
        scores = result.get("scores", [])
        applied_weights = result.get("weights") or (
            scores[0].get("weights", {}) if scores else {}
        )
        if applied_weights:
            st.markdown("**Applied scoring weights**")
            st.dataframe(
                pd.DataFrame([
                    {"Criterion": key.title(), "Effective weight": f"{value:.0%}"}
                    for key, value in applied_weights.items()
                ]),
                use_container_width=True,
                hide_index=True,
            )
        if scores:
            st.dataframe(
                pd.DataFrame(scores),
                use_container_width=True,
                hide_index=True,
            )

            st.caption(
                "The ranking is deterministic. The LLM does not "
                "directly control the numeric score."
            )
        else:
            st.info("No scoring records returned.")

    with tabs[4]:
        _render_risks(result)

    with tabs[5]:
        _render_recommendation(result)

    with tabs[6]:
        _render_market_context(result)

    with tabs[7]:
        _render_evidence(result)

    with tabs[8]:
        st.json(result)


if __name__ == "__main__":
    main()
