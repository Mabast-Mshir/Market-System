# Setting up a till

This guide sets up one till computer and describes the daily routine. Do it once per till.
If the system is ever down, use [Selling on paper when the system is down](manual-sale-procedure.md)
and type the slips in afterwards on the **Manual sales** page.
Receiving goods and counting stock on a phone are in
[Stock, suppliers and deliveries](stock-and-suppliers.md).

You need a manager or administrator account. The till computer needs a keyboard, a barcode
scanner, an 80 mm receipt printer and (if the shop sells loose goods) a label scale.

## 1. Create the till and register the browser

1. Sign in to the back office on the till computer, with the browser that will run the till.
2. Open **Tills** (needs the `tills.manage` permission). Create a till with **New till**: a code of
   up to 8 capital letters or digits (for example `T1`) and a name.
3. In the till's row choose **Use this computer as till T1**, read the warning and confirm with
   **Register this computer**. The browser now holds the till's device cookie. Any computer
   registered earlier for the same till stops working, so only do this on the computer that
   will run the till.
4. Open `/till` on this computer. Selling, shifts, drawer entries, returns and no-sale only work
   there, never from the back office.

Register again after clearing the browser's cookies or switching to another browser. A till
can be deactivated from the same page.

## 2. Kiosk mode with silent printing

Run Chrome or Edge in kiosk mode, and let it print without a dialog:

```text
chrome --kiosk --kiosk-printing https://<your-server>/till
msedge --kiosk --kiosk-printing https://<your-server>/till
```

The till needs **Chrome or Edge 105 or later** (its print styles use the CSS `:has()`
selector). An older browser prints the whole page instead of the receipt.

Use the same address you use for the back office. Put the command in a shortcut in the
operating system's startup folder so that it starts with the computer. Without
`--kiosk-printing` the browser shows its print dialog for every receipt.

## 3. The receipt printer

1. Install the printer's driver and make the 80 mm printer the computer's **default printer**.
2. In the driver's printing preferences set the paper to 80 mm roll and every **margin to zero**.
   The receipt page sets its own size and no margin: 80 mm wide and 297 mm long, the roll size
   most drivers offer (for example "Roll Paper 80 x 297 mm"). The shift slip and the 80 mm Z
   report use the same size. Switch on the driver's **paper reduction** (blank bottom margin
   reduction) so that a short receipt does not feed the rest of the 297 mm.
