"""Application orchestration: ingest -> extract -> validate -> score -> reason."""

import json
import logging
import math
import re
import time
from datetime import datetime, timezone

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import config
from harness_telemetry import build_quote_evaluation_metrics, record_event

from .document_processor import DocumentProcessor
from .llm_provider import LLMProvider
from .models import (
    ExtractionResult,
    AnalysisResult,
    RecommendationResult,
    normalize_extraction_payload,
    normalize_analysis_payload,
    normalize_recommendation_payload,
    _extract_amount,
)
from .scoring import (
    validate_quotations,
    score_quotations,
    detect_risks,
    detect_price_anomalies,
    normalize_weights,
    build_comparison_matrix,
)
from .web_search import WebSearch


logger = logging.getLogger(__name__)


_FIELD_PROVENANCE_FIELDS = (
    "quote_reference",
    "quote_date",
    "currency",
    "subtotal",
    "tax_amount",
    "tax_included",
    "shipping_cost",
    "discount_amount",
    "additional_charges",
    "total_cost",
    "payment_terms",
    "terms_conditions",
    "warranty",
    "support",
    "validity_period",
    "delivery_timeline",
)
_NUMERIC_FIELD_LABELS = {
    "subtotal": re.compile(r"\bsub\s*total\b", re.IGNORECASE),
    "tax_amount": re.compile(r"\b(?:tax|gst|vat|sales\s+tax|service\s+tax)\b", re.IGNORECASE),
    "shipping_cost": re.compile(r"\b(?:shipping|freight|delivery\s+charge|transportation)\b", re.IGNORECASE),
    "discount_amount": re.compile(r"\b(?:discount|rebate|less)\b", re.IGNORECASE),
    "additional_charges": re.compile(r"\b(?:additional\s+charges|other\s+charges|handling|miscellaneous\s+charges)\b", re.IGNORECASE),
    "total_cost": re.compile(r"\b(?:grand\s+total|total\s+payable|amount\s+due|quoted\s+total|total\s+cost|total)\b", re.IGNORECASE),
}
_SOURCE_NUMBER_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])[-+]?\d[\d,]*(?:\.\d+)?(?![A-Za-z0-9])"
)
_LINE_ITEM_NUMERIC_LABELS = {
    "quantity": re.compile(r"\b(?:qty|quantity|count)\b", re.IGNORECASE),
    "unit_price": re.compile(r"\b(?:rate|unit\s+price|unit\s+rate|price\s+per\s+unit)\b", re.IGNORECASE),
    "total_price": re.compile(r"\b(?:line\s+total|total\s+price|extended\s+price|line\s+amount)\b", re.IGNORECASE),
}
_TAX_INCLUDED_TERMS = {
    True: (
        "tax included", "tax inclusive", "inclusive of tax", "gst included",
        "gst inclusive", "vat included", "vat inclusive", "including tax",
        "including gst", "including vat",
    ),
    False: (
        "tax excluded", "tax exclusive", "exclusive of tax", "gst extra",
        "vat extra", "excluding tax", "excluding gst", "excluding vat",
        "tax extra", "plus gst", "plus vat", "not inclusive",
    ),
}
_CURRENCY_SYMBOLS = {
    "INR": "₹",
    "EUR": "€",
    "GBP": "£",
    "NGN": "₦",
    "TRY": "₺",
    "THB": "฿",
    "PHP": "₱",
    "ILS": "₪",
    "UAH": "₴",
}


def _normalized_provenance_text(value: str) -> str:
    return "".join(character for character in str(value).casefold() if character.isalnum())


def _source_contains_numeric_value(value: Any, source_text: str) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return False
    for match in _SOURCE_NUMBER_PATTERN.finditer(source_text):
        parsed, _currency = _extract_amount(match.group(0))
        if parsed is not None and math.isclose(
            parsed,
            float(value),
            rel_tol=1e-6,
            abs_tol=0.01,
        ):
            return True
    return False


def _source_supports_line_item_number(field: str, value: Any, source_text: str) -> bool:
    label_pattern = _LINE_ITEM_NUMERIC_LABELS[field]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return False
    for match in _SOURCE_NUMBER_PATTERN.finditer(source_text):
        context_start = max(0, match.start() - 48)
        # Require the line-item label before the numeric value to avoid
        # borrowing a later row/column label.
        if not label_pattern.search(source_text[context_start:match.start()]):
            continue
        parsed, _currency = _extract_amount(match.group(0))
        if parsed is not None and math.isclose(
            parsed,
            float(value),
            rel_tol=1e-6,
            abs_tol=0.01,
        ):
            return True
    return False


