# Prices, promotions, members, gift cards and store credit

This guide is for the shop's managers. It covers promotions, scheduled price lists, shelf labels,
reduced-price stickers, members and their points, gift cards, store credit, emailed receipts and
the money-owed report. For the till itself (keys, tenders, printers) see
[Setting up a till](till-setup.md); for suppliers, deliveries, expiry dates and stock counts see
[Stock, suppliers and deliveries](stock-and-suppliers.md).

Who can do what (default roles): a **manager** does everything in this guide. A **supervisor**
can make reduced stickers and look customers up. A **stock clerk** can make reduced stickers. A
**cashier** can sign up members at the till. Settings (loyalty, gift cards, store credit, mail)
need an administrator (`settings.manage`).

## 1. Promotions

Open **Promotions** and choose **New promotion**. Give it a name (in the store's language; the
other language is optional), a kind, the products or categories it is for, and when it ends.
Leave **Starts** empty to start it now. Times are store time.

| Kind | What it does | Example |
| --- | --- | --- |
| Percent off | a percentage off each unit | 20% off juice |
| Amount off | an amount off each item | 0.50 off each soap |
| Fixed price | each unit costs this price | Only 1.00 |
| X for a price | a bundle of X items for one price | 3 for 5.00 |
| Buy X get Y | buy X, get Y free (100) or at a percentage off | buy 2 get 1 free |
| Spend threshold | an amount or percentage off the whole basket once it reaches a minimum spend | spend 20.00, get 2.00 off |

Amount off, X for a price and Buy X get Y are for items sold by the piece, not by weight.

In Buy X get Y the cheapest items of each group are the free (or reduced) ones, but the receipt
**shares the saving over all the items of the group**, by price, as it does for X for a price.
So nothing on the receipt shows as free, and each item returned refunds its share of what was
paid: with buy 1 get 1 free at 1.99, returning one refunds about half (0.99 or 1.00), returning
both refunds exactly 1.99.

A promotion can be changed only until it starts. Once it runs, **End now** stops it at once;
an upcoming one can be **Cancelled**. Neither can be undone. Ending a promotion while a customer
is at a till is safe: when the cashier presses pay, the till says "The total changed to …"
and shows the new total. The cashier tells the customer and takes the payment again (if the card
terminal was already used, adjust or cancel that payment on the terminal).

### How promotions combine

Every promotion that is running, and is for this store, is considered. They are taken in order
of **Priority** (a higher number first; with the same priority, the older promotion first).

1. **Item promotions** that cannot be combined (the normal case) go first. Each unit of a
   product gets at most one of them: the first one in priority order that applies to it.
2. **Promotions that can be combined** come next (the box **Can be combined with other
   promotions**; only *Percent off* can be combined). They take their percentage off what the
   unit costs after step 1.
3. **One spend threshold** comes last: the first one in priority order whose minimum the basket
   reaches (after steps 1 and 2). Only one threshold ever applies, so give the bigger one the
   higher priority.

**Members only** promotions apply only when a member is attached to the basket (see section 6).

Lines whose price did not come from the price list (a reduced sticker, a scale label with its
own price, a price override) get no item promotion. They do count towards a spend threshold and
take their share of its discount.

The same basket at the same moment always gets the same result.

### Worked examples

Orange juice costs 2.00. The promotions are "3 for 5.00" on juice (priority 10), "20% off juice"
(priority 5), "Members: 10% off drinks" (combinable, members only) and two thresholds.

- **4 juice, no member.** The first three units go to "3 for 5.00" (5.00, saving 1.00). The
  fourth unit gets "20% off" (1.60, saving 0.40). The customer pays 6.60.
- **4 juice, a member.** As above, then the combinable 10% comes off the 6.60: saving 0.66,
  the customer pays 5.94.
- **Two thresholds.** "Spend 50, get 6 off" has priority 10 and "spend 20, get 2 off" priority 0.
  A basket of 60.00 gets 6.00 off; a basket of 30.00 gets 2.00 off. Had the 20-get-2 the higher
  priority, the 60.00 basket would get only 2.00 off.
- **A reduced sticker.** Cheddar reduced to 2.50 with a sticker gets no item promotion, but its
  2.50 counts towards "spend 20".

### Check a promotion before it runs: the preview

On a promotion's page, **Try a basket** prices a basket you make up: add products, set the
quantities, tick **As a member** if you want, and press **Calculate**. It shows each line, which
promotions applied and what each saves, and the total. Nothing is sold or written. The preview
uses the *saved* promotions, so save your changes first. For a promotion that has not started,
the preview is priced at the moment it starts.

## 2. Scheduled price lists

Open **Price lists** to change many prices at a future date. The file is a CSV with these
columns:

