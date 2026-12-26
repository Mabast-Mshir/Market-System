# Stock, suppliers and deliveries

This guide is for the shop's managers and stock clerks. It covers suppliers, ordering, receiving
goods on a phone, expiry dates, waste, stock counts and what the average cost means.
For reduced-price stickers and store credit see
[Prices, promotions, members, gift cards and store credit](pricing-and-loyalty.md); for the till
see [Setting up a till](till-setup.md).

Words in **bold** are the words on the screen.

## Who can do what (default roles)

| | Stock clerk | Supervisor | Manager |
| --- | --- | --- | --- |
| See the stock and the expiry dates | yes | yes | yes |
| Receive a delivery for an order | yes | no | yes |
| Receive goods without an order | no | no | yes |
| Correct a finished delivery | no | no | yes |
| Count stock | yes | no | yes |
| Check a count and update the stock | no | no | yes |
| Record waste, throw away old goods | yes | no | yes |
| Make reduced stickers | yes | yes | yes |
| Suppliers, orders, the supply file, goods returned to suppliers | no | no | yes |
| See costs, average costs and stock values | no | no | yes |

A **cashier** does none of this. An **administrator** can do everything, and is the only one who
can change the settings and the roles.

Stock clerks never see what goods cost. While they count, they are not shown what the system
expects either: the **Stock** page says **Being counted** instead of a number. That way people
write down what they see, not what they think it should be. (The **Expiry dates** page does still
show how many are left with each date, because old food must be found.)

## 1. After upgrading to this version