def _source_supports_field(field: str, value: Any, source_text: str) -> bool:
    """Match an extracted value to its own field context in the original passage.

    This is deliberately deterministic and conservative. It does not infer
    provenance from a matching number elsewhere in the document.
    """
    if value is None:
        return False

    lowered = source_text.casefold()

    if field == "tax_included":
        if not isinstance(value, bool):
            return False
        return any(term in lowered for term in _TAX_INCLUDED_TERMS[value])

    if field == "currency":
        code = str(value).strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", code):
            return False
        if re.search(rf"(?<![A-Za-z]){re.escape(code)}(?![A-Za-z])", source_text, re.IGNORECASE):
            return True
        symbol = _CURRENCY_SYMBOLS.get(code)
        return bool(symbol and symbol in source_text)

    if field in _NUMERIC_FIELD_LABELS:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            return False
        label_pattern = _NUMERIC_FIELD_LABELS[field]
        for match in _SOURCE_NUMBER_PATTERN.finditer(source_text):
            context_start = max(0, match.start() - 64)
            # Labels must precede the value. A later "Grand Total" label must
            # not make an earlier subtotal number look like the total.
            context = source_text[context_start:match.start()]
            if label_pattern.search(context) and _source_contains_numeric_value(value, match.group(0)):
                return True
        return False

    if not isinstance(value, str):
        return False
    normalized_value = _normalized_provenance_text(value)
    if len(normalized_value) < 3 or len(normalized_value) > 1200:
        return False
    return normalized_value in _normalized_provenance_text(source_text)


def _field_evidence_for_quotation(
    quotation: Dict[str, Any],
    evidence: List[Dict[str, Any]],
) -> Dict[str, List[Dict[str, str]]]:
    source_document = str(quotation.get("source_document") or "").strip()
    result: Dict[str, List[Dict[str, str]]] = {}
    for field in _FIELD_PROVENANCE_FIELDS:
        value = quotation.get(field)
        if value is None:
            continue
        references: List[Dict[str, str]] = []
        for item in evidence:
            if not isinstance(item, dict):
                continue
            source = str(item.get("source") or "").strip()
            if not source or (source_document and source != source_document):
                continue
            excerpt = item.get("text")
            if not isinstance(excerpt, str) or not excerpt.strip():
                continue
            if not _source_supports_field(field, value, excerpt):
                continue
            references.append({
                "source": source,
                "location": str(item.get("location") or "unknown"),
                "excerpt": excerpt[:600],
            })
            if len(references) == 3:
                break
        if references:
            result[field] = references

    # Itemized values are linked only when their description and individual
    # value are present in the same source passage. A matching amount elsewhere
    # in the document is not enough to establish a line-item reference.
    line_items = quotation.get("line_items")
    if isinstance(line_items, list):
        for line_index, line_item in enumerate(line_items):
            if not isinstance(line_item, dict):
                continue
            description = line_item.get("description")
            normalized_description = _normalized_provenance_text(description) if isinstance(description, str) else ""
            if len(normalized_description) < 3:
                continue
            item_fields = ("description", "quantity", "unit", "unit_price", "total_price")
            for field in item_fields:
                value = line_item.get(field)
                if value is None:
                    continue
                key = f"line_items[{line_index}].{field}"
                references: List[Dict[str, str]] = []
                for item in evidence:
                    if not isinstance(item, dict):
                        continue
                    source = str(item.get("source") or "").strip()
                    if not source or (source_document and source != source_document):
                        continue
                    excerpt = item.get("text")
                    if not isinstance(excerpt, str) or not excerpt.strip():
                        continue
                    normalized_excerpt = _normalized_provenance_text(excerpt)
                    if normalized_description not in normalized_excerpt:
                        continue

                    if field == "description":
                        supported = True
                    elif field in {"quantity", "unit_price", "total_price"}:
                        supported = _source_supports_line_item_number(field, value, excerpt)
                    else:
                        normalized_value = _normalized_provenance_text(value) if isinstance(value, str) else ""
                        supported = len(normalized_value) >= 2 and normalized_value in normalized_excerpt
                    if not supported:
                        continue
                    references.append({
                        "source": source,
                        "location": str(item.get("location") or "unknown"),
                        "excerpt": excerpt[:600],
                    })
                    if len(references) == 3:
                        break
                if references:
                    result[key] = references
    return result


