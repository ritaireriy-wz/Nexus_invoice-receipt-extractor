<p align="center">
  <img src="docs/assets/banner.svg" alt="Invoice and Receipt Extractor. A paper invoice becomes a checked record, with a missing buyer PIN flagged for review." width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/status-planning-E08A00?style=flat-square" alt="Status: planning">
  <img src="https://img.shields.io/badge/Python-3.11%2B-10312B?style=flat-square&logo=python&logoColor=white" alt="Python 3.11 or later">
  <img src="https://img.shields.io/badge/FastAPI-1E8A66?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/market-Kenya-184239?style=flat-square" alt="Market: Kenya">
</p>

<p align="center">
  <b>Turn supplier invoices and receipts into records your accountant can use,<br>and find missing tax details while there is still time to fix them.</b>
</p>

<p align="center">
  <a href="#why-it-matters">Why</a> ·
  <a href="#what-it-will-do">Features</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#example-result">Example</a> ·
  <a href="#planned-stack">Stack</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

> [!NOTE]
> This project is in the planning stage. The features below describe version 1, and there is nothing to install yet.

## Why it matters

At month end, a small business may have supplier invoices in email, WhatsApp and a box of fading receipts. Someone types them into Excel, and problems surface when the tax return is due.

In Kenya those gaps can be expensive. KRA says business expense deductions [must be supported by valid electronic tax invoices](https://www.kra.go.ke/helping-tax-payers/faqs/learn-about-etims), with some exclusions. This project brings the gaps forward, so a business can call the supplier in time.

## What it will do

| | Feature | What you get |
|:-:|---|---|
| 📥 | **Capture** | Upload PDFs, scans and phone photos, one or many at a time |
| 🔎 | **Extract** | Supplier, KRA PIN, dates, VAT, totals and line items |
| 🚩 | **Flag** | Missing eTIMS details, wrong totals and likely duplicates |
| ✅ | **Approve** | The original beside the extracted fields, with a person making the decision |
| 📊 | **See** | A dashboard of spending, missing tax details and documents waiting |
| 📤 | **Export** | Excel and CSV first, then an accounting tool |
| 🕘 | **Trace** | A history of every edit, approval and export |

## How it works

Version 1 is a web app for phones and computers. It works beside a business's accounting system and does not replace it.

```mermaid
flowchart LR
    A[Upload] --> B[Read text<br/>or OCR]
    B --> C[Extract fields<br/>with AI]
    C --> D[Check totals<br/>and eTIMS details]
    D --> E{Person<br/>reviews}
    E -- Correct --> D
    E -- Approve --> F[Approved<br/>records]
    F --> G[Dashboard]
    F --> H[Excel, CSV or<br/>accounting tool]
```

**Nothing is exported until a person approves it.** Missing values stay blank and are flagged, never invented.

## Example result

This is an illustration of the planned output, using made-up data.

```json
{
  "document_type": "invoice",
  "supplier": { "name": "Sample Supplies", "kra_pin": "P000000000X" },
  "invoice_number": "INV-0042",
  "issue_date": "2026-12-12",
  "currency": "KES",
  "subtotal": 12500.00,
  "vat": 2000.00,
  "total": 14500.00,
  "buyer_pin": null,
  "evidence_status": "details_missing",
  "flags": ["buyer_pin_missing"]
}
```

## Planned stack

| Part | Choice |
|---|---|
| Web app and API | FastAPI |
| Database | PostgreSQL |
| PDF text and OCR | pypdfium2 and PaddleOCR |
| Field extraction | Claude API with a fixed Pydantic schema |
| Dashboards | Chart.js |
| Spreadsheet export | openpyxl |

## Roadmap

- [x] Draft the requirements
- [ ] **Extraction:** measure accuracy on a 100-document test set
- [ ] **Service:** uploads, background processing, storage and sign-in
- [ ] **Review, dashboard and export:** the first complete demo
- [ ] **Pilot readiness:** history, retention, security and deployment
- [ ] **Accounting connection:** one tool, chosen with pilot customers

## Privacy and limits

- Only synthetic or fully anonymised documents belong in this repository.
- The planned design sends documents to an outside AI provider, and customers will be told which one.
- The tool organises tax evidence. It does not issue eTIMS invoices, file returns or decide whether KRA will accept a claim.

---

<p align="center">
  Created by <a href="https://github.com/ritaireriy-wz">Rita Ireri</a> as a foundation for <b>Nexus</b>, business solutions for growing companies.
</p>
