# Bluff Premium payments: provider choice and setup

Status (Dec 2026): backend foundation only (`billing.py`), Stripe **test mode**. Nothing is purchasable:
Checkout is admin-only until `PREMIUM_PURCHASES_ENABLED=1`, and live keys are refused until
`BILLING_ALLOW_LIVE=1`. No new paid service was added.

## Providers compared (US prices, checked Dec 12, 2026)

| | Stripe (Checkout + Billing) | Stripe Managed Payments | Paddle | PayPal | Lemon Squeezy |
|---|---|---|---|---|---|
| Card fee | 2.9% + 30¢ domestic; +1.5% international cards; +1% currency conversion | the same **plus 3.5%** | 5% + 50¢ all-in | 3.49% + 49¢ (PayPal Checkout); 2.99% + fixed fee for cards | 5% + 50¢ |
| Subscriptions | Billing: 0.7% of billing volume, no monthly fee | Billing billed separately | included | PayPal Subscriptions | included |
| Monthly fee | none | none | none | none | none |
| Chargebacks | $15 per dispute received; +$15 to contest manually (refunded if won) | handled by Stripe (merchant of record) | included | own dispute fees | n/a |
| Refunds | no fee, but the original processing fee isn't returned | — | — | — | — |
| Sales tax / VAT | you (Stripe Tax optional, 0.5% per transaction) | Stripe files it (merchant of record) | Paddle files it (merchant of record) | you | n/a |
| Notes | test mode is free; card updater, Smart Retries, dunning emails, customer portal | checkout only through Stripe Checkout | **products under $10 aren't on standard pricing** (bespoke pricing) | | **no new sign-ups; shutting down Mar 31, 2027** |

Example, a $4.99/month subscription paid with a US card:
- Stripe + Billing: 2.9% + 30¢ + 0.7% ≈ **$0.48** (about 9.6%)
- Paddle: 5% + 50¢ ≈ **$0.75** (about 15%), and under-$10 products need custom pricing
- PayPal Checkout: 3.49% + 49¢ ≈ **$0.66** (about 13%)

**Recommendation: Stripe Checkout + Stripe Billing**, with Stripe-hosted Checkout and the customer portal:
lowest cost at Bluff's price point, no monthly fee, free test mode, Python-friendly REST API and signed
webhooks (what billing.py uses), card updating and retries built in. Revisit Managed Payments (Stripe as
merchant of record, +3.5%) once Bluff sells meaningfully outside the US or sales-tax registration becomes a
burden.

## Card handling

Bluff never receives card numbers, expiry dates or CVCs. Stripe Checkout (and the customer portal for card
changes) validates them: invalid numbers, past or impossible expiry dates and declines are rejected by Stripe
before anything reaches Bluff. Expired saved cards are refreshed by card-network updaters where available;
otherwise the renewal fails, `invoice.payment_failed` arrives, and the 3-day grace period applies.

Stripe test cards for each case (test mode only): `4242 4242 4242 4242` succeeds, `4000 0000 0000 0002`
declines, `4000 0000 0000 0069` is expired, `4000 0000 0000 0341` attaches but fails when charged (a failed
renewal), `4000 0000 0000 0259` creates a dispute.

## Refund policy: what can and can't be promised

- A US merchant may sell subscriptions as non-refundable if the policy is disclosed before purchase.
  Stripe expects the refund policy to be shown to the customer.
- A no-refund policy can't stop a **chargeback**: the cardholder can dispute through their bank, and the card
  network decides. Bluff pauses Premium while a dispute is open (billing.py).
- **California's Automatic Renewal Law** (amended, in effect July 1, 2025) requires clear renewal terms before
  purchase, the customer's express affirmative consent to the auto-renewal, an acknowledgment they can keep,
  and online cancellation that's as easy as signing up. Cancellation must be offered regardless of the refund
  policy (the Stripe customer portal provides it). The FTC's "click-to-cancel" rule was set aside in court in
  July 2025, but California's law now works as the practical national standard.
- EU/UK consumers have a 14-day withdrawal right for digital services unless they expressly agree to start right
  away and acknowledge losing it. If Bluff sells there, that consent needs its own checkbox.
- Not legal advice: have the final wording reviewed before launch.

Suggested wording, small and muted near the bottom of checkout:

> Bluff Premium renews every month at $X.XX until you cancel. Cancel anytime in Settings; you keep Premium
> until the end of the period you paid for. Payments are non-refundable once completed, except where the law
> requires a refund.

Plus one checkbox (unchecked by default): "I agree that Bluff Premium renews monthly until I cancel."

## Setup (when you decide to go ahead)

1. Create a Stripe account (no fee). Stay in **test mode**.
2. Products → add "Bluff Premium", a monthly recurring price. Copy its `price_…` id.
3. Developers → API keys: copy the **test** secret key (`sk_test_…`).
4. Developers → Webhooks → add endpoint `https://bluff-api.onrender.com/api/billing/webhook` with events:
   `checkout.session.completed`, `customer.subscription.created`, `customer.subscription.updated`,
   `customer.subscription.deleted`, `invoice.paid`, `invoice.payment_failed`, `charge.refunded`,
   `charge.dispute.created`, `charge.dispute.closed`. Copy its signing secret (`whsec_…`).
5. Settings → Billing → Customer portal: allow updating payment methods and canceling.
6. On Render (bluff-api → Environment): `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRICE_PREMIUM`.
   Leave `PREMIUM_PURCHASES_ENABLED` and `BILLING_ALLOW_LIVE` unset until you approve launch.
