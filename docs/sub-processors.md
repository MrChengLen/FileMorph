# Sub-processors

A *sub-processor* is a third-party service that processes personal data on
behalf of the controller (you, when you self-host; us, when you use the
SaaS at filemorph.io). Article 28 GDPR requires you to disclose your
sub-processors to data subjects and to put a Data Processing Agreement
(DPA) in place with each one.

This document lists the sub-processors that a default FileMorph
deployment may touch, the data category each one receives, and the
toggle that disables it. **None of these are activated until the
corresponding feature is configured** — a Community Edition deployment
that runs anonymous conversions only contacts no sub-processors at all.

Self-hosters: copy this file into your own privacy documentation, prune
the rows that do not apply to your deployment, and add any additional
services you have integrated. The default fields are reproduced here as
a starting template, not as a binding statement about your deployment.

## Default-deployment sub-processor list

| Service | Purpose | Data category | Region | Toggle |
|---|---|---|---|---|
| **Hetzner Online GmbH** | Server hosting | Whatever the server holds: uploads while they are processed, the database if configured (accounts, usage records, audit log), and the logs — access logs with client IPs are written by the reverse proxy and by the application's uvicorn server. | Data centre in Germany. | Inherent to the deployment; switch hosting provider to opt out. |
| **Cloudflare, Inc.** | DNS, DDoS protection, edge caching | All traffic to the service: the edge terminates TLS, so it handles request metadata (client IP, URL, headers) and, in transit, request and response bodies — uploaded and converted files included. FileMorph uses no Cloudflare storage. | United States; global network. Transfer basis: EU-U.S. Data Privacy Framework certification (adequacy decision); the EU SCCs in Cloudflare's DPA apply if the certification lapses. Keeping processing inside the EU (Data Localization Suite) is an Enterprise add-on. | Optional; remove the proxy and serve the origin directly. |
| **Stripe Payments Europe, Ltd.** | Payment processing (Cloud Edition only) | Customer email and an internal user identifier; card data is collected by Stripe directly and never reaches FileMorph. Stripe processes payment data partly as an independent controller (e.g. fraud prevention). | Ireland (contracting entity); Stripe also processes data in the United States — EU SCCs in Stripe's DPA. | Disabled when `STRIPE_SECRET_KEY` is empty. |
| **Zoho Corporation GmbH** (contracting entity for Germany) | Transactional email (sign-up link, email verification, password reset, notes about new passkeys, payment-failure notices, account-deletion confirmation), delivery of contact-form messages to the operator, and the operator's mailbox | Recipient address and the email body (e.g. a reset link); for a contact-form message, the sender's name, email address, subject and message; emails people send to the operator. | EU data centres in Amsterdam (NL) and Dublin (IE). In rare cases staff of Zoho's Indian group company may access data remotely for technical support — a third-country transfer covered by the EU SCCs. | Disabled when `SMTP_HOST` is empty. |
| **GitHub Inc.** | Source distribution and issue tracking; on filemorph.io also the public status page (GitHub Pages) | Public repository metadata; for visitors of the status page, their IP address and request data. Not in the request path of any deployment. | United States. Transfer basis: EU-U.S. Data Privacy Framework certification (adequacy decision). | Inherent to the open-source distribution model; the status page only where an operator runs one there. |

## What FileMorph itself does NOT send out

The FileMorph application code, by design, never transmits user-uploaded
files, file contents, or filenames to any sub-processor. The only outbound
calls in the application code are:

- PostgreSQL queries to the configured database (Cloud Edition).
- SMTP submissions to the configured relay: account and billing emails
  (Cloud Edition), and contact-form messages and cancellations that need
  manual handling to the operator.
- Stripe API calls — creating the customer and the Checkout and
  Billing-Portal sessions, setting a subscription to end when its holder
  cancels online, cancelling subscriptions when an account is deleted —
  and responses to Stripe's signed webhooks (Cloud Edition, paid tiers).

There is no analytics beacon, no telemetry endpoint, no "phone home" call,
and the pages load nothing from another domain — Tailwind, fonts, the
Chart.js library used by the admin cockpit, and the Swagger UI behind
`/docs` are all served from the deployment's own origin. If a proxy such
as Cloudflare sits in front of that origin (as on filemorph.io), these
requests pass through it like every other request — see the table above.

## Adding a sub-processor

If you integrate an additional service (object-storage backend, external
auth provider, observability vendor), update this file in your fork and
publish the updated list to your data subjects before activating the
feature. Procurement reviewers and DPOs use this document as the
single-source list when evaluating a deployment for use behind their
firewall — keeping it current is a contractual obligation under most DPAs.
