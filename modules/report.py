"""Export procurement analysis and comparison reports."""
from __future__ import annotations

import io
import json
from typing import Any, Mapping

import pandas as pd


def _joined(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return "; ".join(str(item) for item in value if item is not None)
    return str(value)


def quotations_csv(result: Mapping[str, Any]) -> str:
    """Export one row per quotation, preserving quote and supplier identity."""
    rows = []
    for quote in result.get("quotations", []) or []:
        rows.append({
            "supplier": quote.get("supplier"),
            "quote_reference": quote.get("quote_reference"),
            "source_document": quote.get("source_document"),
            "total_cost": quote.get("total_cost"),
            "currency": quote.get("currency"),
            "subtotal": quote.get("subtotal"),
            "tax_amount": quote.get("tax_amount"),
            "tax_included": quote.get("tax_included"),
            "shipping_cost": quote.get("shipping_cost"),
            "discount_amount": quote.get("discount_amount"),
            "additional_charges": quote.get("additional_charges"),
            "delivery_timeline": quote.get("delivery_timeline"),
            "validity_period": quote.get("validity_period"),
            "payment_terms": quote.get("payment_terms") or quote.get("terms_conditions"),
            "warranty": quote.get("warranty"),
            "support": quote.get("support"),
            "exclusions": _joined(quote.get("exclusions")),
            "line_item_count": len(quote.get("line_items") or []),
            "field_evidence": json.dumps(
                quote.get("field_evidence") or {},
                ensure_ascii=False,
                sort_keys=True,
            ),
        })
    return pd.DataFrame(rows).to_csv(index=False)


def analysis_json(result: Mapping[str, Any]) -> str:
    return json.dumps(result, indent=2, default=str)


def _line_item_rows(matrix: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in matrix.get("line_items", []) or []:
        offers = item.get("offers", []) or []
        if not offers:
            rows.append({
                "item": item.get("description"),
                "quote_label": "",
                "supplier": "",
                "quantity": None,
                "unit": "",
                "unit_price": None,
                "total_price": None,
                "currency": "",
                "notes": "",
                "unit_price_comparable": item.get("unit_price_comparable"),
                "lowest_unit_price": item.get("lowest_unit_price"),
                "highest_unit_price": item.get("highest_unit_price"),
                "not_listed_by": _joined(item.get("not_listed_by")),
            })
            continue
        for offer in offers:
            rows.append({
                "item": item.get("description"),
                "quote_label": offer.get("quote_label"),
                "supplier": offer.get("supplier"),
                "quote_reference": offer.get("quote_reference"),
                "source_document": offer.get("source_document"),
                "quantity": offer.get("quantity"),
                "unit": offer.get("unit"),
                "unit_price": offer.get("unit_price"),
                "total_price": offer.get("total_price"),
                "currency": offer.get("currency"),
                "notes": offer.get("notes"),
                "unit_price_comparable": item.get("unit_price_comparable"),
                "lowest_unit_price": item.get("lowest_unit_price"),
                "highest_unit_price": item.get("highest_unit_price"),
                "not_listed_by": _joined(item.get("not_listed_by")),
            })
    return rows


def _field_evidence_rows(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten quote and line-item provenance into a reviewable export sheet."""
    rows: list[dict[str, Any]] = []
    for quote in result.get("quotations", []) or []:
        mapping = quote.get("field_evidence") or {}
        if not isinstance(mapping, Mapping):
            continue
        for field, references in mapping.items():
            if not isinstance(references, list):
                continue
            for reference in references:
                if not isinstance(reference, Mapping):
                    continue
                rows.append({
                    "Supplier": quote.get("supplier"),
                    "Quote reference": quote.get("quote_reference"),
                    "Quotation source": quote.get("source_document"),
                    "Field": str(field),
                    "Evidence source": reference.get("source"),
                    "Location": reference.get("location"),
                    "Excerpt": reference.get("excerpt"),
                })
    return rows


def analysis_xlsx(result: Mapping[str, Any]) -> bytes:
    """Build a workbook with dedicated supplier, scope and price-check sheets."""
    out = io.BytesIO()
    matrix = result.get("comparison_matrix") or {}
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        pd.DataFrame(result.get("scores", [])).to_excel(
            writer, index=False, sheet_name="Scores"
        )
        pd.DataFrame(result.get("validation", [])).to_excel(
            writer, index=False, sheet_name="Validation"
        )
        pd.DataFrame(result.get("risks", [])).to_excel(
            writer, index=False, sheet_name="Risks"
        )
        pd.DataFrame(result.get("quotations", [])).drop(
            columns=["evidence", "field_evidence"], errors="ignore"
        ).to_excel(writer, index=False, sheet_name="Quotations")
        pd.DataFrame(
            _field_evidence_rows(result),
            columns=[
                "Supplier",
                "Quote reference",
                "Quotation source",
                "Field",
                "Evidence source",
                "Location",
                "Excerpt",
            ],
        ).to_excel(writer, index=False, sheet_name="Field Evidence")
        pd.DataFrame(matrix.get("suppliers", [])).to_excel(
            writer, index=False, sheet_name="Supplier Comparison"
        )
        pd.DataFrame(_line_item_rows(matrix)).to_excel(
            writer, index=False, sheet_name="Line Items"
        )
        pd.DataFrame(matrix.get("pricing_reconciliation", [])).to_excel(
            writer, index=False, sheet_name="Price Reconciliation"
        )
        pd.DataFrame(
            [
                {"criterion": key, "normalized_weight": value}
                for key, value in (result.get("weights") or {}).items()
            ]
        ).to_excel(writer, index=False, sheet_name="Scoring Weights")

        market = result.get("market") or {}
        insights = market.get("insights") or {}
        market_rows = [
            {
                "query": market.get("query"),
                "status": insights.get("status"),
                "title": item.get("title"),
                "content": item.get("content"),
                "url": item.get("url"),
            }
            for item in (insights.get("results") or [])
            if isinstance(item, dict)
        ]
        if market_rows:
            pd.DataFrame(market_rows).to_excel(
                writer, index=False, sheet_name="Market Context"
            )
    return out.getvalue()
