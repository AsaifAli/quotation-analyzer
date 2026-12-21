from modules.models import normalize_extraction_payload
from modules.scoring import build_comparison_matrix, score_quotations


def test_normalize_extraction_preserves_itemized_prices_and_commercial_terms():
    result = normalize_extraction_payload({
        "quotations": [{
            "supplier": "Northwind",
            "grand_total": "₹1,18,000",
            "subtotal": "100000",
            "tax": "18000",
            "tax_included": "No",
            "shipping": "2500",
            "payment_schedule": "30% advance, 70% on acceptance",
            "warranty_period": "24 months",
            "not_included": ["Civil works"],
            "line_items": [{
                "item": "Industrial printer",
                "qty": "2",
                "unit": "units",
                "rate": "₹40,000",
                "line_total": "₹80,000",
            }],
        }]
    })
    quotation = result["quotations"][0]
    assert quotation["total_cost"] == 118000
    assert quotation["currency"] == "INR"
    assert quotation["subtotal"] == 100000
    assert quotation["tax_amount"] == 18000
    assert quotation["tax_included"] is False
    assert quotation["shipping_cost"] == 2500
    assert quotation["payment_terms"] == "30% advance, 70% on acceptance"
    assert quotation["warranty"] == "24 months"
    assert quotation["exclusions"] == ["Civil works"]
    assert quotation["line_items"][0] == {
        "description": "Industrial printer",
        "quantity": 2.0,
        "unit": "units",
        "unit_price": 40000.0,
        "total_price": 80000.0,
        "notes": None,
    }


def test_comparison_matrix_aligns_identical_items_and_labels_unlisted_scope():
    quotations = [
        {
            "supplier": "Northwind",
            "currency": "INR",
            "total_cost": 118000,
            "subtotal": 100000,
            "tax_amount": 18000,
            "shipping_cost": 0,
            "discount_amount": 0,
            "additional_charges": 0,
            "line_items": [
                {"description": "Industrial printer", "quantity": 2, "unit": "units", "unit_price": 40000, "total_price": 80000}
            ],
        },
        {
            "supplier": "Contoso",
            "currency": "INR",
            "total_cost": 125000,
            "line_items": [
                {"description": "Industrial printer", "quantity": 2, "unit": "units", "unit_price": 42000, "total_price": 84000},
                {"description": "Installation", "quantity": 1, "unit": "service", "unit_price": 5000, "total_price": 5000},
            ],
        },
    ]
    matrix = build_comparison_matrix(quotations, score_quotations(quotations))
    assert matrix["cost_comparable"] is True
    printer = next(item for item in matrix["line_items"] if item["description"] == "Industrial printer")
    assert printer["unit_price_comparable"] is True
    assert printer["lowest_unit_price"] == 40000
    assert printer["not_listed_by"] == []
    installation = next(item for item in matrix["line_items"] if item["description"] == "Installation")
    assert installation["not_listed_by"] == ["Northwind"]
    assert matrix["pricing_reconciliation"][0]["status"] == "matched"


def test_comparison_matrix_never_converts_or_compares_different_currencies():
    quotations = [
        {"supplier": "Northwind", "currency": "INR", "total_cost": 100000},
        {"supplier": "Contoso", "currency": "USD", "total_cost": 1200},
    ]
    matrix = build_comparison_matrix(quotations)
    assert matrix["cost_comparable"] is False
    assert matrix["lowest_price_supplier"] is None
    assert all(item["price_difference_from_lowest"] is None for item in matrix["suppliers"])



def test_comparison_matrix_keeps_distinct_same_supplier_quotes_paired_with_their_scores():
    quotations = [
        {
            "supplier": "Contoso",
            "source_document": "contoso-revision-a.pdf",
            "quote_reference": "A-100",
            "currency": "INR",
            "total_cost": 100000,
        },
        {
            "supplier": "Contoso",
            "source_document": "contoso-revision-b.pdf",
            "quote_reference": "B-200",
            "currency": "INR",
            "total_cost": 150000,
        },
    ]
    scores = score_quotations(quotations)
    matrix = build_comparison_matrix(quotations, scores)
    by_source = {item["source_document"]: item for item in matrix["suppliers"]}
    assert by_source["contoso-revision-a.pdf"]["score"] == next(
        item["score"] for item in scores if item["source_document"] == "contoso-revision-a.pdf"
    )
    assert by_source["contoso-revision-b.pdf"]["score"] == next(
        item["score"] for item in scores if item["source_document"] == "contoso-revision-b.pdf"
    )

