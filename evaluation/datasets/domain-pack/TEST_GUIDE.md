# SmartDocs test pack: Northbeam Logistics (fictional)

Eight documents, two per knowledge domain, written so that some answers need two, three or all four domains. Every expected answer below is stated in the documents; the bracketed codes say which document.

## 1. Upload the documents

Upload each file from `corpus/` on the Documents page and choose its domain in the upload dialog:

| File | Primary domain | Subdomain |
|---|---|---|
| `ARCH-01_Platform_Architecture.md` | Architectural | System architecture |
| `ARCH-02_Integration_Catalog.csv` | Architectural | APIs and integrations |
| `OPS-01_Incident_Response_Runbook.md` | Operational | Incident management |
| `OPS-02_Change_and_Release_Procedure.txt` | Operational | Deployments and maintenance |
| `SEC-01_Access_Control_Policy.pdf` | Security & Compliance | Identity and access management |
| `SEC-02_Data_Retention_and_Privacy_Standard.md` | Security & Compliance | Regulatory requirements |
| `BUS-01_Service_Level_Agreements.md` | Business | Business objectives and policies |
| `BUS-02_Business_Ownership_and_Objectives.md` | Business | Stakeholders and ownership |

Wait until all eight show **Indexed**. Existing documents are not affected; delete the eight files afterwards to remove the pack (or upload them as *Temporary* to have them removed when you sign out).

## 2. Ask these questions

On the Ask page. For questions spanning several domains, a higher *k* (8) helps the retriever bring back passages from every document. Check the answer, the cited sources (and PDF page / CSV row), and for GraphRAG questions the **Connected through the documents** panel.


### Architectural

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| arch-01 | Which database does the Order Service use, and what is its recovery point objective? | The Orders Database, a PostgreSQL 16 cluster (one primary, two synchronous replicas); RPO 5 minutes. | ARCH-01 | Factual lookup within one document |
| arch-02 | What did ADR-014 decide, and why? | An event-driven design: services exchange order events through the Event Broker instead of synchronous calls, because synchronous calls between the Order Service and the Route Optimization Engine caused cascading timeouts in the 2024 peak season. | ARCH-01 | Identifier routing (BM25) for a decision-record ID |
| arch-03 | What is interface INT-004, who owns it and which vendor provides it? | Card payments from the Billing Service to the Payment Gateway over HTTPS REST with mutual TLS; owned by the Revenue Systems Team; vendor PayStream. | ARCH-02 | Identifier lookup in a CSV row (row citation) |
| arch-04 | Does the Shipment Tracking API depend on the Billing Service? | No. The architecture states explicitly that the Shipment Tracking API does not depend on the Billing Service. | ARCH-01 | Negated statement: must answer 'no', and GraphRAG must not invent a relation |
| arch-05 | How often does the Route Optimization Engine recalculate routes? | Every 15 minutes, using live traffic data from the MapGrid Routing API. | ARCH-01 | Factual lookup |

### Operational

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| ops-01 | How quickly must a SEV1 incident be acknowledged? | Within 10 minutes by the on-call engineer (SEV2: 30 minutes; SEV3: next business day). | OPS-01 | Factual lookup |
| ops-02 | What happens to new orders if the Event Broker is unavailable? | The Order Service buffers new orders in its outbox table for up to 30 minutes; after that the Incident Commander switches the Customer Portal to read-only mode. | OPS-01 | Factual lookup across two adjacent paragraphs |
| ops-03 | When does the Change Advisory Board meet, and how far ahead must a normal change be submitted? | Every Tuesday at 14:00 UTC; normal changes at least 3 business days before the release window. | OPS-02 | Factual lookup in a TXT document |
| ops-04 | Summarize the Incident Response Runbook. | Severity levels SEV1-3, acknowledgement targets (10/30 min), roles (on-call engineer, Incident Commander), service procedures (Event Broker outage, payment failures), recovery targets (RTO 4 h, RPO 5 min), break-glass access, postmortems within 5 business days. | OPS-01 | Summary intent: whole-document overview instead of top-k passages |
| ops-05 | What is the format of a change record identifier? | CHG-YYYY-NNNN, for example CHG-2026-0412. | OPS-02 | Identifier-style question |