3. In the driver, switch on **open cash drawer** (often "Drawer kick" or "Open drawer on print
   job", before or after the print). The system does not send a drawer command itself: the
   drawer opens when the printer driver does it for a print job. A cash sale prints a receipt,
   so it opens the drawer. The **No sale** key (F11) also prints a "NO SALE" slip so that the
   drawer opens and the action is recorded.

Print a test sale and check that the receipt is complete and the drawer opens.

A long receipt (about 50 lines or more) does not fit on one 297 mm page and runs onto a second.
A line or a total row is never cut in two, but the driver decides what happens between the
pages: some feed and cut the paper there. Print a test sale of 60 lines; if the driver cuts
between the pages, switch off its **cut per page** option (keep **cut at end of job**).

## 4. The barcode scanner

Set the scanner to send **Enter** after each code (a "suffix" or "terminator" setting, usually
set by scanning a barcode in the scanner's manual). The till keeps keyboard focus on its scan
field and treats Enter as the end of a code. Scan a product to test it.

## 5. The label scale

A scale that prints price or weight labels makes barcodes of 13 digits: a prefix, an item
code, a weight or price, and a check digit. Set up the same layout in two places.

1. On the scale: choose the label format. Note the layout, for example `21IIIIIVVVVVC`.
2. In the back office, open **Checkout settings**, section **Scale labels**, and add a
   layout. The pattern is 13 characters: a prefix of 20 to 29, then `I` for each digit of the
   item code, `V` for each digit of the value, `X` for digits to ignore, and a final `C` for
   the check digit. Choose what the value means: **Weight (grams)** or **Price (minor
   units)**, and the scale (a whole number).
3. Check it: type a **Sample barcode** printed by the scale. The page shows the item code and
   the value it reads, or says that the prefix does not match or the check digit is wrong.
   Save only when the sample reads correctly.
4. The item code in the label must match the product's code in the catalogue. Scan a label at the
   till to test it.

## 6. Other checkout settings

On **Checkout settings** (needs `settings.manage`), also check:

- **Payment methods** (tenders): the code, the kind, an English and an Arabic label, and
  whether it needs a reference. The kinds are:
  - **Cash**: counted in the drawer.
  - **Recorded**: for example the card terminal. Cards are *recorded* only: type the slip's
    approval reference, never a card number. The system refuses anything that looks like one.
  - **Gift card**: the cashier scans the gift card and sees its balance before adding the payment.
  - **Store credit**: the cashier scans a store credit note. Needed also to refund a return as
    store credit.
  - **Points**: a member pays with loyalty points (loyalty must be switched on).

  Gift card, store credit and points pay for goods only, never for a gift card load. Their
  codes are fixed (`gift_card`, `store_credit`, `points`). See
  [Prices, promotions, members, gift cards and store credit](pricing-and-loyalty.md) for their
  settings.
- **Denominations**: the notes and coins offered when a shift opens and closes. Counting by
  denomination is optional: a shift can also be opened or closed by typing the total counted.
- **Cash rounding**, **tax rounding**, **refund limit**, **price override limit**, **idle lock**
  (minutes before the till locks and asks for the PIN again), **blind close**, and the
  **receipt header** printed on every receipt.
- **The refund limit is empty (no limit) until you set one.** With no limit any supervisor who
  may approve refunds can approve one of any amount. Set a limit so that a larger refund needs
  someone with **Large refunds** (`refunds.large`, a manager by default).

## 7. The till keys

| Key | Action |
| --- | --- |
| F1 | **Gift card**: sell or top up a gift card |
| F2 | **Search** for a product by name |
| F3 | **Quantity** of the selected line |
| F4 | **Void line** |
| F5 | **Customer**: find a member, or sign up a new one |
| F6 | **Price override** |
| F7 | **Suspend** the basket |
| F8 | **Resume** a suspended basket |
| F9 | **Returns** |
| F10 | **Cash movement** (paid in, paid out, pickup) |
| F11 | **No sale** |
| F12 | **Pay** |
| Esc | Close the open window |

Each key also has a button on the screen. The browser's own use of these keys (F5 reloads the
page, F11 goes full screen, F1 opens help) is switched off on the till.

Besides product barcodes and scale labels, the scan box takes a **reduced-price sticker** (it
sells at the sticker's price, once) and a **member card** (it attaches the member). A gift card
or store credit note scanned there is not sold: the till says to use **Gift card** (F1) to load
it or **Pay** (F12) to pay with it.

## 8. Staff PINs

Cashiers sign in at the till with their username and a PIN. In **Users**, choose **Set PIN**
for the user and enter 4 to 8 digits. A supervisor's PIN is also what approves an action the
cashier may not do alone. A wrong PIN counts towards the lockout, like a wrong password.

## 9. The daily routine

1. **Open the shifts.** Each cashier signs in at the till, chooses **Open shift** and counts the
   drawer. The count is the opening float.
2. **Sell.** The business day follows the store's time zone and day cut-off, not the calendar.
3. **Take pickups.** When the drawer holds too much cash, record a **Pickup** with the cash
   movement key (F10): amount and reason. Paid in and paid out are recorded the same way.
4. **Close with a count.** At the end of the shift choose **Close shift**, count the drawer
   (by denomination, or type the total) and confirm. The shift result shows expected, counted
   and variance. Print the slip.
   - If a cashier left without closing, their shift blocks the till. A supervisor (needs
     `shifts.force_close`) opens **Open shifts** in the back office, counts the drawer, and
     chooses **Force close** with the counted total and a reason. The count is blind: the
     expected cash and the variance appear only after the close. The close is refused while the
     till has a sale in progress or a basket the cashier suspended; finish or void it first.
   - **Reprinting a receipt opens the drawer**, so it is treated like **No sale**: the first
     print of a sale is the original; every later print is a COPY and needs a supervisor's
     approval (unless the cashier may open the drawer without a sale). No-sales and reprints
     are both counted under **Drawer openings** on the Z report. If a no-sale's answer was lost
     and the till sends it again, the slip prints again: that second opening is logged and
     counted too.
   - **If the till says it does not know whether something went through** (a paid-out, pickup,
     no-sale or refund whose answer was lost), press **Retry**. The till remembers that request
     even if someone signs out or switches cashier, so entering the same thing again later
     cannot record it twice.
5. **Print the Z report.** In the back office open **Z report** (needs `reports.view`), pick
   the business day and a till, or **Whole store**, and choose **Print A4** or **Print 80 mm**.
   Check the warnings at the top: a shift still open, or a shift that ran past the end of its
   business day. Cash and shifts follow the day the shift opened; sales, refunds and tenders follow
   the day of each sale, so the two can differ for such a shift.
6. **Type in paper slips**, if any, on **Manual sales** (needs `sales.manual_entry`). Enter the
   time the sale happened (in the store's time), the lines, the payment and a note that
   says why. It must be within the last 14 days. Each slip gets a code starting with `M-`;
   write it on the slip. If the server does not answer, the sale may or may not be recorded:
   the form locks and offers only **Retry**, which sends the same request again. The server
   recognises it, so the sale is recorded once. Do not re-type the slip.