1. **Close the tills first.** Every cashier closes the shift, then upgrade as described in
   [Installing the server](install.md#updating).
2. **Make a backup right after the upgrade**: `docker compose exec worker supermarket backup`.
   The weekly check of the backups cannot use a backup from before the upgrade. Without a new one
   it may report a failure once. That is a false alarm, and it goes away after the next backup and
   check.
3. Import large files when the shop is closed. The tills may have to wait while one is saved.

## 2. Getting started, in this order

The order matters. Do it once, before the first real delivery.

1. Create the suppliers (section 3).
2. Give each product its supplier, pack size and cost, by hand or with the supply file (section 4).
3. Mark what has a use-by date (section 5).
4. Try the shop's own phone and scanner (section 6).
5. Make the first count (section 7). Do the costs **before** this: the first count uses the
   preferred supplier's cost to give your stock a value.

## 3. Suppliers

Open **Suppliers** and choose **New supplier**. Fill in:

- **Code**: 1 to 20 letters, digits or dashes, for example `VALLEY`. The supply file uses it.
- **Name**, and if you like the contact person, phone, e-mail and address.
- **Lead time in days**: how many days a delivery takes after you order.

Press **Create supplier**. On the supplier's page, **Add a product** lists what you buy there:

- **Pieces in one pack** (or **Weight of one pack, in kg**).
- **Cost of one pack**: what you pay for the whole pack, not for one piece. Leave it empty if you
  do not know it.
- **Barcode on the case**: the barcode of the whole box. When it is scanned at a delivery, the
  system knows it is a full pack.
- **Preferred supplier for this product**: reorder suggestions go to the preferred supplier.

You can do the same from the product's page, under **Supply**, with **Add a supplier**.

### When to order more

On the product's page, under **Stock levels and expiry**, enter two numbers and press
**Save levels and expiry**:

- **Minimum level**: the stock you never want to go below.
- **Reorder level**: order more when the stock falls to this. It cannot be lower than the minimum.

## 4. The supply file: many products at once

Open **Supply file**.

1. Press **Export current data**. Use that file as your template: it has the right columns.
2. Fill it in with a spreadsheet program and save it as CSV.
3. Choose the file on the same page. It is checked first, and **What will change** shows the
   result. Nothing changes until you press **Import**.

| Column | What to enter |
| --- | --- |
| `sku` | the product's SKU; the product must exist |
| `supplier_code` | the supplier's code; the supplier must exist |
| `supplier_sku` | the supplier's own item code |
| `pack_size` | pieces in one pack, or **grams** for goods sold by weight (1 kg is 1000) |
| `pack_cost` | what one whole pack costs |
| `case_barcode` | the barcode on the box |
| `preferred` | `yes` or `no` |
| `min_level`, `reorder_level` | pieces or grams; give both |
| `track_expiry` | `yes`, `no`, or `inherit` (as its category) |

An empty cell changes nothing. A product with two suppliers has two rows. The export holds only
products that already have a supplier or stock levels, so add rows for the others.

## 5. Which products have a use-by date

If a product "tracks" expiry dates, the date is asked for when the goods arrive, and the product
appears on the **Expiry dates** page.

- For a whole category: open **Categories**, set **Track expiry dates** to **Yes** and press
  **Save**. This is the quick way, for example for dairy, meat and bread.
- For one product that is different: on its page, under **Stock levels and expiry**, choose
  **Yes** or **No** instead of **As its category**, and press **Save levels and expiry**.

Do this before the first delivery. Goods that came in without a date have no date in the system.

## 6. The phone and the Bluetooth scanner

Receiving and counting work on an ordinary phone, in its browser, with your normal back-office
user name and password. A scanner is much faster than typing.

1. Set the scanner to work as a **keyboard** (its manual may say "HID"), and pair it in the
   phone's Bluetooth settings.
2. Set the scanner to send **Enter** after each code. Its manual has a barcode for this, often
   called "suffix" or "terminator".
3. If the manual offers a sending speed, choose the fastest.

**Try it before the first real delivery**, with the phone and the scanner you will really use:

1. Open **Waste** in the menu and scan a product. Its name appears, with 1 piece. (For goods sold
   by weight the quantity stays empty.)
2. **Speed:** scan the same product ten times, as fast as you can. The number must go up to 10. If
   it is less, scans were lost.
3. Press **Do not record**. Nothing is stored.
4. Scan another product, press **Do not record**, and scan the next. Try a barcode on a case too:
   the number is then what one pack holds.
5. Do the same in the far corner of the stockroom.

If you scan another product before you press **Do not record**, the page says "… is waiting.
Finish … first." That is not a fault: on this page one product is finished before the next opens.

Managers can also try many different products in a row: open **Returned to suppliers**, press
**Return goods** and scan. Each product becomes a line. Then go **Back to the list** and choose
**Leave without saving**. Nothing is stored.

If a scan does nothing:

- Tap the box **Scan a barcode** first and scan again. If it works now, the scanner is
  sending too slowly, or the code is a special one (next point).
- Codes with **letters**, or with **fewer than 8 digits**, are read only while the cursor is in
  the box **Scan a barcode**. Tap the box, then scan.
- If the digits appear but nothing happens, **Enter** is missing. See step 2.

You can always type the code in the box, or press **Find by name**.

Some pages take no scans, for example **Expiry dates** and **Check the delivery**. They
say so.

## 7. The first count (opening stock)

Until you count, the system does not know what is on the shelves. Count the whole shop once,
with the shop closed.

1. A manager opens **Stock counts**, chooses **New count**, then **The whole shop**, and presses
   **Start counting**. Large shops can do **One category** at a time.
2. Count as in section 13. Several people can count together, each on their own phone.
3. The manager checks the result and presses **Update the stock**.

The stock now has a value, at the preferred supplier's cost. In the product's list of movements
(press its SKU on the **Stock** page) the first count is called **Opening balance**. If the shop
was already using the system and the product was sold before, it is called **Count correction**
instead. Both are right, and the cost is the same. If no cost is known, the stock has no value
until a delivery with a cost comes in.

Counting does not ask for dates. So goods you already had, of products that track expiry, are
listed on the expiry page under **No date known** (section 11). They disappear from there as they
are sold.

## 8. Ordering

### Reorder suggestions

**Reorder suggestions** lists what runs low, by supplier, and why: how much is left, what is on
order, and how fast it sells. It is worked out every night at 05:00. Press **Refresh** for the
situation now. **Refresh** also adds up the sales of days the nightly run missed, for example
because the server was off; the first time that can take some seconds.

If your business day ends later than 04:00, the day that just ended is not in the 05:00 list yet:
the sales it uses are one day older. Press **Refresh** one hour after the end of the day, or later,
to include it.

A product is suggested when what you have, plus what is on order, is at or below its reorder
level. The suggested amount covers the minimum level and the sales until the delivery comes, and
some days after it. It is always enough to bring you above the reorder level, in whole packs, so
that the same product is not suggested again until more of it is sold. An administrator sets these
days in **Checkout settings**, under **Stock and ordering**.

1. Change the packs, or untick what you do not want.
2. Press **Create order**. This makes a **draft**. It is not sent yet.

A product that says **Already on draft** is on an order that was never sent. Send that one. Drafts
do not count as "on order".

**Products without a supplier** at the end lists what runs low but has no preferred supplier.
Press **Set a supplier**.

You can also start with **New order** on the **Purchase orders** page.

### Sending the order

The system does not send orders by itself. Open the draft, check it, and press **Send…**:

1. **Print or save as PDF**, or **Copy as text** and paste it into a message to the supplier.
   Costs are not shown to the supplier, unless you tick **Show costs on the printed order**.
2. When the supplier has the order, press **Mark as sent**. If you ordered by phone, press
   **I already sent it another way**.

After that the order cannot be edited. Do mark it: until then the clerks cannot receive it, and the
products are suggested again.

If you do not want an order at all, open it and press **Cancel order**. If it was already sent, tell
the supplier too. A cancelled order cannot be opened again. Once something of an order has arrived
it can no longer be cancelled, only closed.

If the rest of an order will never come, press **Close the order**. It cannot be opened again.
**Copy to a new order** starts the next order from an old one.

## 9. Receiving a delivery on a phone

1. Open **Deliveries** and press **Receive a delivery**.
2. Press **Receive** beside the order. (Goods without an order: a manager chooses the supplier and
   presses **Receive without an order**.)
3. Scan a product, or tap it under **Still to come**.
4. Enter how many came, in **Packs** or **Pieces**. Count the **good ones only**.
5. For broken goods press **Some are damaged** and enter them there. They do not go into stock.
6. Enter the **Use-by date** if it is asked for: day, month, year, as on the pack. If the date is
   very close or very far away, the system asks you to look at the pack again. If it is right,
   press **Save with this date**. Goods past their date cannot go into stock; press
   **Record as damaged**.
7. Press **Save line** and scan the next product.

The same product again: **Add 1 pack** if the date is the same, **New line with another date** if
not.

When everything is in, press **Check and finish**. The page shows what is **Different from the
order**: what is short, extra or damaged. If it is right, press **Finish delivery**. Only now
do the goods go into stock.

If something is still missing, the order stays open, and you receive the rest when it comes.

Good to know:

- You can stop and go on later. Open **Deliveries** and press **Continue** beside the delivery.
- Two people can work on the same delivery. The second one also opens **Deliveries** and presses
  **Continue**. Do not start a second delivery for the same truck. If a colleague changed the line
  you are changing, the page says so: press **Compare** and choose.
- If you started a delivery by mistake, press **Cancel this delivery** at the bottom of the page.
  Nothing goes into stock. It cannot be opened again.
- A delivery can have at most 1,000 lines. Finish it and start another one.
- Finish **very large deliveries (hundreds of lines) at a quiet moment**. The tills may wait a few
  seconds.
- A manager can type a different pack cost on the line. That also becomes the supplier's cost for
  next time, if the pack size is the supplier's usual one.

### When the signal is weak

You can go on working. Each line says how it is:

- **Saved**: the server has it.
- **Saving…**: it is on its way.
- **Not saved yet**: there is no connection. The line is kept on this phone and sent by itself when
  the connection is back. **Try now** sends it at once.
- **Needs your attention**: the server did not accept it, and you have to decide. Tap it.

While anything is **not saved yet**:

- **Do not close the page, and do not sign out.** The lines are only on this phone, in this page.
  If the page is closed, or someone else signs in, they are lost. (Loading the page again is
  fine.)
- You cannot finish the delivery. Walk to where the signal is better first.

Without a connection, the phone still knows the products that were scanned on it in the last 8
hours, and marks them **From memory: no connection**. Other products have to wait. If a message
says that a scan was lost, scan it again.

## 10. A typing mistake in a delivery

**Before it is finished:** press **Change** on the line, or **Remove**.

**After it is finished,** only a manager can correct it. Open the delivery and press **Correct** on
the line. Enter what is right (**0** pieces if it never came), give a **Reason** and press
**Save the correction**. The stock, the order and the average cost follow. The old value stays
visible, with the name and the reason.

- **Correct a wrong cost soon.** The average cost is worked out again as if it had been
  typed right. But what was sold in between keeps the old cost in the records.
- **A correction cannot add a product.** If a product was forgotten, receive it as another
  delivery.
- **After correcting a use-by date, look for reduced stickers.** Stickers already on the packs
  still show the old date. Take them off by hand. If the stickers were made from the
  **Expiry dates** page, print new ones on the **Reduced stickers** page with **Print**: they
  carry the corrected date. If the corrected date has already passed, throw the goods away.
- If the product was **counted** after the delivery, the stock does not change, because the count
  already found what was really there. The page says **Stock unchanged: counted since in …**.

## 11. Every day: the expiry round

Do this each morning. The number beside **Expiry dates** in the menu shows how many batches need
a look: past their date, or close to it. (An administrator can choose how many days ahead it
warns, in **Checkout settings**.)

1. Open **Expiry dates**. It lists **Past its date**, **Today**, **Tomorrow**, **This week** and
   **Later**. **Print the list** gives you a paper to take along.
2. **Past its date**: take the goods off the shelf and press **Throw away**. Enter how many there
   really are.
3. **Today** and **Tomorrow**: press **Reduce** to make reduced stickers, and put them on the
   packs. The sticker shows the use-by date. Stickers cannot be made for goods past their date.

The system assumes that the oldest goods are sold first. So put new goods **behind** the old
ones on the shelf.

### When the number on the page is not what you find

Trust the shelf and the date on the pack.

**You find more** than the page says, for example 7 packs and the page says 5. The page takes at
most the 5.

1. Press **Throw away** and leave the number at 5.
2. Record the other 2 on the **Waste** page: scan the product, enter 2, choose **Expired**, and
   **Not sure** if it asks **Which date is on it?**. Customers had taken 2 newer packs and left
   these. The system had thought it was the other way round. Now it is right again.
3. If the page says that the stock shows less than you enter, press **Yes**. Then the extra packs
   were never in the system, and the stock is now too low. Count this product (section 13,
   **Only what I scan**) to put it right.

**You find fewer**, for example 3 packs and the page says 5.

1. Press **Throw away** and enter 3, the number you really have.
2. The other 2 stay on the page under **Past its date**. They are missing: stolen, thrown away
   without being recorded, or never delivered. Have a last look on the shelf and in the stockroom.
3. Count this product (section 13, **Only what I scan**), on the shelf and in the stockroom, all
   dates together. When the manager has updated the stock, what was missing is taken from the
   oldest date first, and the 2 are gone from the page.

Do count it. Without a count the 2 also go from the page with the next sales, because the system
sells the oldest date first, but the stock then stays 2 too high. If the count finds nothing
missing, the packs are there with another date, and the rest goes away as the product is sold.

### No date known

This group lists goods whose date the system does not know: customers brought them back, or they
are older stock from before you used dates. Nothing is wrong, but nobody else will warn you.

Go to the shelf and look at the dates on the packs. Throw away **only** what is past its date or
damaged. Leave the rest. Press **Throw away** and enter the number that you took off.

## 12. Waste

For anything broken, spoiled or past its date: open **Waste** and scan it.

1. Enter how many.
2. **What happened?** Choose **Damaged** or **Expired**.
3. If it asks **Which date is on it?**, choose the date on the pack, or **Not sure**.
4. For damaged goods choose a reason: **Broken**, **Leaking**, **Torn packaging**,
   **Not kept cold** or **Other**.
5. Press **Record**.

Record waste at once. Otherwise it shows up as missing at the next count.

### Sending goods back to the supplier

A manager opens **Returned to suppliers** and presses **Return goods**. Choose the supplier, scan
the goods, and enter the quantity and the reason. Press **Return to the supplier**. The goods leave
the stock. If they did not leave after all, open the return and press **Take the return back**.

## 13. Counting while the shop is open

You can count while the tills sell. The system knows what was sold after you counted, and does not
call that a difference. Two rules:

- Count when it is quiet.
- **Do not move goods between the stockroom and the shelf while you count.**

A small count each week, for example one category, is better than one big count a year. For
products whose stock is below zero, open **Stock**, tick **Negative only** and press
**Count these**.

### The clerk counts

1. Open **Stock counts** and press **Count** beside the count.
2. Choose where you are: **Shelf** or **Stockroom**. Change it when you walk to the other one.
3. Scan a product, enter how many are **here**, and press **Save**. Or tick **Count by scanning** and
   scan every piece: each scan adds one.
4. If the product was already counted here, choose **Add to …** (you found more) or **Replace …**
   (the first number was wrong).
5. If you scanned a product by mistake, use **Take out of this count**.
6. When everybody is done, press **I have finished counting**, then **Yes, finished**.

With a weak signal the same holds as for deliveries: do not close the page or sign out while
something is **Not saved yet**. An entry that waited for **more than 12 hours** is refused. Count
that product again.

### The manager checks

Press **Review** beside the count. For each product you see what was expected, what was counted
and the difference, with its value.

- Does a number look wrong? Tick **Count again** and press **Send … back to be counted again**.
- **Not counted** lists products that should be there, but that nobody counted. Their stock
  stays as it is. If they are really gone, press **Not found: set to zero**. Products listed under
  **Count by hand** are left out, for example because some arrived during the count.
- **Go on counting** opens the count again.

If all is right, press **Update the stock**. **This cannot be undone.** A few hundred corrections
take some seconds. A very large count takes longer: allow 5 minutes for 20,000 corrected products,
and up to 15 minutes for 50,000. The tills go on selling, and you may leave the page meanwhile: the
server finishes by itself. **Print the count** gives you a sheet to sign.

## 14. What the average cost is

You buy the same product at different prices. The **average cost** is what one piece of your
stock cost you on average. The **Stock** page shows it, with the value of the stock. Only managers
and administrators see it.

Example:

| What happens | Pieces in stock | Average cost | Value of the stock |
| --- | --- | --- | --- |
| You have 10 pieces that cost 1.00 each | 10 | 1.00 | 10.00 |
| 30 pieces arrive at 1.20 each | 40 | (10.00 + 36.00) ÷ 40 = **1.15** | 46.00 |
| You sell 20 | 20 | 1.15 | 23.00 |

- **Deliveries** change the average. Selling, waste and counting do not; a product that had no
  cost yet gets its first one from the first count.
- If a delivery has no cost, the average stays as it was. If the stock was at zero or below, the
  average becomes the cost of the new delivery.
- A wrong cost on a delivery makes the average wrong. That is why you should correct it soon
  (section 10).

## 15. When a customer brings something back

At the till press **F9**, enter the **Receipt code** and press **Find sale**. Each refund by a
cashier needs a supervisor's approval, and one above the shop's refund limit needs a manager's.

- **The money goes back the way the customer paid.** The till has already chosen that way, and
  shows how much each way can take. Money from a gift card goes
  back to that card; store credit comes back as a new store credit note.
- **Cash for something paid by gift card, store credit or points** is only given if a supervisor
  agrees. The approval then asks for **Refund gift cards, store credit or points in cash or to a
  bank card**, which supervisors and managers have by default.
- Choose **Back to stock** only if it can be sold again. Otherwise choose **Waste**.

More about refunds to gift cards and store credit is in section 8 of
[the pricing guide](pricing-and-loyalty.md).

Goods that go back to stock have no known date. If the product tracks expiry, look at the date
before you put it on the shelf (section 11, **No date known**).