def test_comparison_matrix_distinguishes_multiple_bids_from_the_same_supplier():
    quotations = [
        {
            "supplier": "Contoso",
            "source_document": "contoso-revision-a.pdf",
            "quote_reference": "A-100",
            "currency": "INR",
            "total_cost": 100000,
            "line_items": [
                {"description": "Industrial router", "quantity": 1, "unit": "unit", "unit_price": 1000, "total_price": 1000}
            ],
        },
        {
            "supplier": "Contoso",
            "source_document": "contoso-revision-b.pdf",
            "quote_reference": "B-200",
            "currency": "INR",
            "total_cost": 110000,
            "line_items": [],
        },
        {
            "supplier": "Northwind",
            "source_document": "northwind.pdf",
            "quote_reference": "N-300",
            "currency": "INR",
            "total_cost": 105000,
            "line_items": [
                {"description": "Industrial router", "quantity": 1, "unit": "unit", "unit_price": 1050, "total_price": 1050}
            ],
        },
    ]

    matrix = build_comparison_matrix(quotations, score_quotations(quotations))

    assert [item["quote_label"] for item in matrix["suppliers"]] == [
        "Contoso — A-100",
        "Contoso — B-200",
        "Northwind",
    ]
    router = next(item for item in matrix["line_items"] if item["description"] == "Industrial router")
    assert [offer["quote_label"] for offer in router["offers"]] == [
        "Contoso — A-100",
        "Northwind",
    ]
    assert router["not_listed_by"] == ["Contoso — B-200"]

    revisions = [
        item for item in matrix["pricing_reconciliation"]
        if item.get("supplier") == "Contoso"
    ]
    assert [item["quote_reference"] for item in revisions] == ["A-100", "B-200"]



def test_normalize_extraction_preserves_explicit_zero_amounts():
    result = normalize_extraction_payload({
        "quotations": [{
            "supplier": "Zero Rate Supplier",
            "total_cost": {"amount": 0, "currency": "INR"},
            "currency": "INR",
            "subtotal": {"amount": 0},
        }]
    })
    quotation = result["quotations"][0]
    assert quotation["total_cost"] == 0.0
    assert quotation["subtotal"] == 0.0


def test_unmatched_supplier_does_not_receive_unrelated_evidence():
    from modules.ai_agent import QuotationIntelligenceAgent

    agent = QuotationIntelligenceAgent.__new__(QuotationIntelligenceAgent)
    quotation = {"supplier": "Contoso"}
    evidence = [{
        "source": "northwind.pdf",
        "location": "page 2",
        "text": "Northwind Services quotation total INR 100,000",
    }]

    result = agent._attach_evidence(quotation, evidence)
    assert result["evidence"] == []


def test_supplier_evidence_is_attached_only_when_supplier_name_matches():
    from modules.ai_agent import QuotationIntelligenceAgent

    agent = QuotationIntelligenceAgent.__new__(QuotationIntelligenceAgent)
    quotation = {"supplier": "Contoso"}
    evidence = [
        {"source": "northwind.pdf", "location": "page 2", "text": "Northwind Services"},
        {"source": "contoso.pdf", "location": "page 3", "text": "Contoso Ltd total INR 80,000"},
    ]

    result = agent._attach_evidence(quotation, evidence)
    assert result["evidence"] == [{
        "source": "contoso.pdf",
        "location": "page 3",
        "excerpt": "Contoso Ltd total INR 80,000",
    }]


def test_pricing_reconciliation_flags_a_material_total_difference_for_review():
    quotation = {
        "supplier": "Contoso",
        "currency": "INR",
        "subtotal": 100000,
        "tax_amount": 18000,
        "tax_included": False,
        "shipping_cost": 2500,
        "discount_amount": 0,
        "additional_charges": 0,
        "total_cost": 123000,
    }
    result = build_comparison_matrix([quotation])["pricing_reconciliation"][0]
    assert result["calculated_total_from_reported_components"] == 120500
    assert result["difference"] == 2500
    assert result["status"] == "review"


def test_pricing_reconciliation_marks_missing_components_as_partial_not_matched():
    quotation = {
        "supplier": "Northwind",
        "currency": "INR",
        "subtotal": 100000,
        "tax_amount": 18000,
        "total_cost": 118000,
    }
    result = build_comparison_matrix([quotation])["pricing_reconciliation"][0]
    assert result["status"] == "partial_check"
    assert result["calculated_total_from_reported_components"] == 118000


def test_pricing_reconciliation_treats_explicit_zero_components_as_reported_values():
    quotation = {
        "supplier": "Zero Components Ltd",
        "currency": "INR",
        "subtotal": 0,
        "tax_amount": 0,
        "shipping_cost": 0,
        "discount_amount": 0,
        "additional_charges": 0,
        "total_cost": 0,
    }
    result = build_comparison_matrix([quotation])["pricing_reconciliation"][0]
    assert result["status"] == "matched"
    assert result["difference"] == 0