### Security & Compliance

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| sec-01 | Under POL-SEC-07, how long does break-glass access last and who reviews it? | 4 hours; it is reviewed by the Security Office on the next business day (PDF page 2). | SEC-01 | Identifier + PDF page citation |
| sec-02 | How often must payment credentials be rotated? | Every 30 days (other secrets in the Secrets Vault every 90 days) - PDF page 3. | SEC-01 | Fact on the last PDF page |
| sec-03 | How long do we keep vehicle and driver location data? | 90 days; location data in the Tracking Datastore is anonymised after 90 days. | SEC-02 | Factual lookup |
| sec-04 | Who must be told about a personal data breach, and how fast? | The Data Protection Officer within 24 hours of discovery; the supervisory authority within 72 hours where the law requires it. | SEC-02 | Factual lookup |
| sec-05 | How quickly is access removed when an employee leaves? | Within 24 hours. | SEC-01 | Factual lookup on PDF page 2 |

### Business

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| bus-01 | What availability is guaranteed to Gold customers? | 99.95% monthly availability of the Customer Portal and the Shipment Tracking API. | BUS-01 | Factual lookup |
| bus-02 | Compare the Gold, Silver and Bronze tiers. | Availability 99.95% / 99.9% / 99.5%; first response 1 hour 24/7 with a named CSM / 4 business hours / next business day. | BUS-01 | Comparison intent across sections of one document |
| bus-03 | How are service credits calculated? | 10% of the month's fee for each 0.1 percentage point below the committed availability, capped at 50%. | BUS-01 | Factual lookup |
| bus-04 | What is the annual cloud budget and who approves it? | 1.8 million EUR, approved by the Finance Department. | BUS-02 | Factual lookup |
| bus-05 | When is peak shipping season and how much volume does it carry? | 20 November to 5 January; about 40% of the annual order volume. | BUS-02 | Factual lookup |

### Two domains (Operational + Business)

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x2-01 | Can we release a normal change on 10 December? Why or why not? | No. A change freeze runs from 20 November to 5 January (only emergency changes, OPS-02) because that is peak shipping season, carrying about 40% of annual volume (BUS-02). | BUS-02, OPS-02 | Rule in one domain, reason in another |
| x2-02 | If the Customer Portal is down for all Gold customers, how fast must the incident be acknowledged, and how quickly must those customers be told? | It is a SEV1: acknowledged within 10 minutes; the Customer Success Team informs every Gold customer within 30 minutes (OPS-01). Gold customers are promised 99.95% availability with service credits if missed (BUS-01). | BUS-01, OPS-01 | Incident process + customer commitments |

### Two domains (Architectural + Security & Compliance)

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x2-03 | Which integrations send personal data to an external vendor, and what is required before onboarding such a vendor? | INT-005 (Notification Service to SendWave, contact details). INT-003 carries personal data but has no external vendor. Before onboarding: a DPIA approved by the Data Protection Officer and a signed data processing agreement (SEC-02). | ARCH-02, SEC-02 | CSV catalog joined with a privacy rule |

### Two domains (Operational + Security & Compliance)

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x2-04 | During a SEV1, who can get emergency production access, and how long does it last? | The Incident Commander may request break-glass access under POL-SEC-07 (OPS-01); it expires after 4 hours and is reviewed by the Security Office the next business day (SEC-01, page 2). | OPS-01, SEC-01 | Runbook refers to a policy in another domain |

### Two domains (Architectural + Business) - GraphRAG

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x2-05 | How is the Billing Service connected to the Finance Department? | Billing Service -> managed by the Revenue Systems Team (ARCH-01) -> which belongs to the Finance Department (BUS-02). | ARCH-01, BUS-02 | GraphRAG 2-hop path across two documents |

### Two domains (Operational + Security & Compliance) - GraphRAG

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x2-06 | How is the Deployment Pipeline related to the Billing Service? | Both use the Secrets Vault: the Deployment Pipeline injects credentials from it (OPS-02) and the Billing Service stores card tokens in it (SEC-01, page 3). | OPS-02, SEC-01 | GraphRAG path through a shared component |

### Three domains (Architectural + Operational + Business) - GraphRAG

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x3-01 | How is the Customer Portal connected to the Technology Division? | Customer Portal -> depends on the Order Service (ARCH-01) -> managed by the Platform Operations Team (OPS-01) -> which belongs to the Technology Division (BUS-02). | ARCH-01, BUS-02, OPS-01 | GraphRAG 3-hop path across three domains |

### Three domains (Architectural + Security & Compliance + Operational)

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x3-02 | Where does the Billing Service keep card tokens, how often are payment credentials rotated, and who is paged when card payments fail? | In the Secrets Vault; payment credentials every 30 days (SEC-01); payment failures page the Revenue Systems Team on-call engineer (OPS-01), which owns interface INT-004 (ARCH-02). | ARCH-02, OPS-01, SEC-01 | Three facts from three domains in one answer |