def _processing_event(trace, stage, status, message, metrics=None, callback=None):
    """Create a privacy-safe processing event and notify an optional observer."""
    safe_metrics = {}
    for key, value in (metrics or {}).items():
        if (
            isinstance(key, str)
            and key
            and len(key) <= 48
            and key.replace("_", "").isalnum()
            and isinstance(value, (bool, int, float))
        ):
            safe_metrics[key] = value

    event = {
        "sequence": len(trace) + 1,
        "stage": stage,
        "status": status,
        "message": message,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "metrics": safe_metrics,
    }
    trace.append(event)
    if callback:
        try:
            callback(event)
        except Exception:
            # Observability must never break procurement analysis.
            logger.debug("processing_stage_observer_failed", exc_info=True)
    return event


@dataclass
class AgentState:
    documents: List[str] = field(default_factory=list)
    quotations: List[Dict[str, Any]] = field(default_factory=list)
    validation: List[Dict[str, Any]] = field(default_factory=list)
    scores: List[Dict[str, Any]] = field(default_factory=list)
    analysis: Dict[str, Any] = field(default_factory=dict)
    recommendations: Dict[str, Any] = field(default_factory=dict)
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    risks: List[Dict[str, Any]] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)


class QuotationIntelligenceAgent:
    def __init__(
        self,
        provider: Optional[str] = None,
        gateway_token: str = "",
    ):
        self.llm = LLMProvider(
            provider,
            gateway_token=gateway_token,
        )
        self.processor = DocumentProcessor()
        self.web_search = WebSearch()
        self.state = AgentState()

    def _attach_evidence(
        self,
        quotation: Dict[str, Any],
        evidence: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        supplier = (quotation.get("supplier") or "").lower()
        references = []

        for item in evidence:
            text = item.get("text", "").lower()

            if supplier and supplier in text:
                references.append({
                    "source": item["source"],
                    "location": item["location"],
                    "excerpt": item.get("text", "")[:600],
                })

        # Do not attach an arbitrary first passage when no source passage
        # identifies this supplier. An empty evidence list is safer than a
        # misleading provenance link.
        quotation["evidence"] = references[:3]
        quotation["field_evidence"] = _field_evidence_for_quotation(quotation, evidence)

        return quotation

    def extract_document(
        self,
        document_path: str,
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        data = self.processor.extract(document_path)

        # Some models occasionally return a valid but empty JSON envelope on
        # their first pass. Do not silently drop that source from a multi-file
        # comparison: run one focused recovery pass for this document.
        parsed = ExtractionResult(quotations=[])
        extraction_attempts = 0
        extraction_warning = None
        readable_text = str(data.get("text") or "").strip()

        if not readable_text:
            extraction_warning = (
                "No readable text was extracted from this file. "
                "For scanned PDFs, verify that OCR is available on the app host."
            )
        else:
            for attempt in range(2):
                extraction_attempts += 1
                system_prompt = config.QUOTATION_EXTRACTION_PROMPT
                if attempt == 1:
                    system_prompt += (
                        "\n\nRECOVERY PASS: The first pass returned no quotation records. "
                        "Re-examine the entire supplied source carefully. If it contains "
                        "a supplier quote, bid, estimate, proposal or commercial offer, "
                        "extract it now. Look for supplier identity, reference numbers, "
                        "currency, totals, line items and commercial terms even when "
                        "the document uses unusual headings. Return every distinct bid "
                        "found in this source. Do not invent missing values."
                    )

                extracted = self.llm.generate_json(
                    data["text"],
                    system=system_prompt,
                    schema=config.QUOTATION_SCHEMA,
                )
                normalized = normalize_extraction_payload(extracted)
                parsed = ExtractionResult.model_validate(normalized)
                if parsed.quotations:
                    break

            if not parsed.quotations:
                extraction_warning = (
                    "No quotation could be extracted from this file after "
                    "the initial pass and one recovery pass."
                )

        quotations = [
            self._attach_evidence(
                {
                    **quotation.model_dump(),
                    "source_document": data["source"],
                },
                data["evidence"],
            )
            for quotation in parsed.quotations
        ]

        elapsed = round(time.perf_counter() - started, 3)

        return {
            "source": data["source"],
            "quotations": quotations,
            "quotation_count": len(quotations),
            "extraction_status": "extracted" if quotations else "needs_review",
            "extraction_attempts": extraction_attempts,
            "extraction_warning": extraction_warning,
            "evidence": data["evidence"],
            "truncated": data["truncated"],
            "characters": data["characters"],
            "elapsed_seconds": elapsed,
        }

    def extract(self, document_path):
        return self.process_documents(
            [document_path],
            analyze=False,
        )

    def process_documents(
        self,
        document_paths: List[str],
        query="Analyze quotations",
        criteria=None,
        weights=None,
        preferences=None,
        do_market=None,
        analyze=True,
        stage_callback=None,
        market_query=None,
        request_id: str | None = None,
    ):
        # Treat each call as an isolated batch. This also protects callers that
        # reuse an agent instance across analyses from stale quotations.
        self.state = AgentState()
        if isinstance(document_paths, (str, bytes)) or hasattr(document_paths, "__fspath__"):
            document_paths = [document_paths]
        else:
            document_paths = list(document_paths or [])

        started = time.perf_counter()
        trace = []
        current_stage = ["processing"]

        def emit(stage, status, message, metrics=None):
            if status == "started":
                current_stage[0] = stage
            return _processing_event(
                trace,
                stage,
                status,
                message,
                metrics=metrics,
                callback=stage_callback,
            )

        try:
            result = self._process_documents(
                document_paths,
                query=query,
                criteria=criteria,
                weights=weights,
                preferences=preferences,
                do_market=do_market,
                analyze=analyze,
                stage_emitter=emit,
                market_query=market_query,
            )
            if result.get("status") == "success":
                result["processing_trace"] = trace
        except Exception:
            emit(
                current_stage[0],
                "failed",
                "This processing stage could not be completed.",
            )
            record_event(
                event_type="run.failed",
                status="failed",
                workflow="quotation_analysis",
                duration_ms=(time.perf_counter() - started) * 1000,
                request_id=request_id,
            )
            raise

        result_metrics = result.get("metrics") or {}
        completed = result.get("status") == "success"
        duration_ms = (time.perf_counter() - started) * 1000
        model_label = result.get("model") or result_metrics.get("llm_model")
        record_event(
            event_type="run.completed" if completed else "run.failed",
            status="success" if completed else "warning",
            workflow="quotation_analysis",
            duration_ms=duration_ms,
            model=model_label,
            request_id=request_id,
            metrics={
                "document_count": int(result_metrics.get("document_count") or 0),
                "quotation_count": int(result_metrics.get("quotation_count") or 0),
                "risk_count": len(result.get("risks") or []),
                "price_anomaly_count": len(result.get("price_anomalies") or []),
            },
        )

        if completed:
            try:
                evaluation_metrics = build_quote_evaluation_metrics(result)
                if evaluation_metrics:
                    record_event(
                        event_type="evaluation.completed",
                        status="success",
                        workflow="quotation_analysis",
                        duration_ms=duration_ms,
                        model=model_label,
                        model_version=model_label,
                        request_id=request_id,
                        metrics=evaluation_metrics,
                    )
            except Exception:
                # Evaluation telemetry must never interrupt procurement analysis.
                logger.debug("quote_runtime_evaluation_not_recorded", exc_info=True)

        return result

    def _process_documents(
        self,
        document_paths: List[str],
        query="Analyze quotations",
        criteria=None,
        weights=None,
        preferences=None,
        do_market=None,
        analyze=True,
        stage_emitter=None,
        market_query=None,
    ):
        if not document_paths:
            return {
                "status": "error",
                "message": "At least one document is required.",
            }

        started = time.perf_counter()
        documents = []
        all_quotations = []
        all_evidence = []

        for document_index, path in enumerate(document_paths, start=1):
            extract_started = time.perf_counter()
            if stage_emitter:
                stage_emitter(
                    "extract",
                    "started",
                    "Reading the document and extracting structured supplier information.",
                    {
                        "document_index": document_index,
                        "document_count": len(document_paths),
                    },
                )
            result = self.extract_document(path)
            documents.append(result)
            all_quotations.extend(result["quotations"])
            all_evidence.extend(result["evidence"])
            if stage_emitter:
                stage_emitter(
                    "extract",
                    "completed",
                    "Structured extraction completed for this document.",
                    {
                        "document_index": document_index,
                        "document_count": len(document_paths),
                        "quotation_count": len(result["quotations"]),
                        "evidence_item_count": len(result["evidence"]),
                        "extracted_field_count": sum(
                            len(item) for item in result["quotations"]
                        ),
                        "duration_ms": round(
                            (time.perf_counter() - extract_started) * 1000
                        ),
                    },
                )

        # Deduplicate exact supplier/cost pairs across duplicate uploads.
        seen = set()
        quotations = []

        for quotation in all_quotations:
            key = (
                str(quotation.get("supplier")).strip().lower(),
                quotation.get("total_cost"),
                str(quotation.get("currency")).upper(),
                str(quotation.get("quote_reference") or "").strip().lower(),
                str(quotation.get("source_document") or "").strip().lower(),
            )

            if key not in seen:
                seen.add(key)
                quotations.append(quotation)

        self.state.documents = [
            document["source"] for document in documents
        ]
        self.state.quotations = quotations
        self.state.evidence = all_evidence

        if stage_emitter:
            stage_emitter(
                "validation",
                "started",
                "Checking extracted records against the quotation schema.",
                {"quotation_count": len(quotations)},
            )
        self.state.validation = validate_quotations(quotations)
        if stage_emitter:
            stage_emitter(
                "validation",
                "completed",
                "Schema validation and completeness checks completed.",
                {
                    "quotation_count": len(quotations),
                    "missing_field_count": sum(
                        len(item.get("missing_fields") or [])
                        for item in self.state.validation
                    ),
                },
            )

        if stage_emitter:
            stage_emitter(
                "scoring",
                "started",
                "Calculating deterministic weighted supplier scores.",
                {"supplier_count": len(quotations)},
            )
        self.state.scores = score_quotations(quotations, weights)
        if stage_emitter:
            stage_emitter(
                "scoring",
                "completed",
                "Deterministic scoring completed using the configured business rules.",
                {
                    "supplier_count": len(quotations),
                    "scored_supplier_count": sum(
                        item.get("score") is not None for item in self.state.scores
                    ),
                },
            )

        if stage_emitter:
            stage_emitter(
                "risk_assessment",
                "started",
                "Checking missing commercial terms and eligible price anomalies.",
                {"supplier_count": len(quotations)},
            )
        self.state.risks = detect_risks(
            quotations,
            self.state.scores,
        )
        anomalies = detect_price_anomalies(quotations)
        if stage_emitter:
            stage_emitter(
                "risk_assessment",
                "completed",
                "Commercial risk and price-anomaly checks completed.",
                {
                    "risk_finding_count": sum(
                        len(item.get("items") or [])
                        for item in self.state.risks
                    ),
                    "price_anomaly_count": len(anomalies),
                },
            )

        result = {
            "status": "success",
            "documents": documents,
            "extraction_issues": [
                {
                    "source": document.get("source"),
                    "status": document.get("extraction_status") or "needs_review",
                    "message": document.get("extraction_warning"),
                }
                for document in documents
                if not document.get("quotations")
            ],
            "quotations": quotations,
            "validation": self.state.validation,
            "scores": self.state.scores,
            "comparison_matrix": build_comparison_matrix(
                quotations,
                self.state.scores,
            ),
            "risks": self.state.risks,
            "price_anomalies": anomalies,
            "weights": normalize_weights(weights),
            "evidence": all_evidence,
            "provider": self.llm.provider,
            "model": self.llm.model,
            "metrics": {
                "document_count": len(documents),
                "quotation_count": len(quotations),
                "extraction_recovery_count": sum(
                    max(0, int(document.get("extraction_attempts") or 0) - 1)
                    for document in documents
                ),
                "documents_needing_review": sum(
                    not bool(document.get("quotations"))
                    for document in documents
                ),
                "pipeline_seconds": round(
                    time.perf_counter() - started,
                    3,
                ),
                "llm_provider": self.llm.provider,
                "llm_model": self.llm.model,
            },
        }

        lowered = query.lower()

        market_keyword_requested = any(
            keyword in lowered
            for keyword in ["market", "benchmark", "industry"]
        )
        if do_market is True or (do_market is None and market_keyword_requested):
            if stage_emitter:
                stage_emitter(
                    "market_research",
                    "started",
                    "Checking optional external market context. Source quotations remain the basis for supplier comparison.",
                )
            result["market"] = self.market_insights(scope=market_query)
            if stage_emitter:
                insight_data = result["market"].get("insights") or {}
                stage_emitter(
                    "market_research",
                    "completed",
                    "External context lookup completed; inspect source links and do not treat web snippets as verified supplier prices.",
                    {
                        "result_count": len(insight_data.get("results") or [])
                        if isinstance(insight_data, dict) else 0,
                        "available": isinstance(insight_data, dict)
                        and insight_data.get("status") == "success",
                    },
                )

        if analyze and (
            any(
                keyword in lowered
                for keyword in [
                    "recommend",
                    "best",
                    "choose",
                    "compare",
                    "analy",
                ]
            )
            or not any(
                keyword in lowered
                for keyword in ["validate", "extract"]
            )
        ):
            if stage_emitter:
                stage_emitter(
                    "analysis",
                    "started",
                    "Reviewing quotations, deterministic scores and flagged risks.",
                )
            result["analysis"] = self.analyze(criteria)
            if stage_emitter:
                stage_emitter(
                    "analysis",
                    "completed",
                    "Qualitative comparison completed.",
                )
            if stage_emitter:
                stage_emitter(
                    "recommendation",
                    "started",
                    "Preparing an evidence-informed recommendation for human review.",
                )
            result["recommendation"] = self.recommend(preferences)
            if stage_emitter:
                stage_emitter(
                    "recommendation",
                    "completed",
                    "Recommendation and alternatives are ready for review.",
                )

        if any(
            keyword in lowered
            for keyword in ["validate", "complete", "missing"]
        ):
            result["validation"] = {
                "status": "success",
                "validation": self.state.validation,
            }

        if stage_emitter:
            stage_emitter(
                "complete",
                "completed",
                "Quotation analysis completed. Review the evidence before making a decision.",
                {
                    "document_count": len(documents),
                    "quotation_count": len(quotations),
                    "scored_supplier_count": len(self.state.scores),
                    "risk_finding_count": sum(
                        len(item.get("items") or [])
                        for item in self.state.risks
                    ),
                    "price_anomaly_count": len(anomalies),
                },
            )

        return result

    def analyze(self, criteria=None):
        if not self.state.quotations:
            return {
                "status": "error",
                "message": "No quotations available.",
            }

        prompt = (
            config.COMPARISON_PROMPT
            + "\nCriteria: "
            + json.dumps(criteria or list(config.DEFAULT_WEIGHTS))
        )

        context = {
            "quotations": self.state.quotations,
            "scores": self.state.scores,
            "risks": self.state.risks,
        }

        result = self.llm.generate_json(
            json.dumps(context, indent=2),
            system=prompt,
            schema=config.ANALYSIS_SCHEMA,
        )

        result = AnalysisResult.model_validate(
            normalize_analysis_payload(result)
        ).model_dump()

        self.state.analysis = result

        return {
            "status": "success",
            "analysis": result,
            "scores": self.state.scores,
            "risks": self.state.risks,
        }

    def recommend(self, preferences=None):
        if not self.state.quotations:
            return {
                "status": "error",
                "message": "No quotations available.",
            }

        context = {
            "quotations": self.state.quotations,
            "scores": self.state.scores,
            "risks": self.state.risks,
            "preferences": preferences or {},
        }

        result = self.llm.generate_json(
            json.dumps(context, indent=2),
            system=config.RECOMMENDATION_PROMPT,
            schema=config.RECOMMENDATION_SCHEMA,
        )

        result = RecommendationResult.model_validate(
            normalize_recommendation_payload(result)
        ).model_dump()

        self.state.recommendations = result

        return {
            "status": "success",
            "recommendations": result,
            "scores": self.state.scores,
            "risks": self.state.risks,
        }

    def market_insights(self, location=None, scope=None):
        """Fetch optional external context without making it a dependency."""
        query = f"procurement pricing benchmark {scope or ''} {location or ''}".strip()
        try:
            insights = self.web_search.search(query)
        except Exception:
            logger.warning("market_context_lookup_failed", exc_info=True)
            insights = {
                "status": "unavailable",
                "message": "External market context could not be retrieved. The quotation comparison is still complete.",
                "results": [],
            }
        return {
            "status": "success",
            "query": query,
            "insights": insights,
        }

    def process(
        self,
        document_path,
        query="Analyze quotations",
        criteria=None,
        preferences=None,
    ):
        return self.process_documents(
            [document_path],
            query,
            criteria,
            preferences=preferences,
        )

    def reset(self):
        self.state = AgentState()