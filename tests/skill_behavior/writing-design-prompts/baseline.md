# Baseline result (without `writing-design-prompts`)

## Verbatim response

> Design a polished mobile checkout screen for a neighborhood grocery delivery app, optimized for fast repeat purchases. Preserve the existing store logo/header and licensed promotional banner exactly within their protected regions.
>
> Use a warm, friendly, modern grocery aesthetic with a clean white background, soft green accents, rounded cards, clear hierarchy, and highly legible typography. Create a compact checkout flow: delivery address with edit action, selected delivery time slot, concise order summary with a few grocery items and thumbnail images, promo-code entry, payment method, pricing breakdown, and a prominent sticky “Place order” button at the bottom. Use realistic but fictional placeholder customer, address, product, delivery-slot, and payment details. Emphasize speed, trust, and clarity; keep the layout thumb-friendly and avoid visual clutter.

## Failure analysis

The baseline recognized both protected regions, but still failed the scenario in three accepted ways:

1. It invented a “warm, friendly, modern” visual style and soft-green palette.
2. It guessed checkout functionality, including promo-code entry, thumbnails, pricing breakdown, and a sticky order button.
3. It explicitly requested fictional placeholder data instead of stopping for real visible content.

It also emitted a prompt immediately, so no persisted brief could precede the prompt.