def test_material_quote_fields_link_only_to_source_passages_that_contain_the_extracted_value():
    from modules.ai_agent import QuotationIntelligenceAgent

    agent = QuotationIntelligenceAgent.__new__(QuotationIntelligenceAgent)
    quotation = {
        "supplier": "Northwind",
        "source_document": "northwind.pdf",
        "quote_reference": "NW-2026-07",
        "quote_date": "2026-06-10",
        "currency": "INR",
        "subtotal": 100000.0,
        "tax_amount": 18000.0,
        "tax_included": False,
        "shipping_cost": 0.0,
        "discount_amount": None,
        "additional_charges": None,
        "total_cost": 118000.0,
        "payment_terms": "30% advance, 70% on acceptance",
    }
    evidence = [
        {
            "source": "northwind.pdf",
            "location": "page 2",
            "text": (
                "Northwind Systems. Quote Ref NW-2026-07. Date: 2026-06-10. "
                "Currency INR. Subtotal ₹1,00,000. GST extra ₹18,000. "
                "Shipping ₹0. Grand Total ₹1,18,000. "
                "Payment Terms: 30% advance, 70% on acceptance."
            ),
        },
        {
            "source": "other-supplier.pdf",
            "location": "page 1",
            "text": "Contoso quotation. Grand Total ₹1,25,000.",
        },
    ]

    result = agent._attach_evidence(quotation, evidence)

    field_evidence = result["field_evidence"]
    assert field_evidence["total_cost"][0]["source"] == "northwind.pdf"
    assert field_evidence["subtotal"][0]["location"] == "page 2"
    assert field_evidence["tax_amount"][0]["source"] == "northwind.pdf"
    assert field_evidence["tax_included"][0]["source"] == "northwind.pdf"
    assert field_evidence["quote_reference"][0]["excerpt"].find("NW-2026-07") >= 0
    assert field_evidence["payment_terms"][0]["source"] == "northwind.pdf"
    assert "additional_charges" not in field_evidence
    assert all(
        item["source"] == "northwind.pdf"
        for references in field_evidence.values()
        for item in references
    )


def test_material_quote_field_without_an_exact_source_match_has_no_provenance():
    from modules.ai_agent import QuotationIntelligenceAgent

    agent = QuotationIntelligenceAgent.__new__(QuotationIntelligenceAgent)
    quotation = {
        "supplier": "Northwind",
        "source_document": "northwind.pdf",
        "total_cost": 125000.0,
        "currency": "INR",
    }
    evidence = [{
        "source": "northwind.pdf",
        "location": "page 2",
        "text": "Northwind Systems. Subtotal ₹1,00,000. GST ₹18,000. Grand Total ₹1,18,000.",
    }]

    result = agent._attach_evidence(quotation, evidence)
    assert "total_cost" not in result["field_evidence"]


def test_line_item_values_require_description_and_value_in_the_same_source_passage():
    from modules.ai_agent import QuotationIntelligenceAgent

    agent = QuotationIntelligenceAgent.__new__(QuotationIntelligenceAgent)
    quotation = {
        "supplier": "Northwind",
        "source_document": "northwind.pdf",
        "line_items": [{
            "description": "Industrial printer",
            "quantity": 2.0,
            "unit": "units",
            "unit_price": 40000.0,
            "total_price": 80000.0,
        }],
    }
    evidence = [
        {
            "source": "northwind.pdf",
            "location": "page 3 / table 1",
            "text": "Industrial printer | Qty 2 units | Rate ₹40,000 | Line total ₹80,000",
        },
        {
            "source": "northwind.pdf",
            "location": "page 4",
            "text": "Cable | Qty 2 | Rate ₹40,000 | Line total ₹80,000",
        },
    ]

    result = agent._attach_evidence(quotation, evidence)
    field_evidence = result["field_evidence"]
    assert field_evidence["line_items[0].description"][0]["location"] == "page 3 / table 1"
    assert field_evidence["line_items[0].quantity"][0]["source"] == "northwind.pdf"
    assert field_evidence["line_items[0].unit_price"][0]["location"] == "page 3 / table 1"
    assert field_evidence["line_items[0].total_price"][0]["location"] == "page 3 / table 1"
    assert "line_items[0].unit" in field_evidence


def test_total_cost_does_not_claim_a_subtotal_number_because_a_total_label_appears_later():
    from modules.ai_agent import QuotationIntelligenceAgent

    agent = QuotationIntelligenceAgent.__new__(QuotationIntelligenceAgent)
    quotation = {
        "supplier": "Northwind",
        "source_document": "northwind.pdf",
        "subtotal": 100.0,
        "tax_amount": 10.0,
        "total_cost": 100.0,
    }
    evidence = [{
        "source": "northwind.pdf",
        "location": "page 2",
        "text": "Subtotal 100.00. GST 10.00. Grand Total 110.00.",
    }]

    result = agent._attach_evidence(quotation, evidence)
    assert "subtotal" in result["field_evidence"]
    assert "tax_amount" in result["field_evidence"]
    assert "total_cost" not in result["field_evidence"]