```csv
sku,price,effective_from,effective_to
COF-500,10.00,2027-01-05,
JUI-1L,1.75,2027-01-05T08:00,2027-01-12
```

- `price` is in the shop's currency, as on a price tag (`10.00`).
- `effective_from` is when the price starts, in store time: a date (`2027-01-05`) means the
  start of that business day (the day cut-off, 04:00 unless set otherwise); a date and time
  (`2027-01-05T08:00`) means exactly then. It must be in the future.
- `effective_to` is optional: the moment the price stops and the previous price returns. A date
  means the start of that business day, so with `2027-01-12` the last day at this price is the 11th.
- At most 20,000 rows. A product may appear more than once, but not twice with the same start.

**Overlapping periods are not checked.** While two prices for a product are both in force, the
one that **started later** applies. This is useful: a one-week offer can sit inside a longer
price, and the longer price returns when the offer ends. It also means that a mistyped date is
not caught.

The file is checked first and nothing is scheduled until you press **Schedule … price changes**.
The check lists each change with the current and new price and its dates. **Read that table before
you schedule**, the dates above all. If the screen says the list *may
already have been scheduled* (the answer was lost), look at **Upcoming prices** before trying
again. Pressing again on the same screen with the same file never schedules it twice. **Cancel
this list** cancels the changes from that list that have not started yet.

**Upcoming prices** lists the price changes due in the next 30 days, or between two dates.

## 3. Shelf labels

A shelf label is *out of date* when what it would say (name, price, unit price, a running
promotion, a member price, the barcode) differs from what was last printed for it.

1. Open **Shelf labels**. Leave **Prices on** empty: the list then shows the labels as they must
   read at the **next opening** (the start of the next business day), so labels printed in the
   evening show tomorrow morning's prices. Pick a date to print for another day.
2. Filter by **Category** if you print one aisle at a time, and tick the labels to print (or
   **Select all shown**, or **Add a product** to reprint one that is not out of date).
3. For a sheet that is partly used, set **Start at label** to the first free position.
4. **Print**. The labels print on A4 sheets of the store's label sheet (Checkout settings,
   **Shelf label sheet**; set the printer to 100% scale, no "fit to page").
5. Check that they came out, then press **Mark … as printed**. Only then do they leave the list;
   a failed print leaves them on it.

Do this every evening, and after a price list or promotion is scheduled: the list always shows
what needs changing.

## 4. Reduced-price stickers (markdowns)

Open **Reduced stickers** to sell short-dated or damaged goods for less.

1. Choose the **Product**. Enter the **Reduced price** (for one pack or item; for goods sold by
   weight also the **Weight**), an optional **Use by** date, a **Reason** and the **Number of
   stickers** (1 to 200).
2. **Create and print**. The stickers print on the label printer, one per sticker, at the
   store's sticker size (Checkout settings, **Sticker size**: 58 × 40, 50 × 30 or 40 × 30 mm).
   Each shows REDUCED, the old and new prices and a barcode.
3. Stick one on each item. At the till the cashier scans the sticker, not the product barcode.

Each sticker sells **once**: scanning it again is refused ("already been sold"). **Print**
reprints the unsold stickers; **Cancel** stops the unsold ones from selling. The reduced price
must be lower than the shelf price; a reduction above the store's limit (**Largest reduction**,
90% unless changed) needs someone who may edit prices. Stickers use the **Sticker prefix** (two
digits, 20 to 29, 29 unless changed), which must not be one a scale label uses.

## 5. Loyalty points: settings

In **Checkout settings**, section **Loyalty**: switch on **Loyalty points** and set how many
points a member earns for every amount spent (for example 1 point per 1.00), what a number of
points is worth when redeemed, the fewest points per payment, and after how many months unused
points expire (0 = never). To let members pay with points, add a payment method of kind
**Points**. Points are earned on goods only, never on gift card loads.

The **Z report** has a **Loyalty** section with the day's points earned, redeemed, and reversed
(taken back when goods are returned).

## 6. Members

### Signing up and at the till

- **At the till**: **Customer** (F5), **New member**. A name and at least one of phone number,
  email or member card. Ask before ticking **Send receipts by email** or **Marketing
  messages**. The new member is attached to the basket.
