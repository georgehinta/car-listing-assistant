# Muse handoff (Milestone 04)

Source: the owner's spec "Marketplace auto listing app: integration spec for the T3 build", 2026-11-19.
Code: [`agents/automotive_sales/handoff.py`](../../agents/automotive_sales/handoff.py), the *Muse package*
card on the review screen ([`handoff.js`](../../agents/automotive_sales/app/static/handoff.js)).

## Split of work

The app builds a ready-to-post package. **The app never posts**: there are no calls to Meta and no browser
automation. The owner gives the package to Muse, who posts it in the owner's signed-in browser and returns
the live listing link. The owner records that link in the app.

## Owner decisions (2026-11-19)

1. The Marketplace **price field is the weekly payment**, entered by the owner or taken from the payment
   calculator. The purchase price from the screenshot is recorded in the log only. It never appears in the
   package or the description.
2. No "nearly new" wording. The validator keeps rejecting "new".

Update 2026-11-22: decision 1 now follows the ad's price tab. On a payment tab (weekly, bi-weekly, monthly)
it holds that payment, and the purchase price stays out of the package and the description. On the Full price
tab it holds the listing price, which the description also shows ("Priced at $41,500!"). The package adds
`price_mode`; `weekly_payment` is set only on the weekly tab.
3. The duplicate check only sees ads that went through this app (or that the owner recorded as *Posted by
   me*). Listings posted elsewhere are not visible to it.

## Package

`outputs/listings/<id>/package.json` plus `01.jpg`, `02.jpg`, … in the reviewed order. Keys follow section 5 of
the spec (`title`, `price`, `location`, `category`, `vehicle_type`, `body_type`, `condition`, `year`, `make`,
`model`, `trim`, `mileage_km`, `engine`, `drivetrain`, `exterior_colour`, `fuel_type`, `vin`, `stock_number`,
`clean_title`, `carfax_no_accidents`, `carfax_one_owner`, `weekly_payment`, `description`, `photos`,
`share_to_groups`, `approved_by_george`). Two additions:

- `photos_after_publish`: Muse takes at most 10 photos per upload, so photos 11 and later are listed here and
  added after publishing.
- `muse_notes`: the fixed posting rules: one listing at a time, the price field holds the weekly payment, pick
  the location from Facebook's suggestions, stop on any block or duplicate flag, never use the CLI
  `marketplace listing edit`, and no group shares.

How each value is set:

- From confirmed screenshot facts: year, make, model, trim, kilometres, engine, drivetrain, colour, body.
- Found by code in the screenshot text, editable by the owner: VIN (validated with its check digit), stock
  number, fuel type.
- `condition`: always *Excellent*, the best option (owner rule, 2026-11-20). The owner can still change it.
- `location`: `LISTING_LOCATION` (default `Exampleton, BC`, a made-up town).
- Carfax flags: true only when the screenshot text or a confirmed fact says so.

## Checklist (spec section 10)

`package.json` is written only when every item passes. Otherwise it is removed.

- The ad is approved and the validator found no problems.
- The template layout is exact.
- The price line shows the ad's price in its tab: the payment, or "Priced at" the full price.
- No em dash or double hyphen anywhere.
- The owner's phone number is the only phone number.
- None of these appear in the description: VIN, stock number, purchase price, "96 months", "doc and tax", "++".
- Only the owner's photos are used, in order, with photo 01 as the cover. The screenshot is never a listing
  photo.
- These form fields are filled: year, make, model, kilometres, price, location, body, condition, fuel,
  colour and VIN.

## Posting log and stops (spec sections 8 and 9)

`data/postings.json` holds one entry per ad: VIN, title, model, price, purchase price, description, status
history, the date sent, Muse's listing ID and the live URL. A new package is held when:

- **Duplicate:** another active entry (*Sent to Muse*, *Live*, *Posted by me*) has the same VIN, or the same
  model, the same price and a description at least 90% similar. Only the owner can release it (*It's not a
  duplicate*, with a reason).
- **Pacing:** another package is still *Sent to Muse* without a recorded result.
- **Block:** any entry is marked *Facebook showed a block or warning*. Everything stays held until the owner
  changes that entry.

Once an ad is sent to Muse, its package details are locked. *Edit again* removes the package and clears a
duplicate release.

## Muse inbox: no hand-off (owner request, 2026-11-20)

The owner does not want to hand each package to Muse. With `MUSE_INBOX_DIR` set to a folder that Dropbox
shares with Muse's Dropbox connector (for example a `Muse Inbox` folder in Dropbox), the app does it:
[`muse_inbox.py`](../../agents/automotive_sales/muse_inbox.py), checked once a minute.

- **Send:** the oldest approved ad whose package passes every check, and which was approved after the inbox
  was first switched on (`DATA_DIR/muse_inbox.json`), gets one folder: `01.jpg`… in order,
  `package.json`, `description.txt`, `INSTRUCTIONS.txt` and `video.mp4` when the ad's video is made. The
  folder is written under a hidden temporary name and renamed when complete. The log then says *Sent to
  Muse*, so the existing pacing hold keeps the next car back. A video still being made holds the car until
  it is done.
- **Muse:** a Muse task (scheduled, or started by the owner) reads `INSTRUCTIONS.txt`, builds the listing, and
  asks the owner to approve it before publishing. That approval in Muse is the owner's only step.
- **Result:** Muse writes the Marketplace link to `RESULT.txt` in the folder. The app records the listing as
  *Live* and removes the folder (the originals stay in `outputs/listings/<id>/`). Any other text in
  `RESULT.txt` is kept as a note and the car stays held for the owner.
- **A link that belongs to another ad** (Muse quoting the old listing in a duplicate note) does not mark the car
  live: it is kept as a note, the car stays held and its folder stays (otherwise the new car's folder would be
  removed by mistake).
- **Replace the live listing:** when a held duplicate matches a listing that is live
  with a link (the same car posted again, for example with better photos), the owner can
  release it as a replacement. `INSTRUCTIONS.txt` then tells Muse to delete the old listing first, post the new
  one, and stop if the old one cannot be deleted; `package.json` lists `replaces_listings`. When the new link
  comes back, the old entry is recorded as *Removed*. The listing details are never changed to get past
  Facebook's duplicate check.
- **Resend to Muse** (review screen, owner request 2026-11-29): for an approved car that already went, the app
  rebuilds its folder from `outputs/listings/<id>/` and the current video, adds the owner's optional note to the
  top of `INSTRUCTIONS.txt` (for example "delete the old listing first"), and puts it at the end of the queue.
  A recorded live link moves to `previous_url`.
- Still the owner's to confirm: whether Muse's Dropbox connector and scheduled tasks are available on their
  account, and whether Muse can write `RESULT.txt`. Without the write-back, the owner records the link on the
  review screen as before.

The app still never posts and never calls Meta.
