# Selling on paper when the system is down

Print this page and keep it by the till. It is for a cashier or a shift lead when the tills
cannot sell: a power cut, a broken network, a broken server. Selling must not stop, and
nothing may be lost. Write every sale on a paper slip, then type the slips into the system
afterwards.

## When to use it

Use paper slips only when you **cannot** sell on the till. Try these first:

1. Check that the till and the screen have power and the network cable is in.
2. Sign out and sign in again. Wait one minute.
3. Try the spare machine (see below).

If the till still will not sell, tell the shift lead and start writing slips. Write the time
the problem began on the first slip. When the system works again, go back to the till and
stop using slips.

## The paper slip

Use one line per item, and one slip per customer. Each slip has these columns:

| Column | What to write |
| --- | --- |
| Time | The time of the sale, for example 14:35 |
| Items | What was sold: the name, or the code on the shelf |
| Quantity | How many pieces, or the weight |
| Price | The price per piece or per kilo, and the line total |
| Payment method | Cash, card, or both (and how much of each) |
| Card approval code | The short **approval code** from the card machine slip, for card payments only |
| Cashier | Your name |

Number the slips in order (1, 2, 3 ...) and never throw one away, even a wrong one: cross it
out and write "void".

**Never write the card number on a slip. Write only the approval code.** The card number must
not appear on paper, in the system or in any note. The system refuses a note that contains
one, and the slip would be a risk in a drawer.

## Keeping the cash separate

- Put the cash from paper sales in an **envelope**, not in the drawer. Write the date and the
  range of slip numbers on the envelope.
- Give change from a separate float, not from the cash of the system sales.
- At the end of the outage the shift lead counts the envelope with a second person, and both
  sign the envelope and the slips.
- Keep the card machine slips with the paper slips, clipped together by slip number.

## Entering the slips afterwards

When the system is back, a manager enters the slips on the back-office screen **Manual sales**
(the permission is "Enter manual sales").

- Enter the slips **within 14 days**. The system refuses a sale older than that, and a sale
  in the future.
- For each slip enter the real **time** it was sold, the items, quantities and prices as
  written, the payment method and the card approval code.
- In the **note**, write the slip number and who wrote it, for example "Slip 17, Amal". The
  note is required. It is how someone finds the paper slip later. No card number, ever.
- The system uses the tax rate that was in force at the time of the sale, and puts the sale
  on the right business day for the Z report.
- Each sale gets a number starting with **M-** (M-000001, M-000002 ...). **Write that number
  on the slip as soon as you have entered it.** Never enter a slip that already has an M-
  number: the system cannot tell that a slip was typed in twice, and it would count the sale
  twice.
- If a slip was wrong, do not enter it again: ask the shift lead to handle it as a return.
- If the note holds more than one number (slip number, approval code), separate them with
  commas or words, for example "Slip 17, approval 481516, Amal". Digits run together or
  split only by spaces can look like a card number, and the system will refuse the note.

Check the envelope like this: **the cash in the envelope should equal the separate float plus
the totals of the cash slips.** Do not compare it to the "manual" line of the Z report: that
line is the total of all payment methods (cash and card), so it does not show manual cash.

## UPS and spare machine

- Put the **server, the router and the main till on a UPS** (a battery box). A UPS gives you
  ten minutes or more to finish the sale, close the shift and shut down cleanly. Test it
  every month by unplugging it from the wall for a moment.
- Keep a **spare machine** (a laptop with a charged battery) with the browser already open
  on the till address and, if you have one, a mobile hotspot. It works only if it was
  **registered as a till in advance**: a manager does this on the Tills screen. A spare machine
  lets you keep selling on the system when only one till is broken, so paper slips are only
  for a full outage.
- Keep a **pen, a pad of numbered slips and a few envelopes** in the drawer at all times.
- If the whole shop loses power and the server does not start again, do not try to fix it
  alone: keep selling on paper and follow [backups and restore](backup-and-restore.md).
