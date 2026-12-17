# BharatDoc: paid pilot runbook

**Status: rehearsal only.** No provider account, live checkout, paid hosting, or paid pilot is enabled. Do not send a payment link, accept money, or take client invoices just because the offline check passes.

## First paid offer (proposal, not a price list)

**Proposed starting quote: ₹7,500 one time for the full two-week pilot**, subject to operator sign-off and applicable tax treatment. No auto-renewal, public price listing or payment link.

One CA firm, one named reviewer, one GSTIN, one GST period, and up to 25 consented invoices over a two-week pilot. Deliver a reviewed Excel audit workbook and one review call. Keep the pilot invite-only; no GSTN login, filing, ITC certification, automated emails or automatic renewal. Customer-facing promises and price require operator approval. This is a pricing hypothesis, not a measured market rate: at most three hours of operator review and handover at an internal ₹2,500/hour planning rate. Check the initial synthetic rehearsal's timing, hosting and provider fees before quoting. If the agreed scope costs more to deliver, revise the scope or price instead of charging a surprise fee. Review actual effort and corrections before proposing a subscription.

Set up a **private** HTTPS environment separate from the public synthetic demo. Excel is the retained deliverable. Operators may enable the optional private history only after checking saved summaries survive a restart, validating account isolation and expiry, and approving the retention terms. It does not keep invoices, OCR text, invoice identifiers or complete results. Do not advertise full document storage, team access or self-service billing. Confirm which reconciliation workflows are available and describe sample-only UI honestly; no promise of a live GSTN feed. If the private environment needs paid infrastructure or higher model spend, stop for operator approval.

## Before any invitation or charge

- Confirm applicable employment/business permission and conflicts with the appropriate authority. Do not approach an organization involved in official duties or import workplace documents. Where previous sanction or another approval applies, obtain it before proceeding commercially.
- Have the responsible owner approve scope, price, business identity, operator/support contact, GST/invoicing treatment, refund and cancellation terms, and documented restoration/refund steps. Do not take an advance for a service that is not ready.
- Publish a reviewed privacy notice and terms that describe the actual pilot host, whether and how model providers receive document material, retention/deletion, support, disclosures and data processing authority. Confirm host logging, model/tracing/retention settings and client authorization before uploads. Never ask customers to put invoices or GSTINs in checkout notes. Use a separate authorized channel for business records.
- Verify named-account login, denial without a session, no cross-client access, logout and revocation. Verify controls on the running private host, not just locally. Verify real-mode extraction with synthetic data first, then use only properly authorized and minimized examples under the agreed privacy controls. Benchmark extractor fields independently of tax-rule results; review every pilot result. No government or restricted employer data.
- Verify output and fallback labeling, workload and spend caps, support capacity, and a rollback drill. Have the customer retain their authorized copy of exported workbooks.
- Review Razorpay [activation and Test/Live guidance](https://razorpay.com/blog/instant-payment-gateway-activation-india/), [merchant terms](https://razorpay.com/terms/), and the current [pricing](https://razorpay.com/pricing/). Merchant verification and product approval are account-specific; confirm supported fees, tax and settlement terms before opting in. Free demo hosting does not make payment processing free. No fees were incurred by creating this runbook.

## Checkout: one hosted link, manual provisioning

Use the [Razorpay Dashboard Payment Links workflow](https://razorpay.com/docs/payments/payment-links/create). Keep payment pages at the processor; BharatDoc does not accept card, UPI or bank credentials. No API keys, callback, public payment button, or entitlement webhook is needed for one firm.

1. **Rehearse locally** with the command below. If the operator already has authorized provider access, run the same workflow in Razorpay Test mode with provider-provided test details only. Never switch to Live mode to make a test pass.
2. **For an approved pilot only:** assign a unique opaque internal reference, quote an exact INR total with the applicable invoice/tax treatment, confirm the scope and terms, and record all of these in a restricted operator ledger. Keep the ledger out of GitHub, app upload flows, support logs and any shared links. The vendor short URL is intended only for the invited customer; treat it accordingly.
3. In the matching Dashboard environment, create a standard one-time link with that exact amount and reference, disable partial payment, set an expiry, and leave customer notifications/reminders disabled unless separately approved. Save the link ID beside the reference. Share the link only with the approved recipient, after all readiness gates pass.
4. Confirm payment in the signed-in Dashboard. Match the **link ID**, **reference**, **INR**, **expected gross amount**, full paid status and a **single captured payment** for the exact amount. A redirect, screenshot, forwarded receipt, or customer claim is not evidence. Check the current payment record for refunds/disputes in addition to the link status. Do not record a payment ID against two references. See the [documented link states](https://razorpay.com/docs/payments/payment-links/states) and [standard link record fields](https://razorpay.com/docs/api/payments/payment-links/fetch-id-standard); if inspecting API representations, INR integers are paise (e.g. 12500 = ₹125).
5. Only after manual confirmation, mark the reference fulfilled once, issue the appropriate invoice/receipt, and provision the agreed named access manually. Track settlement separately from capture, noting fees/taxes/net and exceptions. At pilot expiry, revoke access and follow the published data handling commitments.
6. **Stop on anomalies:** missing/incorrect payments, expired or duplicate links, refund/chargeback, new confidentiality issue, exceeded limits or unreliable output. Cancel unpaid links where supported, suspend provisioning, and preserve minimal incident/payment evidence in authorized records. Never try to cancel a captured payment instead of using the applicable refund workflow. Arrange refunds through the Dashboard as appropriate under agreed terms, record the refund ID and status, and revoke pilot access when required.

## Local rehearsal

From the repository root, without dependencies or credentials:

```sh
python -m scripts.rehearse_paid_pilot paid
python -m scripts.rehearse_paid_pilot wrong-reference  # holds; exit 1
python -m scripts.rehearse_paid_pilot replay           # holds; exit 1
```

The script only uses built-in fixtures. A success means the synthetic case is eligible for manual review; it does not verify a transaction, provision an account, or establish merchant approval. During provider Test-mode acceptance, additionally record separate evidence for expiry/cancellation, refunds and changes to a previously captured payment, wrong reference/amount, replay, and the ledger's once-only fulfillment procedure. Merchant verification and any real payment need separate operator authorization.

## When to automate

Revisit billing only after the manual workflow has been validated with an approved pilot. Require a durable order-to-account mapping with unique provider IDs, verified signed webhook bodies, replay protection/idempotent writes, out-of-order event handling with reconciliation, deliberate handling of refunds/disputes and enforced entitlement checks. A link callback alone must never grant access. Keep the test and live environments and credentials separate, and re-run sandbox checks before any production change.