- **Next visits**: the cashier scans the member card in the scan box (the till says "Member
  added: …"), or presses F5 and types the card code or the phone number. The till shows at most
  five matches, by exact phone number or card code only, with a name and the last 4 digits of
  the phone number. **Remove** takes the member off the basket.
- A member card code is 6 to 20 capital letters or digits and must not look like a bank card
  number. Order member cards whose codes are not used by any product barcode, sticker or gift
  card.
- The receipt shows the points earned and the balance; the card code is never printed in full.

### In the back office

**Customers** (supervisors and managers) finds a member by name, phone, email or card. A
manager can edit their details and consents, give a new card, and **Adjust points** with a
reason.

### Data requests

The shop keeps only a member's name, phone number, email, card code and consent choices.

- **"What do you hold about me?"** Open the customer and press **Export data**. A JSON file is
  saved with their details, purchases, points history, any cards in their name and the emails
  still kept. Give it to the
  member in person or by a secure route; do not leave copies on shared PCs.
- **"Delete me."** Press **Delete customer** and give a reason (do not write the customer's name
  in the reason). Their name, phone number, email and member card are erased, any points
  balance expires, and receipts waiting to be emailed to them are cleared. Their past sales are
  kept, without personal details, because the accounts need them. This cannot be undone; a
  deleted member must sign up again.

## 7. Gift cards

### Ordering and registering

1. Order printed cards from the card printer with a **list of codes** you give them. Each code
   is **8 to 24 letters or digits** (dashes are allowed too) and must be **unique**: never used
   for another card, a member card, a sticker or a product barcode. Codes are stored in capitals,
   so `gifta0001` and `GIFTA0001` are the same code.
2. Do **not** order codes that look like a bank card number: the system refuses them, so that no
   card number is ever stored. It looks at every stretch of 13 to 19 digits in the code (dashes
   between digits do not break it), so most codes of 16 digits or more are refused, also with a
   letter in front. The safe order is letters and digits mixed, with **never more than 12 digits
   in a row**, or numeric codes of 8 to 12 digits. (The owner may revisit this rule.)
3. Send the code list to the printer and **register the same list**: open **Gift cards**, give
   the batch a name, paste the codes (one per line) or choose a CSV file of codes, and press
   **Register cards**. If any code is refused, nothing is registered and the screen says which
   code and why. One registration holds at most **5,000 codes**: split a bigger order into
   several batches. Registered cards hold nothing until they are sold.
4. Keep the code list somewhere safe (it is as good as money once cards are loaded) and delete
   working copies.

### Selling and paying

- **Sell or top up a card**: at the till press **Gift card** (F1), scan the card, check what it
  shows, enter the amount and **Add to basket**. The amount must be between the **Smallest load**
  and what keeps the card under the **Largest card balance** (Checkout settings, **Gift cards**).
  A card load is paid in cash or a recorded tender (card terminal), never with another gift card,
  store credit or points. It is not a sale of goods: no tax, no stock, no promotion, no points.
- **Pay with a card**: in the payment screen choose **Gift card**, scan it, check the balance
  shown and the amount, and **Add payment**. The rest can be paid another way. The receipt shows
  what the card paid and its balance after.
- **Card lookup** (managers) shows a card's balance and history; a lost or stolen card can be
  **Blocked**, and a mistake corrected with **Adjust balance** and a reason.
- **Wrong codes**: after **10 unknown codes in 10 minutes** the system refuses every card code
  from that user, **even a valid one**. This stops guessing. Card lookups, gift card loads,
  payments by gift card or store credit note, and refunds to a gift card all stop for that user;
  the till says "Too many unknown card codes — wait a few minutes". It clears by itself within
  10 minutes. Meanwhile take another payment method, or let another cashier serve the customer
  under their own sign-in: the limit is per user, not per till.

Codes appear masked (`•••• 1234`) everywhere except on the card itself.

## 8. Store credit

A **store credit note** is a printed slip with a barcode that holds money for a later purchase.

- **Settings** (Checkout settings, **Store credit**): **Refunds to store credit** is **Only
  without a receipt** by default: a return *without* a receipt can be refunded as store credit
  (or cash); one *with* a receipt follows the way the sale was paid (see below). The other choices are
  **Never** and **With or without a receipt**. A sale that was paid with store credit can always go
  back to store credit, whatever this setting says. Notes can expire after a number of months
  (0 = never). Add a payment method of kind **Store credit** so that notes can be refunded to
  and paid with.
- **Returns without a receipt** refund **today's shelf price**, not what the customer paid: the
  till cannot know about a sticker or a promotion. Before approving one, the supervisor checks the
  item for a **reduced sticker** and whether a **promotion** is or was running on it, and if so asks
  for the receipt or refuses.
- **Issuing**: in Returns choose **Store credit** as the refund method. The note prints with the
  refund receipt. That printout is the only place its code appears in full: give it to the
  customer. **Print receipt again** reprints it if the printer jammed.
- **Redeeming**: in the payment screen choose **Store credit**, scan the note, and add the
  amount. Any rest is paid another way; what is left on the note stays on it.

### Refunds go back the way they were paid

When a sale with its receipt was paid by gift card, store credit or points, the refund goes back
the same way, so that they cannot be turned into money outside the shop:

- The till chooses that method and shows the **limits**: how much may go back to each method, and
  how much in **cash and to a bank card together**. That shared limit is the part of the goods that
  was *not* paid by gift card, store credit or points, less what was already refunded in cash or to
  a bank card. For example, goods of 30.00 paid with 20.00 from a gift card and 10.00 by bank card
  give at most 10.00 in cash and to the bank card, however the two are combined. Refunds to a gift
  card, points or a credit note do not use up this limit.
- **A refund larger than one method allows**: make **two returns**, for example two items to the gift
  card and one in cash.
- **Gift card**: the customer brings the card that paid. **Store credit**: a **new** note is printed,
  up to what was paid that way (with the setting **With or without a receipt** there is no such
  limit). **Points** go back to the member.
- **Cash or a bank card refund above the limit needs a supervisor** (permission **Refund gift cards, store credit or points
  in cash or to a bank card**, `refunds.credit_as_cash`; supervisors and managers have it by default). Use it when the
  gift card is lost, blocked or expired, when the member was deleted, or when a single item costs
  more than a method allows. Check why before approving. A refund approved this way counts against
  the limit of later returns of the same sale. No approval lets a bank card take back more than it
  paid. The audit log shows the amount above the limit (`credit_as_cash_minor`).
- **A free item** (0.00) cannot go to a gift card or credit note: choose **Cash**.
- If the refund is also above the **refund limit**, one person must hold both that permission and
  **Large refunds** (a manager by default) and approves once for both.
- Sales paid only in cash or by bank card, and returns without a receipt, are not affected.

## 9. Emailed receipts

Members who ticked **Send receipts by email** get their receipt by email after each sale, if the
shop switches it on (Checkout settings, **Email receipts to members who ask for them**) and the
mail settings are set. The worker sends the emails.

Set these in `.env` (they reach the worker as environment variables):

| Variable | Meaning |
| --- | --- |
| `SM_SMTP_HOST` | the mail server, for example `smtp.example.com` |
| `SM_SMTP_PORT` | its port, normally `587` |
| `SM_SMTP_USER` | the login name |
| `SM_SMTP_PASSWORD` | the password |
| `SM_SMTP_FROM` | the sender address, for example `receipts@example.com` (required) |
| `SM_SMTP_STARTTLS` | `true` (the default): the connection is encrypted and the certificate checked |

- The password is set **only in the environment** (`.env`, readable by the administrator only).
  Never put it in a file that is shared or kept in version control, on a command line, in an
  email, or in the web settings. Example: `SM_SMTP_PASSWORD=<the password from your mail
  provider>`.
- With `SM_SMTP_STARTTLS=false` the mail is not encrypted, so the system **refuses to log in**:
  use that only for a relay on the shop's own network that needs no login (leave `SM_SMTP_USER`
  empty). Certificate checks are never switched off.
