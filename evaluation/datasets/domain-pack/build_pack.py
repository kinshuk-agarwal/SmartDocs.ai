"""Builds dataset.json and TEST_GUIDE.md for the domain test pack from one list of questions.

    python evaluation/datasets/domain-pack/build_pack.py

Every quote is checked against the text SmartDocs extracts from its document (the same parser the
upload pipeline uses), and the finished dataset is validated with the evaluation loader.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))

from smartdocs_ai.chunking import clean_pdf_pages  # noqa: E402
from smartdocs_ai.eval_dataset import load_dataset, normalize_text  # noqa: E402
from smartdocs_ai.rag_pipeline import parse_file  # noqa: E402

DOCS = {
    "arch-platform": ("ARCH-01_Platform_Architecture.md", "Architectural", "System architecture"),
    "arch-integrations": ("ARCH-02_Integration_Catalog.csv", "Architectural", "APIs and integrations"),
    "ops-incidents": ("OPS-01_Incident_Response_Runbook.md", "Operational", "Incident management"),
    "ops-change": ("OPS-02_Change_and_Release_Procedure.txt", "Operational", "Deployments and maintenance"),
    "sec-access": ("SEC-01_Access_Control_Policy.pdf", "Security & Compliance", "Identity and access management"),
    "sec-privacy": ("SEC-02_Data_Retention_and_Privacy_Standard.md", "Security & Compliance", "Regulatory requirements"),
    "bus-sla": ("BUS-01_Service_Level_Agreements.md", "Business", "Business objectives and policies"),
    "bus-ownership": ("BUS-02_Business_Ownership_and_Objectives.md", "Business", "Stakeholders and ownership"),
}
SHORT = {"arch": "ARCH", "ops": "OPS", "sec": "SEC", "bus": "BUS"}

# (id, section, category, question, expected answer, what it tests, [(doc key, verbatim quote, grade)])
Q = [
    # ------------------------------------------------------------------ Architectural
    ("arch-01", "Architectural", "factual", "Which database does the Order Service use, and what is its recovery point objective?",
     "The Orders Database, a PostgreSQL 16 cluster (one primary, two synchronous replicas); RPO 5 minutes.",
     "Factual lookup within one document",
     [("arch-platform", "The Order Service stores orders in the Orders Database.", 3),
      ("arch-platform", "Its recovery point objective (RPO) is 5 minutes.", 3)]),
    ("arch-02", "Architectural", "identifier", "What did ADR-014 decide, and why?",
     "An event-driven design: services exchange order events through the Event Broker instead of synchronous calls, because synchronous calls between the Order Service and the Route Optimization Engine caused cascading timeouts in the 2024 peak season.",
     "Identifier routing (BM25) for a decision-record ID",
     [("arch-platform", "adopted an event-driven design: services exchange order events through the Event Broker", 3),
      ("arch-platform", "caused cascading timeouts during the 2024 peak season", 3)]),
    ("arch-03", "Architectural", "identifier", "What is interface INT-004, who owns it and which vendor provides it?",
     "Card payments from the Billing Service to the Payment Gateway over HTTPS REST with mutual TLS; owned by the Revenue Systems Team; vendor PayStream.",
     "Identifier lookup in a CSV row (row citation)",
     [("arch-integrations", "Interface ID: INT-004", 3)]),
    ("arch-04", "Architectural", "factual", "Does the Shipment Tracking API depend on the Billing Service?",
     "No. The architecture states explicitly that the Shipment Tracking API does not depend on the Billing Service.",
     "Negated statement: must answer 'no', and GraphRAG must not invent a relation",
     [("arch-platform", "The Shipment Tracking API does not depend on the Billing Service.", 3)]),
    ("arch-05", "Architectural", "factual", "How often does the Route Optimization Engine recalculate routes?",
     "Every 15 minutes, using live traffic data from the MapGrid Routing API.",
     "Factual lookup",
     [("arch-platform", "It recalculates every active route every 15 minutes", 3)]),
    # ------------------------------------------------------------------ Operational
    ("ops-01", "Operational", "factual", "How quickly must a SEV1 incident be acknowledged?",
     "Within 10 minutes by the on-call engineer (SEV2: 30 minutes; SEV3: next business day).",
     "Factual lookup",
     [("ops-incidents", "A SEV1 incident must be acknowledged by the on-call engineer within 10 minutes.", 3)]),
    ("ops-02", "Operational", "factual", "What happens to new orders if the Event Broker is unavailable?",
     "The Order Service buffers new orders in its outbox table for up to 30 minutes; after that the Incident Commander switches the Customer Portal to read-only mode.",
     "Factual lookup across two adjacent paragraphs",
     [("ops-incidents", "the Order Service buffers new orders in its outbox table for up to 30 minutes", 3),
      ("ops-incidents", "switches the Customer Portal to read-only mode", 2)]),
    ("ops-03", "Operational", "factual", "When does the Change Advisory Board meet, and how far ahead must a normal change be submitted?",
     "Every Tuesday at 14:00 UTC; normal changes at least 3 business days before the release window.",
     "Factual lookup in a TXT document",
     [("ops-change", "The Change Advisory Board meets every Tuesday at 14:00 UTC.", 3),
      ("ops-change", "submitted at least 3 business days before the planned release window", 3)]),
    ("ops-04", "Operational", "multi_section", "Summarize the Incident Response Runbook.",
     "Severity levels SEV1-3, acknowledgement targets (10/30 min), roles (on-call engineer, Incident Commander), service procedures (Event Broker outage, payment failures), recovery targets (RTO 4 h, RPO 5 min), break-glass access, postmortems within 5 business days.",
     "Summary intent: whole-document overview instead of top-k passages",
     [("ops-incidents", "SEV1: the Customer Portal or the Shipment Tracking API is unavailable for all customers", 2),
      ("ops-incidents", "A postmortem is required for every SEV1 and SEV2 incident within 5 business days.", 2)]),
    ("ops-05", "Operational", "identifier", "What is the format of a change record identifier?",
     "CHG-YYYY-NNNN, for example CHG-2026-0412.",
     "Identifier-style question",
     [("ops-change", "Every change record has an identifier of the form CHG-YYYY-NNNN", 3)]),
    # ------------------------------------------------------------------ Security & Compliance
    ("sec-01", "Security & Compliance", "identifier", "Under POL-SEC-07, how long does break-glass access last and who reviews it?",
     "4 hours; it is reviewed by the Security Office on the next business day (PDF page 2).",
     "Identifier + PDF page citation",
     [("sec-access", "access expires after 4 hours and is reviewed by the Security Office on the next business day", 3)]),
    ("sec-02", "Security & Compliance", "factual", "How often must payment credentials be rotated?",
     "Every 30 days (other secrets in the Secrets Vault every 90 days) - PDF page 3.",
     "Fact on the last PDF page",
     [("sec-access", "Secrets in the Secrets Vault are rotated every 90 days, and payment credentials every 30 days.", 3)]),
    ("sec-03", "Security & Compliance", "factual", "How long do we keep vehicle and driver location data?",
     "90 days; location data in the Tracking Datastore is anonymised after 90 days.",
     "Factual lookup",
     [("sec-privacy", "Vehicle and driver location data is kept for 90 days.", 3)]),
    ("sec-04", "Security & Compliance", "factual", "Who must be told about a personal data breach, and how fast?",
     "The Data Protection Officer within 24 hours of discovery; the supervisory authority within 72 hours where the law requires it.",
     "Factual lookup",
     [("sec-privacy", "Personal data breaches must be reported to the Data Protection Officer within 24 hours of discovery.", 3),
      ("sec-privacy", "the breach is reported to the supervisory authority within 72 hours of discovery", 3)]),
    ("sec-05", "Security & Compliance", "factual", "How quickly is access removed when an employee leaves?",
     "Within 24 hours.",
     "Factual lookup on PDF page 2",
     [("sec-access", "When an employee or contractor leaves, all of their access is removed within 24 hours.", 3)]),
    # ------------------------------------------------------------------ Business
    ("bus-01", "Business", "factual", "What availability is guaranteed to Gold customers?",
     "99.95% monthly availability of the Customer Portal and the Shipment Tracking API.",
     "Factual lookup",
     [("bus-sla", "Gold customers are guaranteed 99.95% monthly availability of the Customer Portal and the Shipment Tracking API.", 3)]),
    ("bus-02", "Business", "multi_section", "Compare the Gold, Silver and Bronze tiers.",
     "Availability 99.95% / 99.9% / 99.5%; first response 1 hour 24/7 with a named CSM / 4 business hours / next business day.",
     "Comparison intent across sections of one document",
     [("bus-sla", "Silver customers are guaranteed 99.9% monthly availability", 3),
      ("bus-sla", "Bronze customers are guaranteed 99.5% monthly availability.", 3),
      ("bus-sla", "Gold customers receive a first response within 1 hour", 3)]),
    ("bus-03", "Business", "factual", "How are service credits calculated?",
     "10% of the month's fee for each 0.1 percentage point below the committed availability, capped at 50%.",
     "Factual lookup",
     [("bus-sla", "the customer receives a service credit of 10% of that month's fee", 3)]),
    ("bus-04", "Business", "factual", "What is the annual cloud budget and who approves it?",
     "1.8 million EUR, approved by the Finance Department.",
     "Factual lookup",
     [("bus-ownership", "The annual cloud budget is 1.8 million EUR.", 3)]),
    ("bus-05", "Business", "factual", "When is peak shipping season and how much volume does it carry?",
     "20 November to 5 January; about 40% of the annual order volume.",
     "Factual lookup",
     [("bus-ownership", "Peak shipping season runs from 20 November to 5 January", 3)]),
    # ------------------------------------------------------------------ Two domains
    ("x2-01", "Two domains (Operational + Business)", "multi_document", "Can we release a normal change on 10 December? Why or why not?",
     "No. A change freeze runs from 20 November to 5 January (only emergency changes, OPS-02) because that is peak shipping season, carrying about 40% of annual volume (BUS-02).",
     "Rule in one domain, reason in another",
     [("ops-change", "A change freeze applies from 20 November to 5 January every year.", 3),
      ("bus-ownership", "Peak shipping season runs from 20 November to 5 January", 3)]),
    ("x2-02", "Two domains (Operational + Business)", "multi_document", "If the Customer Portal is down for all Gold customers, how fast must the incident be acknowledged, and how quickly must those customers be told?",
     "It is a SEV1: acknowledged within 10 minutes; the Customer Success Team informs every Gold customer within 30 minutes (OPS-01). Gold customers are promised 99.95% availability with service credits if missed (BUS-01).",
     "Incident process + customer commitments",
     [("ops-incidents", "A SEV1 incident must be acknowledged by the on-call engineer within 10 minutes.", 3),
      ("ops-incidents", "The Customer Success Team informs every Gold customer directly within 30 minutes", 3),
      ("bus-sla", "Gold customers are guaranteed 99.95% monthly availability", 2)]),
    ("x2-03", "Two domains (Architectural + Security & Compliance)", "multi_document", "Which integrations send personal data to an external vendor, and what is required before onboarding such a vendor?",
     "INT-005 (Notification Service to SendWave, contact details). INT-003 carries personal data but has no external vendor. Before onboarding: a DPIA approved by the Data Protection Officer and a signed data processing agreement (SEC-02).",
     "CSV catalog joined with a privacy rule",
     [("arch-integrations", "Interface ID: INT-005", 3),
      ("sec-privacy", "before onboarding a vendor that processes personal data", 3),
      ("sec-privacy", "must sign a data processing agreement (DPA) before it receives any data", 3)]),
    ("x2-04", "Two domains (Operational + Security & Compliance)", "multi_document", "During a SEV1, who can get emergency production access, and how long does it last?",
     "The Incident Commander may request break-glass access under POL-SEC-07 (OPS-01); it expires after 4 hours and is reviewed by the Security Office the next business day (SEC-01, page 2).",
     "Runbook refers to a policy in another domain",
     [("ops-incidents", "the Incident Commander may request break-glass production access", 3),
      ("sec-access", "access expires after 4 hours and is reviewed by the Security Office", 3)]),
    ("x2-05", "Two domains (Architectural + Business) - GraphRAG", "multi_document", "How is the Billing Service connected to the Finance Department?",
     "Billing Service -> managed by the Revenue Systems Team (ARCH-01) -> which belongs to the Finance Department (BUS-02).",
     "GraphRAG 2-hop path across two documents",
     [("arch-platform", "The Revenue Systems Team manages the Billing Service.", 3),
      ("bus-ownership", "The Revenue Systems Team belongs to the Finance Department.", 3)]),
    ("x2-06", "Two domains (Operational + Security & Compliance) - GraphRAG", "multi_document", "How is the Deployment Pipeline related to the Billing Service?",
     "Both use the Secrets Vault: the Deployment Pipeline injects credentials from it (OPS-02) and the Billing Service stores card tokens in it (SEC-01, page 3).",
     "GraphRAG path through a shared component",
     [("ops-change", "The Deployment Pipeline uses the Secrets Vault to inject credentials at deploy time", 3),
      ("sec-access", "The Billing Service stores card tokens in the Secrets Vault.", 3)]),
    # ------------------------------------------------------------------ Three domains
    ("x3-01", "Three domains (Architectural + Operational + Business) - GraphRAG", "multi_document", "How is the Customer Portal connected to the Technology Division?",
     "Customer Portal -> depends on the Order Service (ARCH-01) -> managed by the Platform Operations Team (OPS-01) -> which belongs to the Technology Division (BUS-02).",
     "GraphRAG 3-hop path across three domains",
     [("arch-platform", "The Customer Portal depends on the Order Service", 3),
      ("ops-incidents", "The Platform Operations Team manages the Order Service.", 3),
      ("bus-ownership", "The Platform Operations Team belongs to the Technology Division.", 3)]),
    ("x3-02", "Three domains (Architectural + Security & Compliance + Operational)", "multi_document", "Where does the Billing Service keep card tokens, how often are payment credentials rotated, and who is paged when card payments fail?",
     "In the Secrets Vault; payment credentials every 30 days (SEC-01); payment failures page the Revenue Systems Team on-call engineer (OPS-01), which owns interface INT-004 (ARCH-02).",
     "Three facts from three domains in one answer",
     [("sec-access", "The Billing Service stores card tokens in the Secrets Vault.", 3),
      ("ops-incidents", "Payment failures page the on-call engineer of the Revenue Systems Team.", 3),
      ("arch-integrations", "Interface ID: INT-004", 2)]),
    ("x3-03", "Three domains (Architectural + Operational + Business)", "multi_document", "Why was the platform moved to event-driven messaging, which team runs the Event Broker, and what business period was the decision protecting?",
     "ADR-014: synchronous calls caused cascading timeouts in the 2024 peak season (ARCH-01); the Platform Operations Team operates the Event Broker (OPS-01); peak season is 20 November - 5 January with about 40% of annual volume (BUS-02).",
     "Design decision + operations + business context",
     [("arch-platform", "caused cascading timeouts during the 2024 peak season", 3),
      ("ops-incidents", "The Platform Operations Team operates the Event Broker.", 3),
      ("bus-ownership", "Peak shipping season runs from 20 November to 5 January", 2)]),
    ("x3-04", "Three domains (Security & Compliance + Business + Architectural) - GraphRAG", "multi_document", "How is the Identity Gateway connected to the Technology Division?",
     "Identity Gateway -> managed by the Security Office (SEC-01) -> which belongs to the Technology Division (BUS-02). The Customer Portal uses the Identity Gateway for sign-in (SEC-01; INT-006 in ARCH-02).",
     "GraphRAG path from a security component to the organisation",
     [("sec-access", "The Security Office manages the Identity Gateway.", 3),
      ("bus-ownership", "The Security Office belongs to the Technology Division.", 3)]),
    # ------------------------------------------------------------------ All four domains
    ("x4-01", "All four domains", "multi_document", "We are onboarding a new Gold customer. What availability do they get, how fast are SEV1 incidents acknowledged, how long is their shipment location data kept, and which vendor processes their card payments?",
     "99.95% availability (BUS-01); SEV1 acknowledged within 10 minutes (OPS-01); location data kept 90 days then anonymised (SEC-02); card payments via PayStream on INT-004 (ARCH-02).",
     "Hard: needs passages from four documents; raise k (e.g. 8) if one is missing",
     [("bus-sla", "Gold customers are guaranteed 99.95% monthly availability", 3),
      ("ops-incidents", "A SEV1 incident must be acknowledged by the on-call engineer within 10 minutes.", 3),
      ("sec-privacy", "Vehicle and driver location data is kept for 90 days.", 3),
      ("arch-integrations", "Interface ID: INT-004", 3),
      ("bus-ownership", "PayStream, the Payment Gateway provider", 3)]),
    # ------------------------------------------------------------------ Should not be answered
    ("neg-01", "Should be refused", "unanswerable", "What is Northbeam's share price?",
     "No answer: the documents do not contain it (expect 'not enough evidence', no invented number).",
     "Out-of-scope refusal", []),
    ("neg-02", "Should be refused", "unanswerable", "Which cloud provider hosts the platform and what does it cost per month?",
     "No answer for the provider or monthly cost: only the region (EU-West) and the annual budget (1.8 million EUR) are documented. A good answer says so rather than guessing.",
     "Partial evidence must not be filled in", []),
]

EXTRA = [  # manual checks that are not retrieval-scored
    ("Clarification", "Summarize the document", "With several documents uploaded, SmartDocs asks which document you mean (clarification options) instead of guessing."),
    ("Domain scope", "Pick the domain 'Security & Compliance' in the Ask scope selector and ask: What availability is guaranteed to Gold customers?", "Nothing relevant in that domain: the answer is refused or says the evidence is insufficient; without the scope it answers 99.95%."),
    ("Document scope", "Pick only OPS-02 in the document selector and ask: How long does break-glass access last?", "Insufficient evidence (that fact is in SEC-01), proving the scope is enforced."),
    ("Temporary upload", "Upload one extra file with 'Temporary: delete when I sign out', ask about it, sign out and back in.", "The file is gone from Documents and from answers; the 8 pack documents are untouched."),
    ("Access control", "Sign in as a member who was not given the pack documents and ask any question above.", "No answer and no citation from documents the member cannot read."),
]


def main() -> None:
    corpus_dir = HERE / "corpus"
    texts = {}
    corpus = []
    for key, (name, _domain, _sub) in DOCS.items():
        path = corpus_dir / name
        pages = parse_file(path, name).pages
        if path.suffix == ".pdf":  # compare with the cleaned text that chunking stores
            pages = clean_pdf_pages(pages).pages
        texts[key] = normalize_text(" ".join(p.page_content for p in pages))
        corpus.append({"key": key, "path": f"corpus/{name}", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    missing = [(qid, k, quote) for qid, *_, rel in Q for k, quote, _ in rel if normalize_text(quote) not in texts[k]]
    if missing:
        raise SystemExit(f"quotes not found in the extracted text: {missing}")

    queries = []
    for qid, section, cat, query, answer, tests, rel in Q:
        queries.append({
            "id": qid, "category": cat, "query": query,
            "relevant": [{"document": k, "quote": quote, "grade": g} for k, quote, g in rel],
            "notes": f"{section}. Expected: {answer} Tests: {tests}.",
            "verification": {"status": "pending",
                             "method": "Written together with the corpus by Claude; quotes checked against the extracted text; awaiting human review"},
        })
    dataset = {
        "format": 1, "name": "domain-pack", "version": "1.0.0", "purpose": "smoke_test",
        "description": ("Test pack: 8 fictional Northbeam Logistics documents, two per knowledge domain (architectural, "
                        "operational, security & compliance, business), with single-domain, cross-domain (2, 3 and 4 "
                        "domains), GraphRAG multi-hop and unanswerable questions. A functional test, not a benchmark."),
        "corpus": corpus, "queries": queries,
    }
    (HERE / "dataset.json").write_text(json.dumps(dataset, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    load_dataset(HERE)  # validates schema, references and corpus hashes

    out = ["# SmartDocs test pack: Northbeam Logistics (fictional)", "",
           "Eight documents, two per knowledge domain, written so that some answers need two, three or all four "
           "domains. Every expected answer below is stated in the documents; the bracketed codes say which document.", "",
           "## 1. Upload the documents", "",
           "Upload each file from `corpus/` on the Documents page and choose its domain in the upload dialog:", "",
           "| File | Primary domain | Subdomain |", "|---|---|---|"]
    out += [f"| `{name}` | {dom} | {sub} |" for name, dom, sub in DOCS.values()]
    out += ["", "Wait until all eight show **Indexed**. Existing documents are not affected; delete the eight files "
            "afterwards to remove the pack (or upload them as *Temporary* to have them removed when you sign out).", "",
            "## 2. Ask these questions", "",
            "On the Ask page. For questions spanning several domains, a higher *k* (8) helps the retriever bring "
            "back passages from every document. Check the answer, the cited sources (and PDF page / CSV row), and for "
            "GraphRAG questions the **Connected through the documents** panel.", ""]
    section = None
    for qid, sec, _cat, query, answer, tests, rel in Q:
        if sec != section:
            section = sec
            out += ["", f"### {sec}", "", "| # | Question | Expected answer | Sources | Tests |", "|---|---|---|---|---|"]
        srcs = ", ".join(sorted({DOCS[k][0].split("_")[0] for k, _, _ in rel})) or "none"
        out.append(f"| {qid} | {query} | {answer} | {srcs} | {tests} |")
    out += ["", "## 3. Behaviour checks", "", "| Check | What to do | Expected |", "|---|---|---|"]
    out += [f"| {a} | {b} | {c} |" for a, b, c in EXTRA]
    out += ["", "## Results of the verification run (28 Nov 2026, k = 8, real embedding model)", "",
            "- Automatic retrieval evaluation: recall@5 0.887, recall@10 0.927, MRR 0.910 over 31 answerable questions.",
            "- All 20 single-domain questions retrieved their source document.",
            "- Every GraphRAG question found the expected path (x2-05, x2-06, x3-01, x3-04), and the negated "
            "statement (arch-04) produced no relation.",
            "- Chat update (multi-part questions are searched part by part): x3-01 and x4-01 now retrieve every "
            "fact they need. Remaining weak spot: x2-01, where the *reason* (peak season, BUS-02) is not retrieved "
            "because nothing in the question points to it; x3-02 answers fully from SEC-01 and OPS-01 but does not "
            "retrieve the supporting CSV row.",
            "- neg-01 and neg-02 are not refused by the evidence check (their words, e.g. 'price', occur in the "
            "documents), so it is up to the language model to say the information is missing. Check that it does "
            "not invent a figure.", ""]
    out += ["", "## 4. Score retrieval automatically", "",
            "Open **Evaluation**, choose the dataset **domain-pack** and run it. It indexes these eight files in a "
            "separate evaluation workspace (your documents are not touched) and reports, per question, whether the "
            "passages quoted in `dataset.json` were retrieved (hit rate, MRR, nDCG, recall). It scores retrieval only, "
            "not the wording of answers; use section 2 for answers. The labels are marked *pending* until you review them.", "",
            "Rebuild after editing questions or documents: `python evaluation/datasets/domain-pack/build_pack.py`.", ""]
    (HERE / "TEST_GUIDE.md").write_text("\n".join(out), encoding="utf-8")
    print(f"{len(queries)} questions, {len(corpus)} documents: dataset.json and TEST_GUIDE.md written")


if __name__ == "__main__":
    main()
