// Phase 3 acceptance (pricing): one shop day with promotions, a scheduled price list, shelf labels,
// a reduced sticker, a member earning points, a gift card and a store credit note, reconciled in
// the Z report and the money-owed report. Runs against the real API and a fresh database
// (USD, exponent 2, UTC, prices include 15% tax) started by scripts/e2e.sh, which passes the
// throwaway passwords and PINs in E2E_P3_* environment variables. No route is mocked.
//
// Printing: window.print is replaced (addInitScript) by a recorder that keeps what was about to
// print (the body class and the print root's markup), and the print state stays on the page as it
// would while a real print dialog is open. Some printouts are then rendered by real Chromium to
// PDF and their page width and text are checked. The codes the shop hands out (the sticker and
// the store credit note) are read from what was printed, as the cashier reads them off paper.
import { expect, test, type Browser, type BrowserContext, type Locator, type Page } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { MM_PT, readPdf } from "./pdf";

const fixture = (name: string) => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url));

function secret(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set; run this spec through scripts/e2e.sh`);
  return value;
}

// ---- the catalogue (fixtures/pricing-products.csv) -------------------------------------------
const JUICE = { sku: "JUI-1L", name: "Orange juice 1 L", ean13: "6263000000010", price: 200 };
const COFFEE = { sku: "COF-500", name: "Ground coffee 500 g", ean13: "6263000000027", price: 1200, tomorrow: 1000 };
const CHEDDAR = { sku: "CHD-200", name: "Cheddar 200 g", ean13: "6263000000034", price: 400, reduced: 250 };
const BREAD = { sku: "BRD-W", name: "White bread", ean13: "6263000000041", price: 150 };
const SOAP = { sku: "SOAP-H", name: "Hand soap", ean13: "6263000000058", price: 300 };

const MULTI_BUY = "Juice 3 for 5";
const THRESHOLD = "Spend 20 get 2 off";
const MEMBER = { name: "Sara Member", phone: "0770 123 4567", card: "MEM100001" };
const GIFT_CODES = ["GIFTA0001", "GIFTA0002"];

// ---- what the day must add up to (exponent 2, cash rounding 0.01, 15% tax included) ----------
// Preview: 3 juice (6.00 → 5.00) + 2 coffee (24.00) = 29.00, spend 20 → −2.00: 27.00, saving 3.00.
// Sale 1: the reduced cheddar, 2.50 cash.
// Sale 2 (member): the same basket as the preview, 27.00; 30.00 cash, change 3.00; 27 points.
// Sale 3: a 50.00 gift card load, cash. Sale 4: coffee + 2 bread = 15.00: gift card 10.00, cash 5.00.
// Return: a hand soap without a receipt, 3.00 as store credit. Sale 5: 3 bread = 4.50: the credit
// note 3.00, cash 1.50. Sale 6: 3 juice, the multi-buy ended while the basket was open: 6.00 cash.
const SALES = { s1: 250, s2: 2700, s3: 5000, s4: 1500, s5: 450, s6: 600 };
const SAVINGS = { multiBuy: 100, threshold: 200 };
const POINTS = 27;
const GIFT_PAID = 1000;
const CREDIT = 300;
const CASH_IN = SALES.s1 + SALES.s2 + SALES.s3 + (SALES.s4 - GIFT_PAID) + (SALES.s5 - CREDIT) + SALES.s6;

/** "$27.00" -> 2700, "-$2.00" -> -200 (exponent 2). */
function cents(text: string): number {
  const m = /(-)?[^\d-]*([\d,]+)(?:\.(\d{2}))?/.exec(text.replace(/\u2212/g, "-"));
  if (!m) throw new Error(`no amount in ${JSON.stringify(text)}`);
  return (m[1] ? -1 : 1) * (Number(m[2].replace(/,/g, "")) * 100 + Number(m[3] ?? 0));
}
const usd = (minor: number) => `$${(minor / 100).toFixed(2)}`;

/** The business day the next shelf-label "opening" starts (UTC store, cut-off 04:00). */
function nextBusinessDate(now = new Date()): string {
  const day = new Date(now);
  if (now.getUTCHours() >= 4) day.setUTCDate(day.getUTCDate() + 1);
  return day.toISOString().slice(0, 10);
}
/** A store-time (UTC) datetime-local value some days from now. */
function inDays(days: number): string {
  return new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 16);
}

// The browsers: the administrator, the manager's back office and one registered till.
let admin: Page;
let office: Page;
let till: Page;
const contexts: BrowserContext[] = [];

async function newPage(browser: Browser): Promise<Page> {
  const context = await browser.newContext();
  contexts.push(context);
  await context.addInitScript(() => {
    // Keep what each print would have printed; leave the print state as a print dialog would.
    const w = window as unknown as { __prints: { classes: string; html: string; text: string }[] };
    w.__prints = [];
    window.print = () => {
      const root = document.querySelector('body > [id$="-print-root"]');
      w.__prints.push({ classes: document.body.className, html: root?.innerHTML ?? "", text: root?.textContent ?? "" });
    };
  });
  const page = await context.newPage();
  page.on("dialog", (d) => void d.accept()); // alert/confirm/beforeunload never block the run
  return page;
}

type Print = { classes: string; html: string; text: string };
const prints = (page: Page) => page.evaluate(() => (window as unknown as { __prints: Print[] }).__prints);
const printed = new Map<Page, number>();
/** The next print on this page (each call expects exactly one more). */
async function nextPrint(page: Page): Promise<Print> {
  const n = (printed.get(page) ?? 0) + 1;
  printed.set(page, n);
  await expect.poll(async () => (await prints(page)).length).toBe(n);
  return (await prints(page))[n - 1];
}
/** What a real browser does once its print dialog closes. */
const afterPrint = (page: Page) => page.evaluate(() => window.dispatchEvent(new Event("afterprint")));

/** Renders what is being printed to PDF with real Chromium: the page width (±1 pt) and its text. */
async function checkPrint(page: Page, mode: string, opts: { widthPt: number; texts: string[] }) {
  await page.emulateMedia({ media: "print" });
  try {
    const raw = await page.pdf({ preferCSSPageSize: true, printBackground: true });
    await test.info().attach(`${mode}.pdf`, { body: raw, contentType: "application/pdf" });
    const pdf = readPdf(raw);
    const flat = pdf.text.replace(/\s+/g, "");
    const first = pdf.pages[0];
    console.log(`print check ${mode}: ${pdf.pages.length} page(s), ${first?.widthPt.toFixed(2)} × ${first?.heightPt.toFixed(2)} pt`);
    expect(pdf.pages.length, `${mode}: pages`).toBeGreaterThan(0);
    expect(Math.abs(first.widthPt - opts.widthPt), `${mode}: page width ${first.widthPt} pt, wanted ${opts.widthPt}`).toBeLessThan(1);
    for (const t of opts.texts) expect(flat, `${mode}: "${t}" printed`).toContain(t.replace(/\s+/g, ""));
  } finally {
    await page.emulateMedia({ media: null });
  }
}
const A4_PT = 210 * MM_PT;
const STICKER_PT = 58 * MM_PT;
const SLIP_PT = 80 * MM_PT;

// ---- back office helpers --------------------------------------------------------------------
async function login(page: Page, username: string, password: string) {
  await page.goto("/");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
}
const nav = (page: Page, name: string) =>
  page.getByRole("navigation", { name: "Main" }).getByRole("link", { name, exact: true });

/** Picks a product in a ProductPicker by typing part of its name. */
async function pick(scope: Page | Locator, label: string, search: string, product: { name: string }) {
  await scope.getByLabel(label, { exact: true }).fill(search);
  await scope.getByRole("button", { name: new RegExp(product.name) }).click();
}

// ---- till helpers ---------------------------------------------------------------------------
/**
 * Scans one code and waits until the till has applied it. The till ignores the same code again
 * within 50 ms (a scanner's double read), so a repeated code waits that long, as a cashier would.
 */
const lastScan = new Map<string, number>();
async function scan(page: Page, code: string) {
  const gap = 80 - (Date.now() - (lastScan.get(code) ?? 0));
  if (gap > 0) await page.waitForTimeout(gap);
  const box = page.getByLabel("Scan a barcode");
  await box.fill(code);
  await box.press("Enter");
  lastScan.set(code, Date.now());
  await expect(box).toHaveValue(""); // taken: the next code cannot land in the old one
  // Applied, or refused with a prompt (which holds the queue until it is closed).
  await expect
    .poll(async () => (await page.locator("#sell-pending").count()) === 0 || (await page.getByRole("dialog").count()) > 0)
    .toBe(true);
}
const basket = (page: Page) => page.getByRole("table", { name: "Basket" });
const line = (page: Page, name: string) => basket(page).getByRole("row").filter({ hasText: name });
const basketTotal = (page: Page) => page.getByRole("group", { name: "Total" });

async function approve(page: Page) {
  const dialog = page.getByRole("dialog", { name: "Supervisor approval" });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("Supervisor username").fill("sup");
  await dialog.getByLabel("PIN", { exact: true }).fill(secret("E2E_P3_PIN_SUP"));
  await dialog.getByRole("button", { name: "Approve" }).click();
  await expect(dialog).toHaveCount(0);
}

const payDialog = (page: Page) => page.getByRole("dialog", { name: "Payment" });
async function openPay(page: Page): Promise<Locator> {
  await page.keyboard.press("F12");
  const dialog = payDialog(page);
  await expect(dialog).toBeVisible();
  return dialog;
}
/** Adds a cash or recorded payment in the open payment dialog. */
async function addPayment(dialog: Locator, method: string, minor: number) {
  await dialog.getByRole("group", { name: "Payment method" }).getByRole("button", { name: method, exact: true }).click();
  await dialog.getByLabel("Amount", { exact: true }).fill((minor / 100).toFixed(2));
  await dialog.getByRole("button", { name: "Add payment" }).click();
}
/** Adds a gift card or store credit payment: the code is checked, the balance shown, then the amount. */
async function addCardPayment(dialog: Locator, method: string, code: string, minor: number, balance: number) {
  await dialog.getByRole("group", { name: "Payment method" }).getByRole("button", { name: method, exact: true }).click();
  await dialog.getByLabel("Card code", { exact: true }).fill(code);
  await dialog.getByRole("button", { name: "Check card" }).click();
  const summary = dialog.locator(".card-summary");
  await expect(summary).toContainText(usd(balance));
  await expect(summary).not.toContainText(code); // only the masked code is shown
  await dialog.getByLabel("Amount", { exact: true }).fill((minor / 100).toFixed(2));
  await dialog.getByRole("button", { name: "Add payment" }).click();
}
/** Completes the sale; returns the change shown. */
async function complete(dialog: Locator): Promise<number> {
  await dialog.getByRole("button", { name: "Complete sale" }).click();
  await expect(dialog.getByRole("status")).toHaveText("Sale complete");
  return cents(await dialog.getByTestId("pay-change").innerText());
}
async function closeDone(page: Page, title: string) {
  const dialog = page.getByRole("dialog", { name: title });
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(dialog).toHaveCount(0);
}
/** Pays with cash only; returns the printed receipt (its print closed). */
async function payCash(page: Page, tendered: number, change: number): Promise<Print> {
  const dialog = await openPay(page);
  await addPayment(dialog, "Cash", tendered);
  expect(await complete(dialog)).toBe(change);
  const receipt = await nextPrint(page);
  expect(receipt.classes).toContain("printing-receipt");
  await afterPrint(page);
  await closeDone(page, "Payment");
  await expect(basketTotal(page)).toContainText("$0.00");
  return receipt;
}

// ---- report helpers -------------------------------------------------------------------------
const zSection = (page: Page, heading: string) => page.getByRole("region", { name: heading, exact: true });
async function zRow(section: Locator, label: string): Promise<number> {
  const row = section.getByRole("row").filter({ has: section.page().getByRole("rowheader", { name: label, exact: true }) });
  return cents(await row.getByRole("cell").last().innerText());
}
async function count(section: Locator, label: string): Promise<number> {
  const row = section.getByRole("row").filter({ has: section.page().getByRole("rowheader", { name: label, exact: true }) });
  return Number((await row.getByRole("cell").last().innerText()).trim());
}
async function zTender(page: Page, method: string) {
  const row = zSection(page, "Tenders").getByRole("row").filter({ has: page.getByRole("cell", { name: method, exact: true }) });
  if ((await row.count()) === 0) return { sales: 0, refunds: 0, net: 0 };
  const cells = row.getByRole("cell");
  return { sales: cents(await cells.nth(1).innerText()), refunds: cents(await cells.nth(2).innerText()), net: cents(await cells.nth(3).innerText()) };
}

// The steps build on each other: one trading day, in order.
test.describe.configure({ mode: "serial" });

test.beforeAll(async ({ browser }) => {
  admin = await newPage(browser);
  office = await newPage(browser);
  till = await newPage(browser);
});
test.afterAll(async () => {
  for (const c of contexts) await c.close();
});

test("0. admin imports the catalogue, sets up till T01, the PINs and the pricing settings; the cashier opens a shift", async () => {
  test.setTimeout(120_000);
  const password = secret("E2E_P3_ADMIN_PASSWORD");
  await login(admin, "admin", password);
  await nav(admin, "Import").click();
  await admin.getByLabel("CSV file").setInputFiles(fixture("pricing-products.csv"));
  await expect(admin.getByText("The file is valid and ready to import.")).toBeVisible();
  await admin.getByRole("button", { name: "Import", exact: true }).click();
  await expect(admin.getByRole("heading", { name: "Import complete" })).toBeVisible();

  await nav(admin, "Tills").click();
  await admin.getByRole("button", { name: "New till" }).click();
  const newTill = admin.getByRole("form", { name: "New till" });
  await newTill.getByLabel("Code").fill("T01");
  await newTill.getByLabel("Name").fill("Front till");
  await newTill.getByRole("button", { name: "Create till" }).click();
  await expect(admin.getByRole("row", { name: /T01/ })).toBeVisible();

  await nav(admin, "Users").click();
  for (const [username, pin] of [["cashier", "E2E_P3_PIN_CASHIER"], ["sup", "E2E_P3_PIN_SUP"]]) {
    await admin.getByRole("button", { name: `Set PIN for ${username}` }).click();
    const dialog = admin.getByRole("dialog", { name: `Set PIN for ${username}` });
    await dialog.getByLabel("PIN").fill(secret(pin));
    await dialog.getByRole("button", { name: "Save PIN" }).click();
    await expect(admin.getByRole("status").filter({ hasText: `PIN saved for ${username}` })).toBeVisible();
  }

  // Checkout settings: a gift card and a store credit tender, loyalty on (1 point per 1.00).
  await nav(admin, "Checkout settings").click();
  const form = admin.getByRole("form", { name: "Checkout settings" });
  await form.getByLabel("Idle lock (minutes)").fill("60");
  await form.getByLabel("Legal name").fill("Main Store LLC");
  for (const [n, kind, en, ar] of [[3, "Gift card", "Gift card", "بطاقة هدية"], [4, "Store credit", "Store credit", "رصيد المتجر"]] as const) {
    await form.getByRole("button", { name: "Add tender" }).click();
    await form.getByLabel(`Tender kind ${n}`, { exact: true }).selectOption({ label: kind });
    await form.getByLabel(`Tender label (English) ${n}`, { exact: true }).fill(en);
    await form.getByLabel(`Tender label (Arabic) ${n}`, { exact: true }).fill(ar);
  }
  await form.getByLabel("Loyalty points").check();
  await expect(form.getByLabel("Refunds to store credit")).toHaveValue("no_receipt");
  await form.getByRole("button", { name: "Save settings" }).click();
  await expect(form.getByRole("status")).toHaveText("Settings saved");

  // The till browser: the administrator registers it, then the cashier signs in with a PIN.
  await login(till, "admin", password);
  await nav(till, "Tills").click();
  await till.getByRole("button", { name: "Use this computer as till T01" }).click();
  await till.getByRole("dialog", { name: "Use this computer as till T01?" }).getByRole("button", { name: "Register this computer" }).click();
  await expect(till.getByRole("status").filter({ hasText: "This browser is now till T01" })).toBeVisible();
  await till.goto("/till");
  await expect(till.getByRole("heading", { name: "Till sign-in" })).toBeVisible();
  await till.getByLabel("Username").fill("cashier");
  await till.getByLabel("PIN", { exact: true }).fill(secret("E2E_P3_PIN_CASHIER"));
  await till.getByRole("button", { name: "Sign in" }).click();
  await expect(till.getByRole("heading", { name: "Open shift" })).toBeVisible();
  await till.getByLabel("Opening float").fill("100.00");
  await till.getByRole("button", { name: "Open shift" }).click();
  await expect(till.getByText(/Opening float \$100\.00/)).toBeVisible();

  await login(office, "manager", secret("E2E_P3_MANAGER_PASSWORD"));
});

test('1. the manager creates "3 for 5.00" on juice and "spend 20 get 2 off", and previews them', async () => {
  await nav(office, "Promotions").click();
  await office.getByRole("link", { name: "New promotion" }).click();
  await office.getByLabel("Name (en)").fill(MULTI_BUY);
  await office.getByLabel("Kind").selectOption({ label: "X for a price" });
  await office.getByLabel("Quantity (X)").fill("3");
  await office.getByLabel("Price", { exact: true }).fill("5.00");
  await pick(office, "Add a product", "orange", JUICE);
  await expect(office.getByRole("list").filter({ hasText: JUICE.name }).first()).toBeVisible();
  await office.getByLabel("Ends", { exact: true }).fill(inDays(7));
  await office.getByRole("button", { name: "Create promotion" }).click();
  await expect(office.getByRole("heading", { name: "Promotion", exact: true })).toBeVisible();
  await expect(office.getByText("Active", { exact: true })).toBeVisible();
  await expect(office.getByText("3 for $5.00")).toBeVisible();

  await nav(office, "Promotions").click();
  await office.getByRole("link", { name: "New promotion" }).click();
  await office.getByLabel("Name (en)").fill(THRESHOLD);
  await office.getByLabel("Kind").selectOption({ label: "Spend threshold" });
  await office.getByLabel("Minimum spend").fill("20.00");
  await office.getByLabel("Amount off").fill("2.00");
  await office.getByLabel("Ends", { exact: true }).fill(inDays(7));
  await office.getByRole("button", { name: "Create promotion" }).click();
  await expect(office.getByText("Spend $20.00, get $2.00 off")).toBeVisible();

  // The preview prices a trial basket with the saved promotions; nothing is written.
  const preview = office.getByRole("region", { name: "Try a basket" });
  await pick(preview, "Add a product to the preview", "orange", JUICE);
  await pick(preview, "Add a product to the preview", "coffee", COFFEE);
  await preview.getByLabel(`Quantity of ${JUICE.name}`).fill("3");
  await preview.getByLabel(`Quantity of ${COFFEE.name}`).fill("2");
  await preview.getByRole("button", { name: "Calculate" }).click();
  await expect(preview.getByText(`${MULTI_BUY}: ${usd(SAVINGS.multiBuy)}`)).toBeVisible();
  await expect(preview.getByText(`${THRESHOLD}: ${usd(SAVINGS.threshold)}`)).toBeVisible();
  const figure = async (label: string) => cents(await preview.locator(`dl.counts div:has(> dt:text-is("${label}")) > dd`).innerText());
  expect(await figure("Before promotions")).toBe(3 * JUICE.price + 2 * COFFEE.price);
  expect(await figure("You save")).toBe(SAVINGS.multiBuy + SAVINGS.threshold);
  expect(await figure("Total")).toBe(SALES.s2);

  await nav(office, "Promotions").click();
  for (const name of [MULTI_BUY, THRESHOLD]) {
    await expect(office.getByRole("row").filter({ hasText: name })).toContainText("Active");
  }
});

test("2. a price list schedules coffee for tomorrow; the shelf labels page lists it out of date; the label is printed and marked", async () => {
  const from = nextBusinessDate();
  await nav(office, "Price lists").click();
  await office.getByLabel("CSV file").setInputFiles({
    name: "coffee-price.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(`sku,price,effective_from,effective_to\n${COFFEE.sku},${(COFFEE.tomorrow / 100).toFixed(2)},${from},\n`),
  });
  const change = office.getByRole("row").filter({ hasText: COFFEE.sku });
  await expect(change).toContainText(usd(COFFEE.price));
  await expect(change).toContainText(usd(COFFEE.tomorrow));
  await office.getByRole("button", { name: "Schedule 1 price change" }).click();
  await expect(office.getByRole("status").filter({ hasText: "Scheduled 1 price change." })).toBeVisible();

  await nav(office, "Upcoming prices").click();
  await expect(office.getByRole("row").filter({ hasText: COFFEE.sku })).toContainText(usd(COFFEE.tomorrow));

  // With "Prices on" left empty the list is for the next opening: coffee at tomorrow's price.
  await nav(office, "Shelf labels").click();
  await expect(office.getByLabel("Prices on")).toHaveValue("");
  const row = office.getByRole("row").filter({ has: office.getByRole("cell", { name: COFFEE.sku, exact: true }) });
  await expect(row).toContainText(usd(COFFEE.tomorrow));
  await office.getByLabel(`Select ${COFFEE.name}`).check();
  await office.getByRole("button", { name: "Print 1 label" }).click();
  const sheet = await nextPrint(office);
  expect(sheet.classes).toContain("printing-labels");
  expect(sheet.text).toContain(COFFEE.name);
  expect(sheet.text).toContain(usd(COFFEE.tomorrow));
  await checkPrint(office, "shelf labels", { widthPt: A4_PT, texts: [COFFEE.name, usd(COFFEE.tomorrow), COFFEE.ean13] });
  await afterPrint(office);
  await office.getByRole("button", { name: "Mark 1 label as printed" }).click();
  await expect(office.getByRole("status").filter({ hasText: "1 label marked as printed" })).toBeVisible();
  await expect(row).toHaveCount(0);
});

test("3. a reduced sticker is created and printed; the till sells it; scanning it again is refused", async () => {
  await nav(office, "Reduced stickers").click();
  const form = office.getByRole("form", { name: "Reduced stickers" });
  await pick(form, "Product", "cheddar", CHEDDAR);
  await expect(form).toContainText(`Current price: ${usd(CHEDDAR.price)} each`);
  await form.getByLabel("Reduced price").fill((CHEDDAR.reduced / 100).toFixed(2));
  await form.getByLabel("Reason").fill("Close to its date");
  await form.getByLabel("Number of stickers").fill("1");
  await form.getByRole("button", { name: "Create and print" }).click();
  await expect(office.getByRole("status").filter({ hasText: "Created 1 sticker" })).toBeVisible();
  const sticker = await nextPrint(office);
  expect(sticker.classes).toContain("printing-stickers");
  const code = /sticker__digits" dir="ltr">(\d{13})</.exec(sticker.html)?.[1];
  expect(code, "the sticker carries a 13-digit code").toBeTruthy();
  expect(code!.startsWith("29")).toBe(true); // the store's sticker prefix
  await checkPrint(office, "sticker", { widthPt: STICKER_PT, texts: ["REDUCED", usd(CHEDDAR.reduced), code!] });
  await afterPrint(office);
  await expect(office.getByRole("row").filter({ hasText: CHEDDAR.name })).toContainText("1 unsold · 0 sold · 0 voided");

  await scan(till, code!);
  await expect(line(till, CHEDDAR.name)).toContainText(usd(CHEDDAR.reduced));
  await expect(basketTotal(till)).toContainText(usd(SALES.s1));
  await payCash(till, SALES.s1, 0);

  await scan(till, code!);
  const refused = till.getByRole("dialog", { name: "Cannot sell this item" });
  await expect(refused).toContainText("This reduced sticker has already been sold");
  await refused.getByRole("button", { name: "OK" }).click();
  await expect(refused).toHaveCount(0);
  await expect(basket(till)).toContainText("Nothing scanned yet");

  await office.reload();
  await expect(office.getByRole("row").filter({ hasText: CHEDDAR.name })).toContainText("0 unsold · 1 sold · 0 voided");
});

test('4. the cashier enrols a member, scans their card and sells; the receipt shows the promotions, "You saved" and the points', async () => {
  await till.keyboard.press("F5");
  const customer = till.getByRole("dialog", { name: "Customer" });
  await customer.getByRole("button", { name: "New member" }).click();
  const enrol = till.getByRole("dialog", { name: "New member" });
  await enrol.getByLabel("Name").fill(MEMBER.name);
  await enrol.getByLabel("Phone number").fill(MEMBER.phone);
  await enrol.getByLabel("Member card").fill(MEMBER.card);
  await enrol.getByRole("button", { name: "Add member" }).click();
  await expect(customer).toHaveCount(0); // enrolled and attached
  const member = till.getByRole("group", { name: "Member" });
  await expect(member).toContainText(MEMBER.name);

  // Take the member off, then scan the card as at the next visit: it attaches them again.
  await member.getByRole("button", { name: "Remove" }).click();
  await expect(member).toHaveCount(0);
  await scan(till, MEMBER.card);
  await expect(till.getByRole("status", { name: "Notice" })).toHaveText(`Member added: ${MEMBER.name}`);
  await expect(member).toContainText(MEMBER.name);

  for (let i = 0; i < 3; i++) await scan(till, JUICE.ean13);
  await scan(till, COFFEE.ean13);
  await scan(till, COFFEE.ean13);
  await expect(basket(till).getByRole("row").filter({ hasText: JUICE.name }).first()).toBeVisible();
  await expect(basketTotal(till)).toContainText(usd(SALES.s2));
  await expect(basketTotal(till)).toContainText(`Savings ${usd(SAVINGS.multiBuy + SAVINGS.threshold)}`);
  await expect(basket(till)).toContainText(MULTI_BUY);
  await expect(basket(till)).toContainText(THRESHOLD);

  const receipt = await payCash(till, 3000, 3000 - SALES.s2);
  expect(receipt.text).toContain(MULTI_BUY);
  expect(receipt.text).toContain(THRESHOLD);
  expect(receipt.text).toMatch(new RegExp(`You saved\\s*\\${usd(SAVINGS.multiBuy + SAVINGS.threshold)}`));
  expect(Number(/Points earned\s*(\d+)/.exec(receipt.text)?.[1])).toBe(POINTS);
  expect(Number(/Points balance\s*(\d+)/.exec(receipt.text)?.[1])).toBe(POINTS);
  expect(receipt.text).not.toContain(MEMBER.card); // the member card never prints in full
});

test("5. a gift card batch is registered; the till sells a card for 50.00, then it pays part of a sale; the balance is shown", async () => {
  await nav(office, "Gift cards").click();
  await office.getByLabel("Batch name").fill("December cards");
  await office.getByLabel("Card codes, one per line").fill(GIFT_CODES.join("\n"));
  await office.getByRole("button", { name: "Register cards" }).click();
  await expect(office.getByRole("status").filter({ hasText: "2 cards registered" })).toBeVisible();

  // Sell the card: F1, scan it, see that it is not activated, load 50.00, pay cash.
  await till.keyboard.press("F1");
  const load = till.getByRole("dialog", { name: "Gift card" });
  await load.getByLabel("Gift card code").fill(GIFT_CODES[0]);
  await load.getByRole("button", { name: "Check card" }).click();
  await expect(load.locator(".card-summary")).toContainText("Not activated");
  await load.getByLabel("Amount to load").fill("50.00");
  await load.getByRole("button", { name: "Add to basket" }).click();
  await expect(load).toHaveCount(0);
  await expect(basket(till)).toContainText("Gift card load");
  await expect(basket(till)).not.toContainText(GIFT_CODES[0]);
  await expect(basketTotal(till)).toContainText(usd(SALES.s3));
  const loadReceipt = await payCash(till, SALES.s3, 0);
  expect(loadReceipt.html).toContain('aria-label="Gift card loads"');
  expect(loadReceipt.text).toContain("Gift card load");
  expect(loadReceipt.text).toMatch(/Balance\s*\$50\.00/);

  // A sale of 15.00: 10.00 from the card (its balance shown first), the rest in cash.
  await scan(till, COFFEE.ean13);
  await scan(till, BREAD.ean13);
  await scan(till, BREAD.ean13);
  await expect(basketTotal(till)).toContainText(usd(SALES.s4));
  const dialog = await openPay(till);
  await addCardPayment(dialog, "Gift card", GIFT_CODES[0], GIFT_PAID, 5000);
  await expect(dialog.getByTestId("pay-remaining")).toHaveText(usd(SALES.s4 - GIFT_PAID));
  await addPayment(dialog, "Cash", SALES.s4 - GIFT_PAID);
  expect(await complete(dialog)).toBe(0);
  const receipt = await nextPrint(till);
  expect(receipt.text).toMatch(/Gift card\s*\$10\.00/);
  expect(receipt.text).toMatch(/Balance\s*\$40\.00/);
  expect(receipt.text).not.toContain(GIFT_CODES[0]);
  await afterPrint(till);
  await closeDone(till, "Payment");

  await nav(office, "Card lookup").click();
  await expect(office.getByRole("heading", { name: "Card lookup" })).toBeVisible();
  await office.getByLabel("Card code", { exact: true }).fill(GIFT_CODES[0]);
  await office.getByRole("button", { name: "Check card" }).click();
  await expect(office.locator(".card-summary")).toContainText("$40.00");
});

test("6. a no-receipt return is refunded as store credit; the credit note pays in a new sale", async () => {
  await till.keyboard.press("F9");
  const returns = till.getByRole("dialog", { name: "Returns" });
  await returns.getByRole("button", { name: "No receipt" }).click();
  await returns.getByLabel("Product name, SKU or barcode").fill("soap");
  await returns.getByRole("button", { name: new RegExp(SOAP.name) }).click();
  await expect(returns.getByLabel(`Quantity to return: ${SOAP.name}`)).toHaveValue("1");
  await returns.getByLabel("Refund method").selectOption({ label: "Store credit" });
  await returns.getByLabel("Reason").fill("Unwanted gift");
  await returns.getByRole("button", { name: "Refund" }).click();
  await approve(till);
  await expect(returns.getByRole("status")).toHaveText("Refund recorded");
  const slip = await nextPrint(till);
  expect(slip.text).toContain("Store credit note");
  const note = /receipt__credit-code"><span class="receipt__code" dir="ltr">([^<]+)</.exec(slip.html)?.[1];
  expect(note, "the credit note's code is printed").toBeTruthy();
  expect(slip.text).toMatch(/Credit\s*\$3\.00/);
  await checkPrint(till, "credit note", { widthPt: SLIP_PT, texts: ["Store credit note", note!, usd(CREDIT)] });
  await afterPrint(till);
  await closeDone(till, "Returns");

  for (let i = 0; i < 3; i++) await scan(till, BREAD.ean13);
  await expect(basketTotal(till)).toContainText(usd(SALES.s5));
  const dialog = await openPay(till);
  await addCardPayment(dialog, "Store credit", note!, CREDIT, CREDIT);
  await addPayment(dialog, "Cash", SALES.s5 - CREDIT);
  expect(await complete(dialog)).toBe(0);
  const receipt = await nextPrint(till);
  expect(receipt.text).toMatch(/Store credit\s*\$3\.00/);
  expect(receipt.text).not.toContain(note!);
  await afterPrint(till);
  await closeDone(till, "Payment");
});

test('7. the multi-buy is ended while a basket is open: paying says "The total changed", paying again succeeds', async () => {
  for (let i = 0; i < 3; i++) await scan(till, JUICE.ean13);
  await expect(basketTotal(till)).toContainText(usd(500));

  await nav(office, "Promotions").click();
  await office.getByRole("link", { name: MULTI_BUY }).click();
  await office.getByRole("button", { name: "End now" }).click();
  await office.getByRole("dialog", { name: "End now" }).getByRole("button", { name: "End now" }).click();
  await expect(office.getByText("Ended", { exact: true })).toBeVisible();

  const dialog = await openPay(till);
  await addPayment(dialog, "Cash", 500);
  await dialog.getByRole("button", { name: "Complete sale" }).click();
  await expect(dialog.getByText(`The total changed to ${usd(SALES.s6)}`)).toBeVisible();
  await expect(dialog.getByTestId("pay-total")).toHaveText(usd(SALES.s6));
  await addPayment(dialog, "Cash", SALES.s6);
  expect(await complete(dialog)).toBe(0);
  const receipt = await nextPrint(till);
  expect(receipt.text).not.toContain(MULTI_BUY);
  await afterPrint(till);
  await closeDone(till, "Payment");
});

test("8. the Z report shows promotions, loyalty and stored value, its tender identity holds, and the money-owed report matches", async () => {
  await nav(office, "Z report").click();
  await office.getByLabel("Till").selectOption({ label: "Whole store" });
  await expect(office.getByTestId("z-body")).toContainText("Whole store");

  const sales = zSection(office, "Sales");
  const total = Object.values(SALES).reduce((a, b) => a + b, 0);
  expect(await count(sales, "Count")).toBe(6);
  expect(await zRow(sales, "Total")).toBe(total);
  expect(await zRow(sales, "Gift cards sold")).toBe(SALES.s3);
  expect(await zRow(sales, "Goods sales")).toBe(total - SALES.s3);

  const promos = zSection(office, "Promotions");
  const promo = async (name: string) => {
    const cells = promos.getByRole("row").filter({ has: office.getByRole("cell", { name, exact: true }) }).getByRole("cell");
    return { sales: Number(await cells.nth(1).innerText()), discount: cents(await cells.nth(2).innerText()) };
  };
  expect(await promo(MULTI_BUY)).toEqual({ sales: 1, discount: SAVINGS.multiBuy });
  expect(await promo(THRESHOLD)).toEqual({ sales: 1, discount: SAVINGS.threshold });

  const stored = zSection(office, "Gift cards and store credit");
  expect(await count(stored, "Gift cards activated")).toBe(1);
  expect(await zRow(stored, "Loaded onto cards")).toBe(SALES.s3);
  expect(await zRow(stored, "Paid by gift card")).toBe(GIFT_PAID);
  expect(await zRow(stored, "Paid by store credit")).toBe(CREDIT);
  expect(await zRow(stored, "Store credit issued")).toBe(CREDIT);

  const refunds = zSection(office, "Refunds");
  expect(await zRow(refunds, "Total")).toBe(CREDIT);
  const cash = await zTender(office, "Cash");
  const gift = await zTender(office, "Gift card");
  const credit = await zTender(office, "Store credit");
  expect(cash).toEqual({ sales: CASH_IN, refunds: 0, net: CASH_IN });
  expect(gift).toEqual({ sales: GIFT_PAID, refunds: 0, net: GIFT_PAID });
  expect(credit).toEqual({ sales: CREDIT, refunds: CREDIT, net: 0 });
  // The Z identity: Σ tender net = (sales total + rounding) − (refunds total + rounding).
  expect(cash.net + gift.net + credit.net).toBe(
    (await zRow(sales, "Total")) + (await zRow(sales, "Cash rounding")) - ((await zRow(refunds, "Total")) + (await zRow(refunds, "Cash rounding"))),
  );

  // The money-owed report: what the cards hold now is what was put on them less what they paid.
  await nav(office, "Money owed").click();
  const owed = office.getByRole("table", { name: "Owed now" });
  const owedRow = async (label: string) =>
    cents(await owed.getByRole("row").filter({ has: office.getByRole("rowheader", { name: label, exact: true }) }).getByRole("cell").innerText());
  expect(await owedRow("Gift cards")).toBe(SALES.s3 - GIFT_PAID);
  expect(await owedRow("Store credit")).toBe(CREDIT - CREDIT);
  expect(await owedRow("Total")).toBe(SALES.s3 - GIFT_PAID);
  const period = office.getByRole("table", { name: "Movements in the period" });
  const moved = async (label: string) => {
    const cells = period.getByRole("row").filter({ has: office.getByRole("rowheader", { name: label, exact: true }) }).getByRole("cell");
    return { gift: cents(await cells.nth(0).innerText()), credit: cents(await cells.nth(1).innerText()) };
  };
  // A new card's first load and a new credit note are "Issued"; "Loaded" is a top-up.
  expect(await moved("Issued")).toEqual({ gift: SALES.s3, credit: CREDIT });
  expect(await moved("Loaded")).toEqual({ gift: 0, credit: 0 });
  expect(await moved("Redeemed")).toEqual({ gift: GIFT_PAID, credit: CREDIT });
  const points = office.getByRole("table", { name: "Points outstanding" });
  expect(await count(points, "Points")).toBe(POINTS);

  // Loyalty on the Z report: the points the day's sales earned.
  await nav(office, "Z report").click();
  await office.getByLabel("Till").selectOption({ label: "Whole store" });
  const loyalty = zSection(office, "Loyalty");
  await expect(loyalty, "the Z report has a loyalty section").toBeVisible();
  expect(await count(loyalty, "Points earned")).toBe(POINTS);
  expect(await count(loyalty, "Points redeemed")).toBe(0);
  expect(await count(loyalty, "Points reversed")).toBe(0);
});