- After a change, restart the worker: `docker compose up -d worker`.
- If the mail server cannot be reached or refuses the login, administrators see a warning at the
  top of the back office until it works again. After a refused login nothing is lost: correct the
  settings and the waiting receipts go out.
- A message that cannot be sent is tried again after 1, 5, 30 and 120 minutes, then given up.
  Emails are in English.
- A receipt still waiting after **7 days** is deleted, not sent, so setting mail up later never
  sends old receipts. Sent emails are deleted after 30 days.

## 10. The money-owed report

Gift card and store credit balances are money the shop **owes** its customers, not sales. Open
**Money owed** (needs `reports.view`):

- **Owed now**: what gift cards and store credit notes hold right now, the total, and how many
  cards hold money. A blocked card still counts (the money is still owed); an expired one counts
  until the night job writes it off.
- **Movements in the period** (from and to business days; today by default), by kind:
  **Issued** (a new gift card's first load, a new credit note), **Loaded** (a top-up),
  **Redeemed** (paid for goods), **Refunded** (a refund back onto a card), **Expired**, and
  **Adjustments**. Over all time, issued + loaded + refunded + adjustments − redeemed − expired
  equals what is owed now.
- **Points outstanding**: members' points and what they are worth at the redemption rate.

Check it against the **Z report**: its section **Gift cards and store credit** shows the day's
loads, what cards and notes paid, and the credit issued; under **Sales**, **Goods sales** and
**Gift cards sold** are shown apart, so card loads are never counted as goods sold. The day's
"Loaded onto cards", plus "Refunded to cards", less "Paid by gift card", is the change in what is
owed on gift cards, apart from cards that expired and balances adjusted by hand.
