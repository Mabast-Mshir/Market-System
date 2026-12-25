// Phase 2 acceptance (spec §12): a full trading day on two tills and the back office, driven
// through the UI only and reconciled in the Z report. Runs against the real API and a fresh
// database (currency exponent 0) started by scripts/e2e.sh, which passes the throwaway
// password and PINs in E2E_P2_* environment variables. No route is mocked.
//
// Printing: window.print is replaced (addInitScript) by a recorder that keeps what was about
// to print, and the print state stays on the page as it would while a real print dialog is
// open. Each print mode is then rendered by real Chromium to PDF (page.pdf, the CSS page size
// honoured) and the PDF's page width and text are checked.
import { expect, test, type Browser, type BrowserContext, type Locator, type Page } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { MM_PT, readPdf } from "./pdf";

const fixture = (name: string) => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url));

function secret(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set; run this spec through scripts/e2e.sh`);
  return value;
}

// ---- the day's catalogue (fixtures/checkout-products.csv and fixtures/scale-products.csv) ----
const MILK = { sku: "MLK-1L", name: "Milk 1 L", ean13: "6261000000016", price: 1500 };
const RICE = { sku: "RCE-5K", name: "Rice 5 kg", upcA: "036000291452", price: 9750 };
const TEA = { sku: "TEA-100", name: "Black tea 100 bags", price: 3300 };
const SOAP = { sku: "SOAP-1", name: "Hand soap", ean13: "6261000000030", price: 1000 };
const BANANAS = { sku: "BAN-KG", name: "Bananas", perKg: 2000 };
const CHEESE = { sku: "CHE-KG", name: "White cheese (loose)", perKg: 12000 };
const WEIGHT_LABEL = "2100101012501"; // layout 21IIIIIVVVVVC, weight: PLU 101, 1250 g
const PRICE_LABEL = "2200202030005"; // layout 22IIIIIVVVVVC, price: PLU 202, 3000
const UNKNOWN = "5901234123457"; // a valid EAN-13 that no product carries

// ---- what the day must add up to (exponent 0, cash rounding 250, 15% tax included) ----------
// Sale 1, till 1: 1500 + 9750 + 2500 (1.250 kg × 2000) + 3000 (label) + 3300 = 20050.
// Card 10000, then the cash part 10050 rounds to 10000 (−50); 15000 tendered, change 5000.
const SALE1 = { total: 20050, card: 10000, cash: 10000, rounding: -50, change: 5000 };
// Sale 2, started on till 1 (soap 1000, milk overridden 1500 → 1250, rice voided), resumed on
// till 2 and paid 5000 cash: 2250, change 2750.
const SALE2 = { total: 2250, cash: 2250, change: 2750 };
// Returns on till 2: the tea of sale 1 with the receipt (3300, paid out 3250, rounding −50) and
// the soap without one (1000).
const RETURN_TEA = { refund: 3300, payout: 3250, rounding: -50 };
const RETURN_SOAP = { refund: 1000 };
// Manual sale: 2 × milk at 1500, by card.
const MANUAL = { total: 3000 };
// Drawers. Till 1: float 20000 + cash 10000 − paid out 1000 − pickup 10000 = 19000, counted 19000.
// Till 2: float 10000 + cash 2250 − refunds 3250 − 1000 = 8000, counted 7750 (250 short).
const T1 = { float: 20000, paidOut: 1000, pickup: 10000, expected: 19000 };
const T2 = { float: 10000, expected: 8000, counted: 7750 };

const NUMBER = /(-)?[^\d-]*([\d,]+)/;
/** "IQD 20,050" -> 20050, "-IQD 250" -> -250. */
function amount(text: string): number {
  const m = NUMBER.exec(text.replace(/\u2212/g, "-"));
  if (!m) throw new Error(`no amount in ${JSON.stringify(text)}`);
  return (m[1] ? -1 : 1) * Number(m[2].replace(/,/g, ""));
}

// The browsers: the back office and two registered tills, kept for the whole day.
let office: Page;
let till1: Page;
let till2: Page;
const contexts: BrowserContext[] = [];

async function newPage(browser: Browser): Promise<Page> {
  const context = await browser.newContext();
  contexts.push(context);
  await context.addInitScript(() => {
    // Keep what each print would have printed; leave the print state as a print dialog would.
    const w = window as unknown as { __prints: { classes: string; html: string; text: string }[] };
    w.__prints = [];
    window.print = () => {
      const root = document.getElementById("receipt-print-root");
      w.__prints.push({
        classes: document.body.className,
        html: root?.innerHTML ?? "",
        text: root?.textContent ?? "",
      });
    };
  });
  const page = await context.newPage();
  page.on("dialog", (d) => void d.accept()); // alert/confirm/beforeunload never block the run
  return page;
}

type Print = { classes: string; html: string; text: string };
const prints = (page: Page) => page.evaluate(() => (window as unknown as { __prints: Print[] }).__prints);
async function lastPrint(page: Page, count: number): Promise<Print> {
  await expect.poll(async () => (await prints(page)).length).toBe(count);
  return (await prints(page))[count - 1];
}
/** What a real browser does once its print dialog closes. */
const afterPrint = (page: Page) => page.evaluate(() => window.dispatchEvent(new Event("afterprint")));

/**
 * Renders what is being printed to PDF with real Chromium and checks it is not blank: the page
 * width (the CSS @page size, ±1 pt) and the text drawn on it.
 */
async function checkPrint(page: Page, mode: string, opts: { widthPt: number; texts: string[] }) {
  await page.emulateMedia({ media: "print" });
  try {
    const raw = await page.pdf({ preferCSSPageSize: true, printBackground: true });
    await test.info().attach(`${mode}.pdf`, { body: raw, contentType: "application/pdf" }); // kept with a failure
    const pdf = readPdf(raw);
    const flat = pdf.text.replace(/\s+/g, "");
    const first = pdf.pages[0];
    console.log(
      `print check ${mode}: ${pdf.pages.length} page(s), ${first?.widthPt.toFixed(2)} × ${first?.heightPt.toFixed(2)} pt, ` +
        `${pdf.textOps} text runs, found ${opts.texts.map((t) => `"${t}"`).join(", ")}: ${opts.texts.every((t) => flat.includes(t.replace(/\s+/g, "")))}`,
    );
    expect(pdf.pages.length, `${mode}: pages`).toBeGreaterThan(0);
    expect(Math.abs(first.widthPt - opts.widthPt), `${mode}: page width ${first.widthPt} pt, wanted ${opts.widthPt}`).toBeLessThan(1);
    expect(pdf.textOps, `${mode}: text drawn`).toBeGreaterThan(0);
    for (const t of opts.texts) expect(flat, `${mode}: "${t}" printed`).toContain(t.replace(/\s+/g, ""));
  } finally {
    await page.emulateMedia({ media: null });
  }
}

const SLIP_PT = 80 * MM_PT; // 226.77
const A4_PT = 210 * MM_PT; // 595.28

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

// ---- till helpers ---------------------------------------------------------------------------
async function tillSignIn(page: Page, username: string, pin: string) {
  await page.goto("/till");
  await expect(page.getByRole("heading", { name: "Till sign-in" })).toBeVisible();
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("PIN", { exact: true }).fill(pin);
  await page.getByRole("button", { name: "Sign in" }).click();
}

async function count(page: Page, counts: Record<number, number>) {
  for (const [denomination, n] of Object.entries(counts)) {
    await page.getByLabel(`Count of ${denomination}`, { exact: true }).fill(String(n));
  }
}

async function scan(page: Page, code: string) {
  const box = page.getByLabel("Scan a barcode");
  await box.fill(code);
  await box.press("Enter");
}

const basket = (page: Page) => page.getByRole("table", { name: "Basket" });
const line = (page: Page, name: string) => basket(page).getByRole("row").filter({ hasText: name });
const basketTotal = (page: Page) => page.getByRole("group", { name: "Total" });

/** Supervisor approval: username and PIN in the dialog the server's approval_required opens. */
async function approve(page: Page) {
  const dialog = page.getByRole("dialog", { name: "Supervisor approval" });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("Supervisor username").fill("sup");
  await dialog.getByLabel("PIN", { exact: true }).fill(secret("E2E_P2_PIN_SUP"));
  await dialog.getByRole("button", { name: "Approve" }).click();
  await expect(dialog).toHaveCount(0);
}

/** Pay with one or more tenders: [method, amount typed, reference]. Returns the change shown. */
async function pay(page: Page, tenders: [string, number, string?][]): Promise<number> {
  await page.keyboard.press("F12");
  const dialog = page.getByRole("dialog", { name: "Payment" });
  await expect(dialog).toBeVisible();
  for (const [method, value, reference] of tenders) {
    await dialog.getByRole("group", { name: "Payment method" }).getByRole("button", { name: method, exact: true }).click();
    await dialog.getByLabel("Amount", { exact: true }).fill(String(value));
    if (reference !== undefined) await dialog.getByLabel("Reference").fill(reference);
    await dialog.getByRole("button", { name: "Add payment" }).click();
  }
  await dialog.getByRole("button", { name: "Complete sale" }).click();
  await expect(dialog.getByRole("status")).toHaveText("Sale complete");
  return amount(await dialog.getByTestId("pay-change").innerText());
}

async function closeDone(page: Page, title: string) {
  const dialog = page.getByRole("dialog", { name: title });
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(dialog).toHaveCount(0);
}

async function cashMovement(page: Page, kind: string, value: number, reason: string) {
  await page.keyboard.press("F10");
  const dialog = page.getByRole("dialog", { name: "Cash movement" });
  await dialog.getByRole("radio", { name: kind }).check();
  await dialog.getByLabel("Amount").fill(String(value));
  await dialog.getByLabel("Reason").fill(reason);
  await dialog.getByRole("button", { name: "Record" }).click();
  await approve(page);
  await expect(dialog).toHaveCount(0);
}

/** Blind close: the count screen shows no expected figure; returns the result screen's figures. */
async function closeShift(page: Page, counts: Record<number, number>, expected: number) {
  await page.getByRole("button", { name: "Close shift" }).click();
  await expect(page.getByRole("heading", { name: "Close shift" })).toBeVisible();
  const form = page.getByRole("main"); // the count screen, without the till header
  const blind = async () => {
    await expect(form).not.toContainText("Expected");
    await expect(form).not.toContainText(expected.toLocaleString("en"));
  };
  await blind(); // before anything is typed
  await count(page, counts);
  const counted = Object.entries(counts).reduce((s, [d, n]) => s + Number(d) * n, 0);
  if (counted !== expected) await blind(); // the running total is the count, never the expectation
  await page.getByRole("button", { name: "Close shift" }).click();
  const result = page.getByRole("region", { name: "Shift result" });
  await expect(result).toBeVisible();
  const terms = await result.getByRole("term").allInnerTexts();
  const values = await result.getByRole("definition").allInnerTexts();
  const figure = (label: string) => amount(values[terms.indexOf(label)]);
  return { expected: figure("Expected"), counted: figure("Counted"), variance: figure("Variance") };
}

// ---- Z report helpers -----------------------------------------------------------------------
async function openZ(page: Page, till: string) {
  await page.getByLabel("Till").selectOption({ label: till });
  await expect(page.getByTestId("z-body")).toContainText(till === "Whole store" ? "Whole store" : till);
}
const zSection = (page: Page, heading: string) => page.getByRole("region", { name: heading, exact: true });
async function zRow(section: Locator, label: string): Promise<number> {
  const row = section.getByRole("row").filter({ has: section.page().getByRole("rowheader", { name: label, exact: true }) });
  return amount(await row.getByRole("cell").last().innerText());
}
async function zTender(page: Page, method: string) {
  const row = zSection(page, "Tenders").getByRole("row").filter({ has: page.getByRole("cell", { name: method, exact: true }) });
  const cells = row.getByRole("cell");
  if ((await row.count()) === 0) return { sales: 0, refunds: 0, net: 0 };
  return { sales: amount(await cells.nth(1).innerText()), refunds: amount(await cells.nth(2).innerText()), net: amount(await cells.nth(3).innerText()) };
}
async function zFigures(page: Page) {
  const sales = zSection(page, "Sales");
  const refunds = zSection(page, "Refunds");
  const cash = zSection(page, "Cash");
  const manual = zSection(page, "Manual sales");
  return {
    salesCount: await zRow(sales, "Count"),
    salesTotal: await zRow(sales, "Total"),
    salesRounding: await zRow(sales, "Cash rounding"),
    refundsCount: await zRow(refunds, "Count"),
    refundsTotal: await zRow(refunds, "Total"),
    refundsRounding: await zRow(refunds, "Cash rounding"),
    expected: await zRow(cash, "Expected"),
    variance: await zRow(cash, "Variance"),
    manualCount: await zRow(manual, "Count"),
    manualTotal: await zRow(manual, "Total"),
    card: await zTender(page, "Card"),
    cash: await zTender(page, "Cash"),
  };
}

// The steps build on each other: one trading day, in order.
test.describe.configure({ mode: "serial" });

test.beforeAll(async ({ browser }) => {
  office = await newPage(browser);
  till1 = await newPage(browser);
  till2 = await newPage(browser);
});
test.afterAll(async () => {
  for (const c of contexts) await c.close();
});

test("1. admin imports the catalogue, creates and registers tills T01 and T02, sets PINs and the checkout settings", async () => {
  test.setTimeout(120_000);
  const admin = secret("E2E_P2_ADMIN_PASSWORD");
  await login(office, "admin", admin);

  for (const file of ["checkout-products.csv", "scale-products.csv"]) {
    await nav(office, "Import").click();
    await office.getByLabel("CSV file").setInputFiles(fixture(file));
    await expect(office.getByText("The file is valid and ready to import.")).toBeVisible();
    await office.getByRole("button", { name: "Import", exact: true }).click();
    await expect(office.getByRole("heading", { name: "Import complete" })).toBeVisible();
  }

  await nav(office, "Tills").click();
  for (const [code, name] of [["T01", "Front till 1"], ["T02", "Front till 2"]]) {
    await office.getByRole("button", { name: "New till" }).click();
    const form = office.getByRole("form", { name: "New till" });
    await form.getByLabel("Code").fill(code);
    await form.getByLabel("Name").fill(name);
    await form.getByRole("button", { name: "Create till" }).click();
    await expect(office.getByRole("row", { name: new RegExp(code) })).toBeVisible();
  }

  // Each till browser: the admin signs in there and registers it as its till.
  for (const [page, code] of [[till1, "T01"], [till2, "T02"]] as const) {
    await login(page, "admin", admin);
    await nav(page, "Tills").click();
    await page.getByRole("button", { name: `Use this computer as till ${code}` }).click();
    await page.getByRole("dialog", { name: `Use this computer as till ${code}?` }).getByRole("button", { name: "Register this computer" }).click();
    await expect(page.getByRole("status").filter({ hasText: `This browser is now till ${code}` })).toBeVisible();
  }

  await nav(office, "Users").click();
  for (const [username, pin] of [["cashier.a", "E2E_P2_PIN_A"], ["cashier.b", "E2E_P2_PIN_B"], ["sup", "E2E_P2_PIN_SUP"]]) {
    await office.getByRole("button", { name: `Set PIN for ${username}` }).click();
    const dialog = office.getByRole("dialog", { name: `Set PIN for ${username}` });
    await dialog.getByLabel("PIN").fill(secret(pin));
    await dialog.getByRole("button", { name: "Save PIN" }).click();
    await expect(office.getByRole("status").filter({ hasText: `PIN saved for ${username}` })).toBeVisible();
  }

  await nav(office, "Checkout settings").click();
  const form = office.getByRole("form", { name: "Checkout settings" });
  await form.getByLabel("Cash rounding").fill("250");
  await form.getByLabel("Denominations").fill("250, 500, 1000, 5000, 10000, 25000");
  await form.getByLabel("Idle lock (minutes)").fill("60");
  await expect(form.getByLabel("Blind close (cashier does not see the expected total)")).toBeChecked();
  await form.getByRole("button", { name: "Add layout" }).click();
  await form.getByLabel("Pattern 1", { exact: true }).fill("21IIIIIVVVVVC");
  await form.getByLabel("Kind 1", { exact: true }).selectOption({ label: "Weight (grams)" });
  await form.getByLabel("Sample barcode 1", { exact: true }).fill(WEIGHT_LABEL);
  await expect(form.getByTestId("scale-preview-0")).toContainText("1250 g");
  await form.getByRole("button", { name: "Add layout" }).click();
  await form.getByLabel("Pattern 2", { exact: true }).fill("22IIIIIVVVVVC");
  await form.getByLabel("Kind 2", { exact: true }).selectOption({ label: "Price (minor units)" });
  await form.getByLabel("Sample barcode 2", { exact: true }).fill(PRICE_LABEL);
  await expect(form.getByTestId("scale-preview-1")).toContainText("3,000");
  await form.getByLabel("Legal name").fill("Main Store LLC");
  await form.getByLabel("Footer").fill("Thank you");
  await form.getByRole("button", { name: "Save settings" }).click();
  await expect(form.getByRole("status")).toHaveText("Settings saved");
});

test("2. cashiers A and B sign in with their PINs and open their shifts by denomination", async () => {
  await tillSignIn(till1, "cashier.a", secret("E2E_P2_PIN_A"));
  await expect(till1.getByRole("heading", { name: "Open shift" })).toBeVisible();
  await count(till1, { 10000: 1, 5000: 1, 1000: 5 });
  await expect(till1.getByTestId("count-total")).toHaveText(/20,000/);
  await till1.getByRole("button", { name: "Open shift" }).click();
  await expect(till1.getByText(/Opening float IQD\s20,000/)).toBeVisible();

  await tillSignIn(till2, "cashier.b", secret("E2E_P2_PIN_B"));
  await count(till2, { 5000: 2 });
  await till2.getByRole("button", { name: "Open shift" }).click();
  await expect(till2.getByText(/Opening float IQD\s10,000/)).toBeVisible();
  await expect(till1.getByRole("banner")).toContainText("T01");
  await expect(till2.getByRole("banner")).toContainText("T02");
});

test("3. till 1 sells EAN-13, UPC-A, weight and price labels and an unknown barcode found by search; split tender; receipt printed", async () => {
  await scan(till1, MILK.ean13);
  await expect(line(till1, MILK.name)).toContainText("IQD 1,500");
  await scan(till1, RICE.upcA);
  await expect(line(till1, RICE.name)).toContainText("IQD 9,750");
  await scan(till1, WEIGHT_LABEL);
  await expect(line(till1, BANANAS.name)).toContainText("1.250 kg");
  await expect(line(till1, BANANAS.name)).toContainText("IQD 2,500");
  await scan(till1, PRICE_LABEL);
  await expect(line(till1, CHEESE.name)).toContainText("0.250 kg");
  await expect(line(till1, CHEESE.name)).toContainText("IQD 3,000");

  await scan(till1, UNKNOWN);
  const prompt = till1.getByRole("dialog", { name: "Unknown barcode" });
  await expect(prompt).toContainText(UNKNOWN);
  await prompt.getByRole("button", { name: "Search by name" }).click();
  const search = till1.getByRole("dialog", { name: "Find a product" });
  await search.getByLabel("Product name, SKU or barcode").fill("black tea");
  await search.getByRole("button", { name: new RegExp(TEA.name) }).click();
  await expect(search).toHaveCount(0);
  await expect(prompt).toHaveCount(0);
  await expect(line(till1, TEA.name)).toContainText("IQD 3,300");
  await expect(basketTotal(till1)).toContainText("IQD 20,050");

  const change = await pay(till1, [["Card", SALE1.card, "A12345"], ["Cash", 15000]]);
  expect(change).toBe(SALE1.change);

  // The receipt: what printDoc put in the print root when it called window.print().
  const receipt = await lastPrint(till1, 1);
  expect(receipt.classes).toContain("printing-receipt");
  expect(receipt.text).toContain("T01-000001");
  expect(receipt.html).toContain('aria-label="Tax bands"');
  expect(receipt.text).toContain("15%");
  expect(receipt.text).toContain("Cash rounding");
  expect(receipt.text).toContain("A12345");
  // Ruling T17-1: the receipt as real Chromium prints it (named @page receipt, 80 mm).
  await checkPrint(till1, "receipt", { widthPt: SLIP_PT, texts: ["T01-000001", "15%", "20,050", "Main Store LLC"] });
  await afterPrint(till1);
  await closeDone(till1, "Payment");
  await expect(basketTotal(till1)).toContainText("IQD 0");
});

test("4. till 1 overrides a price with a supervisor PIN, voids a line and suspends; till 2 resumes it and takes cash", async () => {
  await scan(till1, SOAP.ean13);
  await expect(line(till1, SOAP.name)).toBeVisible();
  await scan(till1, MILK.ean13);
  await expect(line(till1, MILK.name)).toBeVisible();
  await scan(till1, RICE.upcA);
  await expect(line(till1, RICE.name)).toBeVisible();

  await line(till1, MILK.name).click();
  await till1.keyboard.press("F6");
  const override = till1.getByRole("dialog", { name: "Override price" });
  await expect(override).toContainText(MILK.name);
  await override.getByLabel("New unit price").fill("1250");
  await override.getByLabel("Reason").fill("Price match");
  await override.getByRole("button", { name: "Override" }).click();
  await approve(till1);
  await expect(override).toHaveCount(0);
  await expect(line(till1, MILK.name)).toContainText("IQD 1,250");

  await line(till1, RICE.name).click();
  await till1.keyboard.press("F4");
  const voidLine = till1.getByRole("dialog", { name: "Void line" });
  await expect(voidLine).toContainText(RICE.name);
  await voidLine.getByRole("button", { name: "Void line" }).click();
  await expect(voidLine).toHaveCount(0);
  await expect(line(till1, RICE.name)).toContainText("Voided");
  await expect(basketTotal(till1)).toContainText("IQD 2,250");

  await till1.keyboard.press("F7");
  await till1.getByRole("dialog", { name: "Suspend basket" }).getByRole("button", { name: "Suspend" }).click();
  await expect(basket(till1)).toContainText("Nothing scanned yet");

  await till2.keyboard.press("F8");
  const list = till2.getByRole("dialog", { name: "Suspended baskets" });
  await expect(list.getByRole("row").filter({ hasText: "IQD 2,250" })).toBeVisible();
  await list.getByRole("button", { name: "Resume" }).click();
  await expect(list).toHaveCount(0);
  await expect(line(till2, MILK.name)).toContainText("IQD 1,250");
  await expect(basketTotal(till2)).toContainText("IQD 2,250");

  const change = await pay(till2, [["Cash", 5000]]);
  expect(change).toBe(SALE2.change);
  const receipt = await lastPrint(till2, 1);
  expect(receipt.text).toContain("T02-000001");
  await afterPrint(till2);
  await closeDone(till2, "Payment");
});

test("5. till 2 returns a line of sale 1 with the receipt (back to stock) and a product without one (waste), with approval", async () => {
  await till2.keyboard.press("F9");
  const returns = till2.getByRole("dialog", { name: "Returns" });
  await returns.getByLabel("Receipt code").fill("T01-000001");
  await returns.getByRole("button", { name: "Find sale" }).click();
  const sold = returns.getByRole("table", { name: "Sold items" });
  await expect(sold.getByRole("row")).toHaveCount(6); // header + five lines
  await returns.getByLabel(`Quantity to return: ${TEA.name}`).fill("1");
  await expect(returns.getByLabel(`What happens to: ${TEA.name}`)).toHaveValue("sellable");
  await expect(returns.getByLabel("Refund method")).toHaveValue("cash");
  await returns.getByRole("button", { name: "Refund" }).click();
  await approve(till2);
  await expect(returns.getByRole("status")).toHaveText("Refund recorded");
  expect(amount(await returns.getByTestId("return-refund").innerText())).toBe(RETURN_TEA.refund);
  expect((await lastPrint(till2, 2)).text).toContain("T02-R000002");
  await afterPrint(till2);
  await closeDone(till2, "Returns");

  await till2.keyboard.press("F9");
  await returns.getByRole("button", { name: "No receipt" }).click();
  await returns.getByLabel("Product name, SKU or barcode").fill("soap");
  await returns.getByRole("button", { name: new RegExp(SOAP.name) }).click();
  await expect(returns.getByLabel(`Quantity to return: ${SOAP.name}`)).toHaveValue("1");
  await returns.getByLabel(`What happens to: ${SOAP.name}`).selectOption({ label: "Waste" });
  await returns.getByLabel("Reason").fill("Leaking bottle");
  await returns.getByRole("button", { name: "Refund" }).click();
  await approve(till2);
  await expect(returns.getByRole("status")).toHaveText("Refund recorded");
  expect(amount(await returns.getByTestId("return-refund").innerText())).toBe(RETURN_SOAP.refund);
  await afterPrint(till2);
  await closeDone(till2, "Returns");
});

test("6. till 1 records a paid out and a pickup with approval, and a no-sale", async () => {
  await cashMovement(till1, "Paid out", T1.paidOut, "Cleaning supplies");
  await cashMovement(till1, "Pickup", T1.pickup, "Safe drop");

  await till1.keyboard.press("F11");
  const noSale = till1.getByRole("dialog", { name: "No sale" });
  await noSale.getByLabel("Reason").fill("Change for the next till");
  await noSale.getByRole("button", { name: "Open drawer" }).click();
  await approve(till1);
  await expect(noSale).toHaveCount(0);
  const slip = await lastPrint(till1, 2);
  expect(slip.text).toContain("NO SALE");
  await afterPrint(till1);
});

test("7. both cashiers close blind: till 1 counts exactly, till 2 counts 250 short", async () => {
  const one = await closeShift(till1, { 10000: 1, 5000: 1, 1000: 4 }, T1.expected);
  expect(one).toEqual({ expected: T1.expected, counted: T1.expected, variance: 0 });
  // Ruling T17-1: the shift slip as real Chromium prints it (named @page shift-slip, 80 mm).
  await till1.getByRole("button", { name: "Print slip" }).click();
  expect((await lastPrint(till1, 3)).classes).toContain("printing-shift-slip");
  await checkPrint(till1, "shift slip", { widthPt: SLIP_PT, texts: ["Shift slip", "T01", "19,000"] });
  await afterPrint(till1);
  await till1.getByRole("button", { name: "Done" }).click();

  const two = await closeShift(till2, { 5000: 1, 1000: 2, 250: 3 }, T2.expected);
  expect(two).toEqual({ expected: T2.expected, counted: T2.counted, variance: -250 });
  await till2.getByRole("button", { name: "Done" }).click();
});

test("8. back office enters a manual sale; the Z report reconciles the day for the store and each till", async () => {
  test.setTimeout(120_000);
  await nav(office, "Manual sales").click();
  await office.getByRole("button", { name: "Add line" }).click();
  const picker = office.getByRole("dialog", { name: "Find a product" });
  await picker.getByLabel("Name, SKU or barcode").fill("milk");
  await picker.getByRole("button", { name: new RegExp(MILK.sku) }).click();
  await office.getByLabel("Quantity", { exact: true }).fill("2");
  await expect(office.getByLabel("Unit price", { exact: true })).toHaveValue("1500");
  await office.getByLabel("Method").selectOption({ label: "Card" });
  await office.getByLabel("Amount").fill(String(MANUAL.total));
  await office.getByLabel("Reference").fill("SLIP-0042");
  await office.getByLabel("Note").fill("Card terminal slip typed in after the network outage");
  await office.getByRole("button", { name: "Record sale" }).click();
  await expect(office.getByTestId("manual-code")).toHaveText("M-000001");

  await nav(office, "Z report").click();
  await openZ(office, "Whole store");
  const store = await zFigures(office);
  // The tenders match the sales made.
  expect(store.card).toEqual({ sales: SALE1.card + MANUAL.total, refunds: 0, net: SALE1.card + MANUAL.total });
  const cashIn = SALE1.cash + SALE2.cash;
  const cashOut = RETURN_TEA.payout + RETURN_SOAP.refund;
  expect(store.cash).toEqual({ sales: cashIn, refunds: cashOut, net: cashIn - cashOut });
  expect(store.salesCount).toBe(3);
  expect(store.salesTotal).toBe(SALE1.total + SALE2.total + MANUAL.total);
  expect(store.salesRounding).toBe(SALE1.rounding);
  expect(store.refundsCount).toBe(2);
  expect(store.refundsTotal).toBe(RETURN_TEA.refund + RETURN_SOAP.refund);
  expect(store.refundsRounding).toBe(RETURN_TEA.rounding);
  // The Z identity: Σ tender net = (sales total + rounding) − (refunds total + rounding).
  expect(store.card.net + store.cash.net).toBe(store.salesTotal + store.salesRounding - (store.refundsTotal + store.refundsRounding));
  expect(store.expected).toBe(T1.expected + T2.expected);
  expect(store.variance).toBe(-250);
  await expect(zSection(office, "Cash").getByText("short")).toBeVisible();
  expect(store.manualCount).toBe(1);
  expect(store.manualTotal).toBe(MANUAL.total);
  await expect(office.getByTestId("z-body").getByRole("alert")).toHaveCount(0); // no open shift, nothing past the cut-off

  // Ruling T17-1: the Z report as real Chromium prints it, A4 and 80 mm.
  await office.getByRole("button", { name: "Print A4" }).click();
  expect((await lastPrint(office, 1)).classes).toContain("printing-zreport-a4");
  const head = office.getByTestId("z-body");
  await office.emulateMedia({ media: "print" });
  const box = await head.boundingBox();
  const navHidden = await office.getByRole("navigation", { name: "Main" }).isHidden();
  const bannerHidden = await office.getByRole("status").filter({ hasText: "system checks" }).isHidden();
  await office.emulateMedia({ media: null });
  // The 1280 px viewport, laid out for print: no 12rem navigation column beside the report,
  // and neither the navigation nor the system-checks banner is printed.
  expect(box?.x ?? 999, "Z print: no navigation gutter before the report").toBeLessThan(40);
  expect(box?.width ?? 0, "Z print: the report has the page width").toBeGreaterThan(1000);
  expect(navHidden, "Z print: navigation left out").toBe(true);
  expect(bannerHidden, "Z print: status banner left out").toBe(true);
  await checkPrint(office, "Z report A4", { widthPt: A4_PT, texts: ["Z report", "Whole store", "25,300"] });
  await afterPrint(office);
  await office.getByRole("button", { name: "Print 80 mm" }).click();
  expect((await lastPrint(office, 2)).classes).toContain("printing-zreport-slip");
  await checkPrint(office, "Z report 80 mm", { widthPt: SLIP_PT, texts: ["Z report", "Whole store", "25,300"] });
  await afterPrint(office);

  // Each till, and the till sum equals the store totals (manual sales belong to no till).
  await openZ(office, "T01");
  const one = await zFigures(office);
  expect(one.salesTotal).toBe(SALE1.total);
  expect(one.card.net).toBe(SALE1.card);
  expect(one.cash.net).toBe(SALE1.cash);
  expect(one.variance).toBe(0);
  expect(one.manualCount).toBe(0);
  await expect(zSection(office, "Voids")).toContainText("IQD 9,750");
  await openZ(office, "T02");
  const two = await zFigures(office);
  expect(two.salesTotal).toBe(SALE2.total);
  expect(two.cash).toEqual({ sales: SALE2.cash, refunds: cashOut, net: SALE2.cash - cashOut });
  expect(two.variance).toBe(-250);

  expect(one.salesCount + two.salesCount + store.manualCount).toBe(store.salesCount);
  expect(one.salesTotal + two.salesTotal + store.manualTotal).toBe(store.salesTotal);
  expect(one.salesRounding + two.salesRounding).toBe(store.salesRounding);
  expect(one.card.net + two.card.net + MANUAL.total).toBe(store.card.net);
  expect(one.cash.net + two.cash.net).toBe(store.cash.net);
  expect(one.refundsTotal + two.refundsTotal).toBe(store.refundsTotal);
  expect(one.refundsRounding + two.refundsRounding).toBe(store.refundsRounding);
  expect(one.expected + two.expected).toBe(store.expected);
  expect(one.variance + two.variance).toBe(store.variance);
});

test("9. stock of each sold product dropped by the quantities sold, net of the return", async () => {
  await nav(office, "Stock").click();
  const qty = (sku: string) =>
    office.getByRole("row").filter({ has: office.getByRole("button", { name: sku, exact: true }) }).getByRole("cell").nth(2); // the costs come after it
  // Milk: sale 1, sale 2, manual × 2. Rice: sale 1 (the sale 2 line was voided).
  await expect(qty(MILK.sku)).toHaveText("-4");
  await expect(qty(RICE.sku)).toHaveText("-1");
  // Tea: sold 1, returned 1 back to stock. Soap: sold 1; the no-receipt return went to waste.
  await expect(qty(TEA.sku)).toHaveText("0");
  await expect(qty(SOAP.sku)).toHaveText("-1");
  await expect(qty(BANANAS.sku)).toHaveText("-1.250 kg");
  await expect(qty(CHEESE.sku)).toHaveText("-0.250 kg");
});

test("10. a 60-line receipt prints on whole pages (no row cut between pages); a reprint is a COPY and needs a supervisor", async () => {
  test.setTimeout(180_000);
  const LINES = 60;
  // Till 1 opens a second shift after the day's checks, so the Z figures above are untouched.
  await expect(till1.getByRole("heading", { name: "Open shift" })).toBeVisible();
  await count(till1, { 1000: 1 });
  await till1.getByRole("button", { name: "Open shift" }).click();
  await expect(till1.getByText(/Opening float IQD\s1,000/)).toBeVisible();
  // Sixty lines through the till's own session (each scan is a new line), then the screen reloads them.
  for (let i = 0; i < LINES; i++) {
    const res = await till1.request.post("/api/baskets/current/scan", { data: { code: MILK.ean13 } });
    expect(res.status(), await res.text()).toBe(200);
  }
  await till1.reload();
  await expect(basketTotal(till1)).toContainText((LINES * MILK.price).toLocaleString("en"));
  expect(await pay(till1, [["Cash", LINES * MILK.price]])).toBe(0);
  const receipt = await lastPrint(till1, 1);
  expect(receipt.text).not.toContain("COPY");

  // M14: as real Chromium prints it on 80 × 297 mm pages, every line (its name row and its
  // "qty × price" row) is whole on one page, and the receipt takes a bounded number of pages.
  await till1.emulateMedia({ media: "print" });
  try {
    const raw = await till1.pdf({ preferCSSPageSize: true, printBackground: true });
    await test.info().attach("long-receipt.pdf", { body: raw, contentType: "application/pdf" });
    const pdf = readPdf(raw);
    const per = pdf.pageTexts.map((t) => {
      const flat = t.replace(/\s+/g, "");
      return { names: flat.split(MILK.name.replace(/\s+/g, "")).length - 1, qty: flat.split("×").length - 1 };
    });
    console.log(`long receipt: ${pdf.pages.length} page(s), lines per page ${JSON.stringify(per)}`);
    expect(pdf.pages.length, "long receipt: more than one page").toBeGreaterThan(1);
    expect(pdf.pages.length, "long receipt: bounded page count").toBeLessThanOrEqual(6);
    for (const p of pdf.pages) expect(Math.abs(p.widthPt - SLIP_PT)).toBeLessThan(1);
    expect(per.reduce((s, p) => s + p.names, 0), "every line printed").toBe(LINES);
    per.forEach((p, i) => expect(p.qty, `page ${i + 1}: each name row has its quantity row`).toBe(p.names));
    expect(pdf.text.replace(/\s+/g, "")).toContain((LINES * MILK.price).toLocaleString("en"));
  } finally {
    await till1.emulateMedia({ media: null });
  }
  await afterPrint(till1);
  await closeDone(till1, "Payment");

  // Ruling F-2: a second print opens the drawer again, so a supervisor approves it; it is a COPY.
  await till1.getByRole("button", { name: "Reprint last" }).click();
  await approve(till1);
  const copy = await lastPrint(till1, 2);
  expect(copy.text).toContain("COPY");
  await afterPrint(till1);

  // Both drawer openings of till 1 (the no-sale of step 6 and this reprint) are on its Z report.
  await nav(office, "Z report").click();
  await office.reload(); // step 8 fetched T01's report under the 30 s staleTime: read it afresh
  await openZ(office, "T01");
  const drawer = zSection(office, "Drawer openings");
  expect(await zRow(drawer, "No sales")).toBe(1);
  expect(await zRow(drawer, "Receipt reprints")).toBe(1);
});