### Three domains (Architectural + Operational + Business)

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x3-03 | Why was the platform moved to event-driven messaging, which team runs the Event Broker, and what business period was the decision protecting? | ADR-014: synchronous calls caused cascading timeouts in the 2024 peak season (ARCH-01); the Platform Operations Team operates the Event Broker (OPS-01); peak season is 20 November - 5 January with about 40% of annual volume (BUS-02). | ARCH-01, BUS-02, OPS-01 | Design decision + operations + business context |

### Three domains (Security & Compliance + Business + Architectural) - GraphRAG

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x3-04 | How is the Identity Gateway connected to the Technology Division? | Identity Gateway -> managed by the Security Office (SEC-01) -> which belongs to the Technology Division (BUS-02). The Customer Portal uses the Identity Gateway for sign-in (SEC-01; INT-006 in ARCH-02). | BUS-02, SEC-01 | GraphRAG path from a security component to the organisation |

### All four domains

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| x4-01 | We are onboarding a new Gold customer. What availability do they get, how fast are SEV1 incidents acknowledged, how long is their shipment location data kept, and which vendor processes their card payments? | 99.95% availability (BUS-01); SEV1 acknowledged within 10 minutes (OPS-01); location data kept 90 days then anonymised (SEC-02); card payments via PayStream on INT-004 (ARCH-02). | ARCH-02, BUS-01, BUS-02, OPS-01, SEC-02 | Hard: needs passages from four documents; raise k (e.g. 8) if one is missing |

### Should be refused

| # | Question | Expected answer | Sources | Tests |
|---|---|---|---|---|
| neg-01 | What is Northbeam's share price? | No answer: the documents do not contain it (expect 'not enough evidence', no invented number). | none | Out-of-scope refusal |
| neg-02 | Which cloud provider hosts the platform and what does it cost per month? | No answer for the provider or monthly cost: only the region (EU-West) and the annual budget (1.8 million EUR) are documented. A good answer says so rather than guessing. | none | Partial evidence must not be filled in |

## 3. Behaviour checks

| Check | What to do | Expected |
|---|---|---|
| Clarification | Summarize the document | With several documents uploaded, SmartDocs asks which document you mean (clarification options) instead of guessing. |
| Domain scope | Pick the domain 'Security & Compliance' in the Ask scope selector and ask: What availability is guaranteed to Gold customers? | Nothing relevant in that domain: the answer is refused or says the evidence is insufficient; without the scope it answers 99.95%. |
| Document scope | Pick only OPS-02 in the document selector and ask: How long does break-glass access last? | Insufficient evidence (that fact is in SEC-01), proving the scope is enforced. |
| Temporary upload | Upload one extra file with 'Temporary: delete when I sign out', ask about it, sign out and back in. | The file is gone from Documents and from answers; the 8 pack documents are untouched. |
| Access control | Sign in as a member who was not given the pack documents and ask any question above. | No answer and no citation from documents the member cannot read. |

## Results of the verification run (28 Nov 2026, k = 8, real embedding model)

- Automatic retrieval evaluation: recall@5 0.887, recall@10 0.927, MRR 0.910 over 31 answerable questions.
- All 20 single-domain questions retrieved their source document.
- Every GraphRAG question found the expected path (x2-05, x2-06, x3-01, x3-04), and the negated statement (arch-04) produced no relation.
- Chat update (multi-part questions are searched part by part): x3-01 and x4-01 now retrieve every fact they need. Remaining weak spot: x2-01, where the *reason* (peak season, BUS-02) is not retrieved because nothing in the question points to it; x3-02 answers fully from SEC-01 and OPS-01 but does not retrieve the supporting CSV row.
- neg-01 and neg-02 are not refused by the evidence check (their words, e.g. 'price', occur in the documents), so it is up to the language model to say the information is missing. Check that it does not invent a figure.


## 4. Score retrieval automatically

Open **Evaluation**, choose the dataset **domain-pack** and run it. It indexes these eight files in a separate evaluation workspace (your documents are not touched) and reports, per question, whether the passages quoted in `dataset.json` were retrieved (hit rate, MRR, nDCG, recall). It scores retrieval only, not the wording of answers; use section 2 for answers. The labels are marked *pending* until you review them.

Rebuild after editing questions or documents: `python evaluation/datasets/domain-pack/build_pack.py`.
