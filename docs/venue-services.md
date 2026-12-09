# Venue services and activation

## Integrations (keys for outside services)

**Admin → Bookings → Integrations** (superusers only) is where the keys for Claude, Stripe,
Toast, SendGrid and Twilio go. Paste each one, save, then press **Check connections**: it
makes one read-only request per service and says what works. Nothing needs a redeploy.

- Keys are stored encrypted with a key derived from `DJANGO_SECRET_KEY`. If that secret
  changes, put the old one in `DJANGO_SECRET_KEY_FALLBACKS` or enter the keys again (the
  page says when it can't read them).
- A key set as a Railway or Vercel variable wins; the admin box is then locked.
- Saved secrets are never shown again, only the last four characters. A blank box keeps the
  saved value; tick **Remove** to clear it.
- The page lists the Stripe webhook and Twilio addresses to paste into those services.
- Daily reminders run from a Railway cron service, or Vercel's cron with `CRON_SECRET`
  (below), not from this page.

All features use the existing account gate, owner-scoped workspace, serif headings,
forest-green and bronze palette, and Django admin. No new third-party package is needed.

| Feature | Where to configure it | Customer route |
| --- | --- | --- |
| Walkthrough appointments | Publish **Walkthrough slots** (Chicago time); confirm/decline **Walkthrough appointments** | `/walkthroughs/`, `/account/walkthroughs/` |
| Catering menu | Publish **Catering items**, grouped by category, with confirmed prices and dietary notes | `/catering/` |
| Catering menu from a file | **Menu uploads → Add**: upload a PDF or photo; Claude reads it into draft items; check them (especially prices) and choose **Publish to the catering menu**, which replaces the live menu. Needs `ANTHROPIC_API_KEY` | `/catering/`, `/catering/order/` |
| Catering orders | Review **Catering orders** (items, quantities and prices copied at order time); set status to Confirmed or Cancelled | `/catering/order/`, offered after "Do you want to order catering with us?" on the request form |
| Packages and deals | **Event packages** and **Package offers** | `/packages/`, `/account/packages/` |
| Custom event types | **Event type options**, including activation and order | Booking and edit forms |
| Extra questions | **Booking questions**; optional/required, type, choices, applicable event types, and order | Booking and edit forms |
| Timing | **Venue settings → Booking questionnaire → Require event times** | Chicago start/end times, same day |
| Recent events | Manually publish **Recent events**, using approved photography and copy | `/recent-events/` and the homepage |
| Loyalty | **Venue settings → Loyalty**, **Loyalty rewards**, **Loyalty credits**, **Reward redemptions** | `/account/loyalty/` |
| Feedback and reviews | **Event feedback** (private), optional **Venue settings → Review URL** | Owner-only feedback on completed events |
| Online payments (Stripe) | Add rows under **Payments** on an event or catering order (or **Payment requests → Add**). The customer is emailed a private pay link. Needs `STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET`; without them, requests say "by invoice" | `/pay/<id>/`, `/account/payments/`, the event page |
| Toast menu import | **Menu uploads → Import from Toast**, check the drafts, then publish. Needs Toast Standard API access (`menus:read`). **Venue settings → Online ordering link** adds a link to the restaurant's own ordering page | `/catering/` |

No menu prices, promotions, testimonials, recent-event stories, or rewards were fabricated or
published by migrations. Staff must publish the actual business content. The migration adds
common event-type options; staff can change or archive them. Historical event labels fall back
to the stored code when an option has been deleted. Archive types to retain their labels.

## Email, texts, and scheduling

1. In Admin → Integrations (or as Railway variables) set `SENDGRID_API_KEY`, `DEFAULT_FROM_EMAIL` (a verified
   SendGrid sender), and `PUBLIC_SITE_URL` (the full HTTPS origin used by customers).
   When the API key is present, the SendGrid backend sends both transactional emails and
   password resets. Without it, the existing SMTP settings remain available. Development
   without a key uses console email.
2. For texts set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, and `TWILIO_FROM_NUMBER`. Configure
   the number with Twilio for the intended destinations, and set its incoming-message webhook
   to `https://YOUR_DOMAIN/notifications/sms/`. The webhook validates Twilio's signature before
   changing preferences; STOP/UNSUBSCRIBE variants disable app texting. Re-enabling texting
   in the app does not override Twilio's own blocked-recipient state.
3. Schedule the daily run at 14:00 UTC (8am winter / 9am summer in Chicago):
   - **Railway:** add a cron service (README, "Daily reminders"): the same repository, start
     command `python manage.py send_event_notifications`, cron schedule `0 14 * * *`. It
     runs, sends what's due, and exits.
   - **Vercel:** set a long random `CRON_SECRET`. The included `vercel.json` calls
     `GET /notifications/dispatch/` daily with `Authorization: Bearer $CRON_SECRET`; without
     the secret that URL always refuses.
4. Turn on **Automated email** and/or **Automated SMS** under **Venue settings**. They start
   **off**. Staff can set the number of days ahead for reminders and the post-event delay.
   Customer account preferences are checked again immediately before sending. Texting and
   feedback invitations are opt-in; email event updates can be turned off.
5. **Scheduled notifications** shows delivery state, attempts, and safe failure summaries.
   Failed sends retry at most three times, at least five minutes apart; staff can requeue failed
   rows after fixing configuration. `sent` means accepted by the provider, not handset/inbox
   delivery. Atomic queue claims and unique recipient/event keys prevent overlapping scheduler
   runs from sending the same row twice. A provider accepting a request before a network
   timeout can still produce an ambiguous result; review provider logs before manually retrying.
   A process interrupted in `sending` is left for staff/provider investigation rather than
   automatically risking a duplicate. Each invocation has a short delivery budget and processes
   at most 100 due messages; monitor the queue if increasing volume.

The same command can be run more often if needed. Schedule times
are local 8am on the configured day; actual delivery follows the scheduler's cadence. If it is
not configured, reminders do not run. No live provider credentials or production settings were
changed by this implementation, and no live text/email was sent as part of verification.

Only confirmed events and confirmed future walkthroughs get reminders. Post-event invitations
require a completed confirmed event and the customer's feedback preference. Invites link to a
login-protected, owner-only form. Public reviews are optional and offered equally for every
rating; private comments are never automatically published. The scheduler uses a bounded
catch-up window, so enabling automation does not email the entire historical booking list.

## Loyalty and offers

The loyalty program starts **off**. Set the earning start date and points per completed event,
publish real rewards and their costs, then enable it. Completed confirmed events since that
start date earn one immutable credit each. Pending, cancelled, declined, and future events do
not. Changing the earning rate does not rewrite existing credits. Staff can add signed manual
adjustments with a reason. Requests reserve points under a per-customer database lock;
declining a redemption releases them. Approved/redeemed rewards keep their cost. Rewards are
requests for venue approval, not cash or automatic payment discounts. If a completed event is
later reversed, staff should add an explanatory credit adjustment.

Offers are either percentage or fixed USD reductions, with inclusive validity dates and
published terms. The largest current saving is shown, never stacked, and never below zero.
These are date-of-request offers; additional eligibility belongs in the displayed terms and
written proposal. Packages without confirmed base prices still say Request pricing. Booking
price/title snapshots preserve the requested package even after prices or promotions change.

## Operational notes

- Migrations preserve existing bookings and add optional timing/catering fields and answer
  snapshots. Admin can require times on new/edited requests after enabling the setting.
- Custom answers store both label and value. Archiving a question retains old answers. Changing
  a question's kind/choices can require a customer to answer it again while editing; use a new
  question for a substantial change.
- Walkthroughs reserve a single published slot under a database uniqueness constraint. Cancellation
  releases it. Active slots' start/end times are read-only in Admin; cancel and arrange a new slot
  when a visit needs moving. These appointments do not hold the event calendar.
- Payment integration is intentionally not implemented or activated, per the requested scope.
- Run `python manage.py migrate`, `python manage.py check`, and the complete pytest suite.
  Tests mock provider calls; use a controlled test recipient separately when activating providers.

## Reading menus with Claude

**Admin → Menu uploads → Add menu upload.** Give the menu a name and choose the file (PDF, JPG,
PNG, WebP or GIF, up to 4 MB; iPhone HEIC photos must be saved as JPG first). On save, the file
is sent to Claude (`claude-opus-5-5`), which returns the items in a fixed JSON shape: section,
name, description, dietary notes, price and price note. They are saved as **unpublished** items
on the review screen, in the menu's own section order, with a "Check these" list of anything
Claude could not read clearly. Prices that are not numbers are left blank and listed there.

Check every item against the file (the review screen links to it), fix anything, then choose
**Publish to the catering menu**. Publishing makes these items the menu and takes items from
earlier menus off it; catering orders already placed keep the prices they were placed at.
**Read again with AI** replaces the drafts. A live menu is not read again: upload a new file as
a new menu instead. Items can always be added or edited by hand under **Catering items**.

Setup: create an API key at https://platform.claude.com and paste it in Admin → Integrations
(or set `ANTHROPIC_API_KEY` as a Railway or Vercel variable). Without it, uploads still save and the
review screen says AI reading is not set up. Each reading is one request, typically a few cents.
The upload waits for the answer (usually under a minute; the request gives up after about two
and a half minutes and retries once, inside the five-minute request limit on Railway and Vercel). The menu
file is sent to Anthropic's API for reading; it is a public-facing document, and no customer
data is included.


## Online payments (Stripe)

Customers pay on Stripe's hosted Checkout page; card details never reach this site, so no card
fields exist here. A payment counts as paid only when Stripe confirms it: through the webhook
(its signature is checked with the signing secret) or by asking Stripe when the customer
returns. The amount and currency must match the request exactly.

1. **Verify the business in Stripe.** Dashboard → Settings → Business details: legal name, EIN,
   the owner's identity, and the payout bank account. Until Stripe activates the account, only
   test mode works.
2. **Keys.** Dashboard → Developers → API keys. Copy the secret key (`sk_test_...` first,
   `sk_live_...` after activation) into Admin → Integrations (or a Railway or Vercel
   variable, `STRIPE_SECRET_KEY`). The publishable key is not needed.
3. **Webhook.** Developers → Webhooks → Add endpoint:
   - URL: `https://YOUR_DOMAIN/payments/stripe/webhook/`
   - Events: `checkout.session.completed` and `checkout.session.async_payment_succeeded`
   - Copy the endpoint's signing secret (`whsec_...`) into Admin → Integrations
     (`STRIPE_WEBHOOK_SECRET`).
   Test mode and live mode have separate endpoints and secrets; set the pair that matches the
   key in use.
4. Set `PUBLIC_SITE_URL` to the site's HTTPS address so
   emailed pay links point at it.
5. **Try it in test mode.** In the admin, open an event, add a row under **Payments** (for
   example Deposit, 1.00), save, open the emailed link, and pay with Stripe's test card
   `4242 4242 4242 4242`, any future date and any CVC. The request shows **Paid** in the admin
   and on the customer's event, and both sides get a receipt.

Staff can also mark a request **Paid** by hand (cheque, bank transfer) or **Cancelled**. Refunds
are made in the Stripe Dashboard.

## Toast

Toast keeps ordering and payments for approved partner integrations, so this site does not
place orders in Toast or take payment through it. It does two things:

- **Menu import.** With Toast *Standard API access* credentials (scope `menus:read`), set
  `TOAST_CLIENT_ID`, `TOAST_CLIENT_SECRET` and `TOAST_RESTAURANT_GUID` (and optionally
  `TOAST_MENU_NAME`, for example `Catering`, to import one menu only). Then **Menu uploads →
  Import from Toast**. Items arrive as unpublished drafts; items Toast prices by size or time
  of day arrive without a price. Check them and choose **Publish to the catering menu**.
  **Import from Toast again** refreshes the drafts.
- **Online ordering link.** In **Venue settings**, paste the restaurant's Toast online ordering
  page into **Online ordering link**; the catering page then links to it.


## Site assistant (chat)

An **Ask us** button on every public page and in the signed-in area opens a small chat that
answers questions about the venue and links to the right page. It uses Claude (the same
`ANTHROPIC_API_KEY` as menu reading); without the key the button is not shown.

- It knows the site's pages and the venue's public details from the admin (contact, packages
  and prices, catering sections). It never sees accounts, bookings or payments, and it cannot
  book, change or take payment for anything.
- Links can only be pages on this site. Replies say they come from an AI assistant.
- Nothing is stored on the server; the conversation stays in the visitor's browser tab.
- Each visitor can send 20 messages per 10 minutes, to keep costs predictable. Each answer is
  one short request to Claude Haiku 5.5 (fast and inexpensive); the venue details part of the
  prompt is cached between visitors. Menu reading still uses Claude Opus 5.5 for accuracy.
- To change what it says about the venue, edit **Venue settings** and **Event packages** in the
  admin; its instructions are in `bookings/assistant.py`.
