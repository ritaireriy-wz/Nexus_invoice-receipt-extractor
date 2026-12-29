<p align="center">
  <img src="docs/assets/banner.svg" alt="Nexus HK. A paper invoice becomes a checked record, with a missing buyer PIN flagged for review." width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/status-first_build-1F3AA8?style=flat-square" alt="Status: first build">
  <img src="https://img.shields.io/badge/Python-3.11%2B-1C1D22?style=flat-square&logo=python&logoColor=white" alt="Python 3.11 or later">
  <img src="https://img.shields.io/badge/FastAPI-1F3AA8?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/market-Kenya-B8231A?style=flat-square" alt="Market: Kenya">
</p>

<h1 align="center">Nexus HK</h1>

<p align="center">
  <b>Turn supplier invoices and receipts into records your accountant can use,<br>and find missing tax details while there is still time to fix them.</b>
</p>

<p align="center">
  <a href="#why-it-matters">Why</a> ·
  <a href="#try-it">Try it</a> ·
  <a href="#put-a-demo-online-with-vercel">Host it</a> ·
  <a href="#what-it-does">Features</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#example-result">Example</a> ·
  <a href="#stack">Stack</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

<p align="center">
  <img src="docs/assets/dashboard.png" alt="Dashboard with purchases, missing eTIMS details by supplier, and monthly spending. All figures are made up." width="74%">
  <img src="docs/assets/phone.png" alt="The same dashboard on a phone." width="22%">
</p>

> [!NOTE]
> This is a first build, tested only on made-up documents. Try it with samples before trusting it with real accounts.

## Try it

You need Python 3.11 or later.

```bash
git clone https://github.com/ritaireriy-wz/Nexus_invoice-receipt-extractor.git
cd Nexus_invoice-receipt-extractor
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m app.seed                 # optional: a made-up business with six months of documents
uvicorn app.main:app
```

Open http://localhost:8000. With the sample business, sign in as `owner@example.com`, `bookkeeper@example.com`, `staff@example.com` or `accountant@example.com`. The password is `sample-business`. These accounts are for your own computer only, so never run `app.seed` on a public site.

Without the sample business, choose the sign-up link to create your own. A few made-up documents to upload are in [`samples/files`](samples/files).

Settings are optional and listed in [`.env.example`](.env.example). The API is documented at http://localhost:8000/docs.

## Why it matters

At month end, a small business may have supplier invoices in email, WhatsApp and a box of fading receipts. Someone types them into Excel, and problems surface when the tax return is due.

In Kenya those gaps can be expensive. KRA says business expense deductions [must be supported by valid electronic tax invoices](https://www.kra.go.ke/helping-tax-payers/faqs/learn-about-etims), with some exclusions. This project brings the gaps forward, so a business can call the supplier in time.

## What it does

| Feature | What you get |
|---|---|
| **Capture** | Upload PDFs, scans and phone photos, one or many at a time |
| **Extract** | Supplier, KRA PIN, dates, VAT, totals and line items |
| **Flag** | Missing eTIMS details, wrong totals and likely duplicates |
| **Approve** | The original beside the extracted fields, with a person making the decision |
| **See** | A dashboard of spending, missing tax details and documents waiting |
| **Report** | Spending, missing tax details, VAT and waiting documents, as often as the owner chooses, in the app and by email |
| **Credit notes** | Linked to the original invoice, and taken off spending and VAT |
| **Permissions** | Owner, bookkeeper, staff and outside accountant see and do different things |
| **Export** | Excel and CSV |
| **Trace** | A history of every edit, approval and export |

## How it works

This is a web app for phones and computers. It works beside a business's accounting system and does not replace it.

```mermaid
flowchart LR
    A[Upload] --> B[Read text<br/>or OCR]
    B --> C[Extract<br/>fields]
    C --> D[Check totals<br/>and eTIMS details]
    D --> E{Person<br/>reviews}
    E -- Correct --> D
    E -- Approve --> F[Approved<br/>records]
    F --> G[Dashboard]
    F --> H[Excel or CSV]
```

**Nothing is exported until a person approves it.** Missing values stay blank and are flagged, never invented.

<p align="center">
  <img src="docs/assets/review.png" alt="Review screen with the original invoice beside the extracted fields and a duplicate warning. All details are made up." width="90%">
</p>

## Put a demo online with Vercel

The app is ready for [Vercel](https://vercel.com). Netlify can't host it, because Netlify's functions don't run Python.

1. [Import this repository](https://vercel.com/new) in Vercel. Before you select Deploy, add an environment variable called `DEMO_PASSWORD`, with a password of at least 10 characters that you choose.
2. Open the project's **Storage** tab, add a **Neon** Postgres database in the **Frankfurt** region, and connect it to the project. Until you do, the site shows a page called "Connect a database".
3. Open **Deployments** and redeploy the latest one. The build creates the tables and adds the sample business, which takes a few minutes the first time.

Sign in as `owner@example.com` with the password you chose. On Vercel the app changes some defaults:

- Files are kept in the database, because nothing written to disk lasts there.
- Each document is read during its upload, because there is no background worker.
- Files can be up to 4 MB. Larger photos are made smaller in the browser before they are sent.
- Strangers can't sign up. Set `ALLOW_SIGNUP=true` to change that.

The first visit after a quiet spell is slower while the app starts. Vercel's free Hobby plan is [for personal or non-commercial use only](https://vercel.com/terms), so you need a paid plan to use the app with customers.

**Keep real customer documents off the demo.** Retention settings and a security review come first.

## Landing page and demo requests

Visitors who aren't signed in see a landing page for **Nexus HK** (short for Nexus Hakiki) at the site's address. People who are signed in go straight to the dashboard. The words are in `app/web/templates/landing.html`.

**Book a demo** saves each request in the `demo_requests` table. Read them in Neon's SQL editor with `SELECT * FROM demo_requests ORDER BY created_at DESC`, or run `python -m app.demo` where the app has its database settings. Once email is set up as described below, each new request is also emailed to `SMTP_USER`, or to `DEMO_REQUESTS_TO` if you set it.

## Bringing companies on board

You run every company from one app. Each has a private workspace, and only people added to it can open it.

1. In Vercel, open **Settings**, then **Environment Variables**, and add `ADMIN_EMAIL` (your address) and `ADMIN_PASSWORD` (at least 10 characters) for **Production**. Redeploy, then sign in with them. The account is made once, so changing these later does nothing. Change the password on the admin page, then delete `ADMIN_PASSWORD` from Vercel.
2. Open `/admin` and choose **Create and invite**. A demo request can fill in the form for you.
3. The owner opens the invitation, chooses a password and adds their own staff under **Settings**.

**Pause** shuts everyone out of a workspace and stops its report emails. Nothing is deleted, and **Reopen** brings it back. The admin page shows how much each company uses the app, but not its documents.

Invitations last 7 days and password reset links last 1 hour. Each works once, and a newer link replaces an older one. They are emailed once email is set up as described below. Until then, the app shows each invitation link to the person who made it, to pass on themselves. Set up email before you take on real customers, so that only the person invited ever has their link.

## Reports

The owner opens **Reports** and chooses how often each one arrives: every day, week, two weeks or month, or never. A new report is marked on the dashboard until it has been opened. Any day, week or month can also be looked up at any time.

| Report | What it shows |
|---|---|
| Spending | What was spent, by day, supplier and category, compared with the period before |
| Missing eTIMS details | Purchases lacking a detail, and which suppliers to contact |
| VAT on purchases | VAT paid, and how much of it is on purchases missing a detail |
| Documents waiting | Uploads that nobody has approved yet |

Totals follow the dashboard: approved documents only, less credit notes, by the date on the document.

### Sending reports by email

Each report has its own switch for email. Emails go to the business's owners and need a sending account. A Gmail account is enough to start with. For customers, use an address on your own domain with a sending service.

1. In the Google account that will send them, turn on 2-Step Verification, then create an [app password](https://myaccount.google.com/apppasswords).
2. In Vercel, open **Settings**, then **Environment Variables**, and add these for **Production**: `SMTP_USER` (the Gmail address), `SMTP_PASSWORD` (the app password) and `CRON_SECRET` (a long random text of letters and numbers).
3. Redeploy. Emails then go out once a day, between 7 and 8 in the morning in Nairobi.

The sample accounts have made-up addresses, so they are skipped. To receive a report yourself, add yourself as an owner under **Settings** with your real email address.

For another provider, also set `SMTP_HOST`, `SMTP_PORT` and `MAIL_FROM`. On your own server, set the same values except `CRON_SECRET`, add `SITE_URL`, and run `python -m app.mailer` every morning.

## Choosing how documents are read

| `EXTRACTOR` | How it works | Cost | Where documents go |
|---|---|---|---|
| `local` (default) | OCR and layout rules inside the app | Free | Nowhere else |
| `claude` | Claude reads each document into the same fields | Billed by Anthropic per page | Sent to Anthropic |

The `claude` option needs an `ANTHROPIC_API_KEY`. It has been tested only against simulated replies, not yet with the real service.

## Accuracy so far

On 120 made-up documents, the `local` option read 956 of 960 key fields correctly (99.6%). The key fields are type, supplier, number, date, currency, subtotal, VAT and total. All four misses were a missing space in one supplier's name on scans.

**Real invoices will score lower.** The reading rules were written against these same sample layouts, so this shows that the app works, not how it will do on layouts it has never seen. Measure it on your own anonymised documents before relying on it.

```bash
python -m samples.generate --count 120 --out samples/generated
python -m app.evaluate samples/generated
```

## Stack

| Part | Choice |
|---|---|
| Web app and API | FastAPI, with server-rendered pages |
| Database | SQLite by default, or PostgreSQL |
| PDF text and OCR | pypdfium2 and RapidOCR, which runs PaddleOCR models |
| Field extraction | Local rules, or the Claude API with a fixed Pydantic schema |
| Dashboards | Chart.js |
| Spreadsheet export | openpyxl |

## Development

```bash
pip install -r requirements-dev.txt
pytest
ruff check .
```

| Where | What is there |
|---|---|
| `app/api/` | Every change: accounts, documents, reports and settings |
| `app/web/` | The pages, styles and scripts |
| `app/extraction/` | Reading text and fields from a file |
| `app/checks.py` | The checks shown before approval |
| `app/reports.py`, `app/scheduled.py` | Dashboard figures, exports and regular reports |
| `app/admin.py`, `app/team.py`, `app/links.py` | Companies, people and invitations |
| `samples/`, `tests/` | Made-up documents, and the tests |

VAT rates and their dates are in `app/tax_rates.json`. Check them against KRA before each filing season.

## Roadmap

Working today: reading documents, checks, review, dashboard, reports, exports, company workspaces and invitations.

1. [**Safe for a real pilot:**](https://github.com/ritaireriy-wz/Nexus_invoice-receipt-extractor/milestone/1) stronger approval rules, database updates, backups and a test on real invoices
2. [**Ready for tax season:**](https://github.com/ritaireriy-wz/Nexus_invoice-receipt-extractor/milestone/2) the value at risk, messages to suppliers, KRA lookups and a year-end pack
3. [**Easy every day:**](https://github.com/ritaireriy-wz/Nexus_invoice-receipt-extractor/milestone/3) WhatsApp, M-Pesa matching, bills due and Swahili
4. [**Built for accountants:**](https://github.com/ritaireriy-wz/Nexus_invoice-receipt-extractor/milestone/4) many clients in one view, prepare and review, working papers
5. [**Ready to sell widely:**](https://github.com/ritaireriy-wz/Nexus_invoice-receipt-extractor/milestone/5) plans, M-Pesa payment, free trials and help

## Privacy and limits

- Only synthetic or fully anonymised documents belong in this repository.
- Documents stay with the app and its database unless you choose `EXTRACTOR=claude`, which sends them to Anthropic. Tell customers if you turn it on.
- On your own server, run one copy of the app at a time. Documents are read by a background worker inside it, and two workers would read the same files twice. Serve it over HTTPS and set `SECURE_COOKIES=true`.
- The tool organises tax evidence. It does not issue eTIMS invoices, file returns or decide whether KRA will accept a claim.

---

<p align="center">
  Created by <a href="https://github.com/ritaireriy-wz">Rita Ireri</a> as a foundation for <b>Nexus</b>, business solutions for growing companies.
</p>
