// Phase 4 acceptance (supply): one shop week. A supplier and the supply file, the opening count, a
// count while the shop sells, an order, its delivery on a phone with a dropped connection and a
// mistyped line, the expiry round, goods sent back, store credit, and the books at the end. Runs
// against the real API and a fresh database (USD, exponent 2, UTC, prices include 15% tax) started
// by scripts/e2e.sh, which passes the throwaway passwords and PINs in E2E_P4W_* environment
// variables. No answer is made up: one is dropped after the server gave it.
//
// `Book` keeps what the week's documents say: what was counted, received, corrected, sold, thrown
// away and sent back. Stock, average cost, value, batches, order and Z report are worked out from
// it here, and then compared with the pages and the database.
import { expect, test, type Browser, type BrowserContext, type Locator, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { MM_PT, readPdf } from "./pdf";

function env(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set; run this spec through scripts/e2e.sh`);
  return value;
}
const sql = (query: string) =>
  execFileSync("docker", ["exec", "-i", "sm-devdb", "psql", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", env("E2E_P4W_DB")], { input: query }).toString().trim();

// ---- the shop: prices, and what the supplier asks for a pack (in cents) ------------------------
type Product = { sku: string; name: string; category: string; code: string; box: string; price: number; pack: number; packCost: number; min: number; reorder: number };
const MILK: Product = { sku: "W-MILK", name: "Fresh milk 1 L", category: "Dairy", code: "6001000009301", box: "16001000009308", price: 200, pack: 12, packCost: 1000, min: 60, reorder: 70 };
const YOGURT: Product = { sku: "W-YOG", name: "Yogurt 500 g", category: "Dairy", code: "6001000009318", box: "16001000009315", price: 120, pack: 6, packCost: 420, min: 6, reorder: 10 };
const RICE: Product = { sku: "W-RICE", name: "Rice 5 kg", category: "Grocery", code: "6001000009325", box: "16001000009322", price: 800, pack: 4, packCost: 2200, min: 2, reorder: 4 };
const SOAP: Product = { sku: "W-SOAP", name: "Hand soap", category: "Household", code: "6001000009332", box: "16001000009339", price: 300, pack: 10, packCost: 1750, min: 3, reorder: 5 };
const ALL = [MILK, YOGURT, RICE, SOAP];
const SUPPLIER = "Valley Foods";
const LEAD_DAYS = 2;

/** The shop's business day (UTC, cut-off 04:00) and the days around it. */
const day = (offset: number) => new Date(Date.now() - 4 * 3_600_000 + offset * 86_400_000).toISOString().slice(0, 10);
const TOMORROW = day(1);
const NEXT_WEEK = day(6);

// ---- the books, kept by hand -------------------------------------------------------------------
const MICRO = 1_000_000n;
/** Half up, as the shop rounds; nothing here is below zero. */
const divide = (a: bigint, b: bigint) => (2n * a + b) / (2n * b);
const unitCost = (packCost: number, pack: number) => divide(BigInt(packCost) * MICRO, BigInt(pack));

type Event = { in: number; cost: bigint } | { moved: number };
class Book {
  private events = new Map<string, Event[]>(ALL.map((p) => [p.sku, []]));
  /** Pieces per use-by date; what is not in here has no known date. */
  private dated = new Map<string, Map<string, number>>(ALL.map((p) => [p.sku, new Map()]));
  sales: { total: number; credit: number }[] = [];
  refunds: { total: number; to: "cash" | "credit"; receipt: boolean }[] = [];

  /** The first count: the stock, at the supplier's cost, as there is no other. */
  opened(p: Product, quantity: number) {
    this.events.get(p.sku)!.push({ in: quantity, cost: unitCost(p.packCost, p.pack) });
  }
  /** Returns the line, so that a correction can say what really came. */
  received(p: Product, quantity: number, packCost: number, useBy: string) {
    const line: Event = { in: quantity, cost: unitCost(packCost, p.pack) };
    this.events.get(p.sku)!.push(line);
    const dates = this.dated.get(p.sku)!;
    dates.set(useBy, (dates.get(useBy) ?? 0) + quantity);
    return {
      correct: (really: number, reallyCost: number) => {
        dates.set(useBy, dates.get(useBy)! + really - line.in);
        line.in = really;
        line.cost = unitCost(reallyCost, p.pack);
      },
    };
  }
  /** Taken from the date given, or else from the earliest one on; then from what has no date. */
  out(p: Product, quantity: number, useBy?: string) {
    this.events.get(p.sku)!.push({ moved: -quantity });
    const dates = this.dated.get(p.sku)!;
    let left = quantity;
    for (const date of useBy ? [useBy] : [...dates.keys()].sort()) {
      const taken = Math.min(left, dates.get(date)!);
      dates.set(date, dates.get(date)! - taken);
      left -= taken;
    }
  }
  back(p: Product, quantity: number) {
    this.events.get(p.sku)!.push({ moved: quantity });
  }
  /** Read from the beginning every time: a corrected line counts as if typed right at once. */
  stock(p: Product) {
    let [quantity, average] = [0n, null as bigint | null];
    for (const e of this.events.get(p.sku)!) {
      if ("moved" in e) quantity += BigInt(e.moved);
      else {
        const came = BigInt(e.in);
        average = quantity <= 0n || average === null ? e.cost : divide(quantity * average + came * e.cost, quantity + came);
        quantity += came;
      }
    }
    return { quantity: Number(quantity), average: average!, value: Number(divide(quantity * average!, MICRO)) };
  }
  batches(p: Product) {
    return [...this.dated.get(p.sku)!].sort(([a], [b]) => (a < b ? -1 : 1));
  }
  value() {
    return ALL.reduce((sum, p) => sum + this.stock(p).value, 0);
  }
}
const book = new Book();
const sum = (numbers: number[]) => numbers.reduce((a, b) => a + b, 0);

/** "$27.00" -> 2700, "-$2.00" -> -200. */
function cents(text: string): number {
  const m = /(-)?[^\d-]*([\d,]+)(?:\.(\d{2}))?/.exec(text.replace(/\u2212/g, "-"));
  if (!m) throw new Error(`no amount in ${JSON.stringify(text)}`);
  return (m[1] ? -1 : 1) * (Number(m[2].replace(/,/g, "")) * 100 + Number(m[3] ?? 0));
}
const usd = (minor: number) => `$${(minor / 100).toFixed(2)}`;
const pieces = (n: number) => `${n} ${n === 1 ? "piece" : "pieces"}`;

// ---- the people and their screens --------------------------------------------------------------
let office: Page; // the manager's computer
let pocket: Page; // the manager's phone
let phone: Page; // the stock clerk's phone
let till: Page;
const contexts: BrowserContext[] = [];
const SMALL = { viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true };

async function newPage(browser: Browser, options: Parameters<Browser["newContext"]>[0] = {}): Promise<Page> {
  const context = await browser.newContext(options);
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
  page.on("dialog", (d) => void d.accept());
  return page;
}
type Print = { classes: string; html: string; text: string };
/** What was printed since the page was loaded, once there is anything; and the dialog is closed. */
async function printed(page: Page): Promise<Print> {
  const all = () => page.evaluate(() => (window as unknown as { __prints: Print[] }).__prints);
  await expect.poll(async () => (await all()).length).toBeGreaterThan(0);
  const last = (await all()).at(-1)!;
  await page.evaluate(() => void ((window as unknown as { __prints: Print[] }).__prints = []));
  return last;
}
const afterPrint = (page: Page) => page.evaluate(() => window.dispatchEvent(new Event("afterprint")));

async function signIn(page: Page, username: string, password: string) {
  await page.goto("/");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
}
const nav = (page: Page, name: string) => page.getByRole("navigation", { name: "Main" }).getByRole("link", { name, exact: true }).click();
/** The menu on a phone. */
async function menu(page: Page, name: RegExp) {
  await page.getByRole("button", { name: "Menu" }).click();
  await page.getByRole("dialog").getByRole("link", { name }).click();
}
const narrow = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
/** A scanner types fast and ends with Enter, wherever the focus is. */
const scan = (page: Page, code: string) => page.keyboard.type(`${code}\n`);

// ---- the till ----------------------------------------------------------------------------------
const basket = () => till.getByRole("table", { name: "Basket" });
async function approve(permission: string) {
  const dialog = till.getByRole("dialog", { name: "Supervisor approval" });
  await expect(dialog).toContainText(permission);
  await dialog.getByLabel("Supervisor username").fill("sup");
  await dialog.getByLabel("PIN", { exact: true }).fill(env("E2E_P4W_PIN_SUP"));
  await dialog.getByRole("button", { name: "Approve" }).click();
  await expect(dialog).toHaveCount(0);
}
async function ring(code: string, p: Product, quantity: number, price = p.price) {
  await till.getByLabel("Scan a barcode").fill(code);
  await till.getByLabel("Scan a barcode").press("Enter");
  await expect(basket().getByRole("row", { name: new RegExp(p.name) }).last()).toContainText(usd(price));
  if (quantity === 1) return;
  await till.keyboard.press("F3");
  const dialog = till.getByRole("dialog", { name: "Change quantity" });
  await dialog.getByLabel("Quantity", { exact: true }).fill(String(quantity));
  await dialog.getByRole("button", { name: "Set" }).click();
  await expect(dialog).toHaveCount(0);
}
/** Pays what is in the basket: with the credit note, or in cash to the cent. Returns the receipt. */
async function pay(total: number, note?: string): Promise<Print> {
  await expect(till.getByRole("group", { name: "Total" })).toContainText(usd(total));
  await till.keyboard.press("F12");
  const dialog = till.getByRole("dialog", { name: "Payment" });
  await dialog.getByRole("group", { name: "Payment method" }).getByRole("button", { name: note ? "Store credit" : "Cash", exact: true }).click();
  if (note) {
    await dialog.getByLabel("Card code", { exact: true }).fill(note);
    await dialog.getByRole("button", { name: "Check card" }).click();
    await expect(dialog.locator(".card-summary")).toContainText(usd(total));
  }
  await dialog.getByLabel("Amount", { exact: true }).fill((total / 100).toFixed(2));
  await dialog.getByRole("button", { name: "Add payment" }).click();
  await dialog.getByRole("button", { name: "Complete sale" }).click();
  await expect(dialog.getByRole("status")).toHaveText("Sale complete");
  const receipt = await printed(till);
  await afterPrint(till);
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(dialog).toHaveCount(0);
  book.sales.push({ total, credit: note ? total : 0 });
  return receipt;
}
async function sell(p: Product, quantity: number) {
  await ring(p.code, p, quantity);
  await pay(p.price * quantity);
  book.out(p, quantity);
}

// ---- what the books say, against the pages and the database ------------------------------------
/** Every product of the shop: quantity, average cost and dates in the database, and the Stock page. */
async function agrees() {
  for (const p of ALL) {
    const { quantity, average } = book.stock(p);
    expect(sql(`select quantity, avg_cost_micro from stock_balances b join products p on p.id = b.product_id where p.sku = '${p.sku}'`), `${p.sku}: quantity and average cost`)
      .toBe(`${quantity}|${average}`);
    expect(sql(`select expiry_date, quantity_remaining from stock_batches b join products p on p.id = b.product_id where p.sku = '${p.sku}' order by 1`), `${p.sku}: dates`)
      .toBe(book.batches(p).map((b) => b.join("|")).join("\n"));
  }
  await office.goto("/stock");
  for (const p of ALL) {
    const cells = office.getByRole("row").filter({ has: office.getByRole("button", { name: p.sku, exact: true }) }).getByRole("cell");
    const { quantity, average, value } = book.stock(p);
    await expect(cells.nth(2)).toHaveText(String(quantity));
    // shown with at least the cents of one piece
    expect(Math.abs(parseFloat((await cells.nth(3).innerText()).replace(/[^\d.]/g, "")) - Number(average) / 100 / Number(MICRO)), `${p.sku}: average cost on the page`).toBeLessThan(0.0051);
    expect(cents(await cells.nth(4).innerText()), `${p.sku}: value on the page`).toBe(value);
  }
}
const lastPath = (page: Page) => new URL(page.url()).pathname;

async function enterCount(page: Page, p: Product, quantity: number) {
  await scan(page, p.code);
  await expect(page.getByRole("form", { name: p.name })).toBeVisible();
  await page.getByLabel("How many pieces are here?").fill(String(quantity));
  await page.getByRole("button", { name: "Save", exact: true }).click();
  const row = page.getByRole("region", { name: "Counted so far" }).getByRole("row", { name: new RegExp(p.name) });
  await expect(row).toContainText(pieces(quantity));
  await expect(row).toContainText("Saved");
}
async function finishCount(page: Page) {
  await page.getByRole("button", { name: "I have finished counting" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Yes, finished" }).click();
}
async function updateStock(page: Page) {
  await page.getByRole("button", { name: "Update the stock", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Update the stock" }).click();
}

// The steps build on each other: one week, in order.
test.describe.configure({ mode: "serial", timeout: 60_000 });
test.beforeAll(async ({ browser }) => {
  office = await newPage(browser, { permissions: ["clipboard-read", "clipboard-write"] });
  pocket = await newPage(browser, SMALL);
  phone = await newPage(browser, SMALL);
  till = await newPage(browser);
});
test.afterAll(async () => {
  for (const c of contexts) await c.close();
});

let orderPath = "";
let orderNumber = "";
/** What went to the supplier: the lines, the sheet as it was printed and as it reads in the PDF, and the text. */
const sent = { lines: [] as { p: Product; packs: number }[], sheet: { classes: "", html: "", text: "" }, paper: "", message: "" };
const orderedOf = (product: Product) => sum(sent.lines.filter(({ p }) => p === product).map(({ p, packs }) => packs * p.pack));
/** What the clerk typed wrong. */
let mistyped: ReturnType<Book["received"]>;

test("0. the administrator imports the products and sets up the till; the cashier opens a shift", async () => {
  await signIn(till, "admin", env("E2E_P4W_ADMIN_PASSWORD"));
  await nav(till, "Import");
  const csv = ["sku,name,name:ar,category,brand,unit_type,tax_class,barcodes,price,status",
    ...ALL.map((p) => `${p.sku},${p.name},,${p.category},,each,STD,${p.code},${(p.price / 100).toFixed(2)},active`)].join("\n");
  await till.getByLabel("CSV file").setInputFiles({ name: "products.csv", mimeType: "text/csv", buffer: Buffer.from(`${csv}\n`) });
  await expect(till.getByText("The file is valid and ready to import.")).toBeVisible();
  await till.getByRole("button", { name: "Import", exact: true }).click();
  await expect(till.getByRole("heading", { name: "Import complete" })).toBeVisible();

  await nav(till, "Users");
  for (const [username, pin] of [["cashier", "E2E_P4W_PIN_CASHIER"], ["sup", "E2E_P4W_PIN_SUP"]]) {
    await till.getByRole("button", { name: `Set PIN for ${username}` }).click();
    const dialog = till.getByRole("dialog", { name: `Set PIN for ${username}` });
    await dialog.getByLabel("PIN").fill(env(pin));
    await dialog.getByRole("button", { name: "Save PIN" }).click();
    await expect(till.getByRole("status").filter({ hasText: `PIN saved for ${username}` })).toBeVisible();
  }
  await nav(till, "Checkout settings");
  const form = till.getByRole("form", { name: "Checkout settings" });
  await form.getByLabel("Idle lock (minutes)").fill("60");
  await form.getByRole("button", { name: "Add tender" }).click();
  await form.getByLabel("Tender kind 3", { exact: true }).selectOption({ label: "Store credit" });
  await form.getByLabel("Tender label (English) 3", { exact: true }).fill("Store credit");
  await form.getByLabel("Tender label (Arabic) 3", { exact: true }).fill("رصيد المتجر");
  await form.getByRole("button", { name: "Save settings" }).click();
  await expect(form.getByRole("status")).toHaveText("Settings saved");

  await nav(till, "Tills");
  await till.getByRole("button", { name: "New till" }).click();
  const newTill = till.getByRole("form", { name: "New till" });
  await newTill.getByLabel("Code").fill("T01");
  await newTill.getByLabel("Name").fill("Front till");
  await newTill.getByRole("button", { name: "Create till" }).click();
  await till.getByRole("button", { name: "Use this computer as till T01" }).click();
  await till.getByRole("dialog", { name: "Use this computer as till T01?" }).getByRole("button", { name: "Register this computer" }).click();
  await expect(till.getByRole("status").filter({ hasText: "This browser is now till T01" })).toBeVisible();
  await till.goto("/till");
  await till.getByLabel("Username").fill("cashier");
  await till.getByLabel("PIN", { exact: true }).fill(env("E2E_P4W_PIN_CASHIER"));
  await till.getByRole("button", { name: "Sign in" }).click();
  await till.getByLabel("Opening float").fill("100.00");
  await till.getByRole("button", { name: "Open shift" }).click();
  await expect(till.getByText(/Opening float \$100\.00/)).toBeVisible();
});

test("1. a manager adds a supplier and imports the supply file; dairy tracks expiry", async () => {
  await signIn(office, "manager", env("E2E_P4W_MANAGER_PASSWORD"));
  await nav(office, "Suppliers");
  await office.getByRole("link", { name: "New supplier" }).click();
  await office.getByLabel("Code", { exact: true }).fill("VALLEY");
  await office.getByLabel("Name", { exact: true }).fill(SUPPLIER);
  await office.getByLabel("Lead time in days").fill(String(LEAD_DAYS));
  await office.getByRole("button", { name: "Create supplier" }).click();
  await expect(office.getByRole("heading", { name: SUPPLIER })).toBeVisible();

  await nav(office, "Supply file");
  const csv = ["sku,supplier_code,supplier_sku,pack_size,pack_cost,case_barcode,preferred,min_level,reorder_level,track_expiry",
    ...ALL.map((p) => `${p.sku},VALLEY,V-${p.sku},${p.pack},${(p.packCost / 100).toFixed(2)},${p.box},yes,${p.min},${p.reorder},`)].join("\n");
  await office.getByLabel("CSV file").setInputFiles({ name: "supply.csv", mimeType: "text/csv", buffer: Buffer.from(`${csv}\n`) });
  await expect(office.getByRole("heading", { name: "What will change" })).toBeVisible();
  await office.getByRole("button", { name: "Import", exact: true }).click();
  await expect(office.getByRole("heading", { name: "Import complete" })).toBeVisible();

  await nav(office, "Categories");
  await office.getByLabel("Track expiry dates: Dairy").selectOption({ label: "Yes" });
  await office.getByRole("button", { name: "Save Dairy" }).click();
  await expect(office.getByText("Saved", { exact: true })).toBeVisible();

  await nav(office, "Suppliers");
  await office.getByRole("link", { name: "VALLEY" }).click();
  for (const p of ALL) {
    const offer = office.getByRole("row", { name: new RegExp(p.name) });
    await expect(offer).toContainText(usd(p.packCost));
    await expect(offer).toContainText(p.box);
  }
});

test("2. the opening count sets the stock", async () => {
  await nav(office, "Stock counts");
  await office.getByRole("link", { name: "New count" }).click();
  await office.getByRole("radio", { name: /The whole shop/ }).check();
  await office.getByRole("button", { name: "Start counting" }).click();
  await office.getByRole("radio", { name: "Shelf" }).check();
  for (const [p, quantity] of [[MILK, 80], [YOGURT, 12], [RICE, 10], [SOAP, 8]] as const) {
    await enterCount(office, p, quantity);
    book.opened(p, quantity);
  }
  await finishCount(office);
  await updateStock(office);
  await expect(office.getByText("Finished. The stock of 4 products was updated.")).toBeVisible({ timeout: 15_000 });
  expect(sql("select distinct movement_type from stock_movements")).toBe("opening_balance");
  await agrees();
});

test("3. a clerk counts with a phone, and a sale during the count is kept", async () => {
  await signIn(phone, "clerk", env("E2E_P4W_CLERK_PASSWORD"));
  await menu(phone, /^Stock counts$/);
  await phone.getByRole("link", { name: "New count" }).click();
  await phone.getByRole("radio", { name: /One category/ }).check();
  await phone.getByLabel("Category", { exact: true }).selectOption({ label: "Dairy" });
  await phone.getByRole("button", { name: "Start counting" }).click();
  await phone.getByRole("radio", { name: "Shelf" }).check();
  // One milk is missing; the yogurt is right.
  const found = book.stock(MILK).quantity - 1;
  await enterCount(phone, MILK, found);
  await phone.waitForTimeout(1500); // the sale is clearly after it
  await sell(MILK, 2);
  await enterCount(phone, YOGURT, book.stock(YOGURT).quantity);
  await finishCount(phone);
  await expect(phone.getByText("A manager checks the result now.")).toBeVisible();
  for (const text of [/Expected/, /missing/, /\$/]) await expect(phone.getByText(text)).toHaveCount(0);
  await narrow(phone);

  await signIn(pocket, "manager", env("E2E_P4W_MANAGER_PASSWORD"));
  await menu(pocket, /^Stock counts$/);
  await pocket.getByRole("link", { name: /^Review: SC-/ }).click();
  await expect(pocket.getByRole("row", { name: new RegExp(MILK.name) })).toContainText("1 piece missing");
  await expect(pocket.getByRole("row", { name: new RegExp(YOGURT.name) })).toContainText("✓ agrees");
  await narrow(pocket);
  await updateStock(pocket);
  await expect(pocket.getByText("Finished. The stock of 1 product was updated.")).toBeVisible({ timeout: 15_000 });
  book.out(MILK, 1);
  await agrees();
});

test("4. the till sells below the reorder level; an order is suggested, made, printed, copied and sent", async () => {
  await sell(MILK, 47);
  await sell(YOGURT, 3);
  const short = [MILK, YOGURT].map((p) => {
    const { quantity } = book.stock(p);
    expect(quantity).toBeLessThanOrEqual(p.reorder);
    // Nothing is on order, and no day has ended yet, so there are no sales figures: to the
    // minimum, and at least above the reorder level, in whole packs.
    return { p, packs: Math.ceil((Math.max(p.min, p.reorder + 1) - quantity) / p.pack) };
  });
  for (const p of [RICE, SOAP]) expect(book.stock(p).quantity).toBeGreaterThan(p.reorder);

  await nav(office, "Reorder suggestions");
  await expect(office.getByText("Not calculated yet. Press Refresh.")).toBeVisible();
  await office.getByRole("button", { name: "Refresh" }).click();
  const list = office.getByRole("listitem");
  for (const { p, packs } of short) {
    const item = list.filter({ hasText: p.sku });
    await expect(item).toContainText(`${book.stock(p).quantity} left`);
    await expect(item.getByLabel(/Packs/)).toHaveValue(String(packs));
  }
  for (const p of [RICE, SOAP]) await expect(list.filter({ hasText: p.sku })).toHaveCount(0);
  await office.getByRole("button", { name: "Create order (2 products)" }).click();
  await expect(office.getByText("The draft is ready. Check it and send it:")).toBeVisible();
  const link = office.getByRole("link", { name: /^PO-/ }).first();
  orderNumber = (await link.innerText()).trim();
  await link.click();
  await expect(office.getByRole("heading", { name: new RegExp(orderNumber) })).toBeVisible();
  orderPath = lastPath(office);

  sent.lines = short;
  const total = sum(short.map(({ p, packs }) => packs * p.packCost));
  await expect(office.locator(".order-total")).toContainText(usd(total));
  await office.getByRole("button", { name: "Send…" }).click();
  const send = office.getByRole("dialog", { name: "Send the order" });
  await expect(send.getByLabel("Show costs on the printed order")).not.toBeChecked();
  await send.getByRole("button", { name: "Print or save as PDF" }).click();
  sent.sheet = await printed(office);
  expect(sent.sheet.classes).toContain("printing-order");
  await office.emulateMedia({ media: "print" });
  const pdf = readPdf(await office.pdf({ preferCSSPageSize: true, printBackground: true }));
  await office.emulateMedia({ media: null });
  expect(pdf.pages).toHaveLength(1);
  expect(Math.abs(pdf.pages[0].widthPt - 210 * MM_PT)).toBeLessThan(1);
  sent.paper = pdf.text.replace(/\s+/g, "");
  await afterPrint(office);
  await send.getByRole("button", { name: "Copy as text" }).click();
  await expect(send.getByText("Copied. Paste it into a message to the supplier.")).toBeVisible();
  sent.message = await office.evaluate(() => navigator.clipboard.readText());

  await send.getByRole("button", { name: "Mark as sent" }).click();
  await expect(send).toHaveCount(0);
  await expect(office.getByText("Sent", { exact: true }).first()).toBeVisible();
  expect(sql(`select status, expected_date from purchase_orders where number = '${orderNumber}'`))
    .toBe(`sent|${sql("select (now() at time zone 'UTC')::date + " + LEAD_DAYS)}`);
  // What is on order counts: nothing is suggested twice.
  await nav(office, "Reorder suggestions");
  // Ordering took the products off the list already: only what is worked out anew counts.
  const [again] = await Promise.all([
    office.waitForResponse((r) => r.url().endsWith("/api/purchase-suggestions/refresh")),
    office.getByRole("button", { name: "Refresh" }).click(),
  ]);
  expect(await again.json()).toMatchObject({ suppliers: [], without_supplier: 0 });
  await expect(office.getByText("Nothing needs to be ordered")).toBeVisible();
  expect(sql("select count(*) from purchase_suggestions")).toBe("0");
});

test("5. what the supplier gets names the goods, and no costs", async () => {
  const { lines, sheet, paper, message } = sent;
  for (const { p, packs } of lines) {
    expect(paper).toContain(p.name.replace(/\s+/g, ""));
    expect(paper).toContain(`${packs}×${p.pack}pieces`);
    expect(message).toContain(`V-${p.sku} – ${p.name} – ${packs} × ${p.pack}`);
  }
  for (const text of [orderNumber, "MainStore"]) expect(paper).toContain(text);
  expect(message).toContain(orderNumber);
  const costs = [sum(lines.map(({ p, packs }) => packs * p.packCost)), ...lines.flatMap(({ p, packs }) => [p.packCost, packs * p.packCost])].map((c) => (c / 100).toFixed(2));
  for (const text of ["$", "USD", ...costs]) {
    expect(sheet.text).not.toContain(text);
    expect(paper).not.toContain(text);
    expect(message).not.toContain(text);
  }
  // They are there when the manager asks for them, so the check above looks for the right thing.
  await office.goto(orderPath);
  await office.getByRole("button", { name: "Print or copy" }).click();
  const again = office.getByRole("dialog", { name: "Print or copy the order" });
  await again.getByLabel("Show costs on the printed order").check();
  await again.getByRole("button", { name: "Print or save as PDF" }).click();
  const priced = await printed(office);
  await afterPrint(office);
  for (const text of costs) expect(priced.text).toContain(text);
});

/** The use-by date, typed as on the pack: day, month, year. */
async function typeDate(page: Page, date: string) {
  await page.getByLabel("Day", { exact: true }).pressSequentially(date.slice(8, 10) + date.slice(5, 7) + date.slice(2, 4));
}

test("6. a clerk receives part of it by scanning a case, with two dates; the connection drops once", async () => {
  await menu(phone, /^Deliveries$/);
  await phone.getByRole("link", { name: "Receive a delivery" }).click();
  await phone.getByRole("button", { name: `Receive ${orderNumber}` }).click();
  await expect(phone.getByLabel("Scan a barcode")).toBeFocused();
  const lines = phone.getByRole("region", { name: "Received so far" }).getByRole("row", { name: new RegExp(MILK.name) });

  // ---- one pack, good until tomorrow: the page asks whether that is right
  await scan(phone, MILK.box);
  await expect(phone.getByRole("form", { name: MILK.name })).toBeVisible();
  await expect(phone.getByLabel("How many packs")).toHaveValue("1");
  await typeDate(phone, TOMORROW);
  await phone.getByRole("button", { name: "Save line" }).click();
  await phone.getByRole("button", { name: "Save with this date" }).click();
  await expect(lines).toHaveCount(1);
  await expect(lines).toContainText("Saved");
  book.received(MILK, MILK.pack, MILK.packCost, TOMORROW);

  // ---- a second one with another date. Twelve came; 21 is typed. The answer gets lost
  const tries: { url: string; body: string | null }[] = [];
  await phone.route("**/lines/**", async (route) => {
    tries.push({ url: route.request().url(), body: route.request().postData() });
    if (tries.length > 1) return route.continue();
    await route.fetch(); // the server records it
    await route.abort("connectionreset");
  });
  await scan(phone, MILK.box);
  await phone.getByRole("button", { name: "New line with another date" }).click();
  await phone.getByRole("radio", { name: "Pieces" }).check();
  await phone.getByLabel("How many pieces").fill("21");
  await typeDate(phone, NEXT_WEEK);
  await phone.getByRole("button", { name: "Save line" }).click();
  await expect(lines).toHaveCount(2);
  await expect(lines.filter({ hasText: "21 pieces" })).toContainText("Saved", { timeout: 20_000 });
  await expect(phone.getByText(/not saved yet/i)).toHaveCount(0);
  expect(tries).toHaveLength(2);
  expect(tries[1]).toEqual(tries[0]);
  mistyped = book.received(MILK, 21, MILK.packCost, NEXT_WEEK);

  await narrow(phone);
  await expect(phone.locator("body")).not.toContainText("$"); // a clerk sees no costs
  await phone.getByRole("link", { name: "Check and finish" }).click();
  await expect(phone.getByRole("heading", { name: "Different from the order" })).toBeVisible();
  const different = phone.getByRole("table").first();
  await expect(different.getByRole("row", { name: new RegExp(MILK.name) })).toContainText(`${orderedOf(MILK) - MILK.pack - 21} pieces short`);
  await expect(different.getByRole("row", { name: new RegExp(YOGURT.name) })).toContainText(`${orderedOf(YOGURT)} pieces short`);
  await phone.getByRole("button", { name: "Finish delivery" }).click();
  await expect(phone.getByRole("dialog")).toContainText(`Order ${orderNumber} stays open`);
  await phone.getByRole("dialog").getByRole("button", { name: "Finish delivery" }).click();
  await expect(phone.getByRole("heading", { name: /Delivery GR-/ })).toBeVisible({ timeout: 15_000 });
  await expect(phone.locator("body")).not.toContainText("$");
  await narrow(phone);
  expect(sql("select count(*) from goods_receipt_lines")).toBe("2");
  await agrees();
});

test("7. a manager corrects the mistyped line; stock, average cost and order agree", async () => {
  // Some are sold before anyone notices.
  await sell(MILK, 5);
  const before = book.stock(MILK);
  await menu(pocket, /^Deliveries$/);
  await pocket.getByRole("link", { name: /GR-/ }).first().click();
  const line = pocket.getByRole("row", { name: new RegExp(MILK.name) }).filter({ hasText: "21 pieces" });
  await line.getByRole("button", { name: `Correct ${MILK.name}` }).click();
  const dialog = pocket.getByRole("dialog", { name: `Correct ${MILK.name}` });
  await dialog.getByLabel("Pieces that really came, good ones").fill("12");
  await dialog.getByLabel("Cost of one pack").fill("11.00");
  await dialog.getByLabel("Reason", { exact: true }).fill("12 came, not 21; the invoice says 11.00");
  await expect(dialog).toContainText("Stock goes down by 9 pieces");
  await narrow(pocket);
  await dialog.getByRole("button", { name: "Save the correction" }).click();
  await expect(pocket.getByText("The correction is saved.")).toBeVisible();
  mistyped.correct(12, 1100);
  const after = book.stock(MILK);
  expect(after.quantity).toBe(before.quantity - 9);
  expect(after.average).toBeGreaterThan(before.average); // so the cost is really checked below
  await narrow(pocket);
  await agrees();

  // ---- the order: of the milk 12 and 12 came, of the yogurt none
  await office.goto(orderPath);
  await expect(office.getByText("Partly received").first()).toBeVisible();
  const milk = office.getByRole("row", { name: new RegExp(MILK.name) });
  await expect(milk).toContainText(pieces(orderedOf(MILK)));
  await expect(milk).toContainText("24 pieces");
  await expect(milk).toContainText(`${pieces(orderedOf(MILK) - 24)} still to come`);
  await expect(office.getByRole("row", { name: new RegExp(YOGURT.name) })).toContainText(`${pieces(orderedOf(YOGURT))} still to come`);
});

test("8. the earliest date is sold first; goods get stickers of their own date, and expiring ones are thrown away", async () => {
  await sell(MILK, 2);
  // Seven of the twelve that expire tomorrow were sold, none of the others.
  const [first, second] = book.batches(MILK);
  expect([first, second]).toEqual([[TOMORROW, 5], [NEXT_WEEK, 12]]);
  await agrees();

  await menu(phone, /^Expiry dates/);
  const tomorrow = phone.getByRole("region", { name: "Tomorrow" });
  await expect(tomorrow).toContainText(MILK.name);
  await expect(tomorrow).toContainText("5 pieces left");
  // The stickers are for the later goods, so that selling them is not the same as the earliest first.
  const week = phone.getByRole("region", { name: "This week" });
  await expect(week).toContainText("12 pieces left");
  await week.getByRole("link", { name: /Reduce/ }).click();
  await expect(phone.getByText(`Current price: ${usd(MILK.price)} each`)).toBeVisible();
  await phone.getByLabel("Reduced price").fill("0.90");
  await phone.getByLabel("Number of stickers").fill("3");
  await phone.getByRole("button", { name: "Create and print" }).click();
  const codes = [...(await printed(phone)).html.matchAll(/sticker__digits" dir="ltr">(\d{13})</g)].map((m) => m[1]);
  expect(new Set(codes).size).toBe(3);
  await afterPrint(phone);

  for (const code of codes) await ring(code, MILK, 1, 90);
  await pay(3 * 90);
  book.out(MILK, 3, NEXT_WEEK);

  await phone.getByRole("link", { name: "Back to the expiry dates" }).click();
  await expect(week).toContainText("9 pieces left");
  await expect(tomorrow).toContainText("5 pieces left");
  await tomorrow.getByRole("button", { name: /Throw away/ }).click();
  const dialog = phone.getByRole("dialog");
  await expect(dialog.getByLabel("How many pieces")).toHaveValue("5");
  await dialog.getByLabel("How many pieces").fill("3");
  await dialog.getByRole("button", { name: "Throw away" }).click();
  await expect(phone.getByText(`Thrown away: 3 pieces of ${MILK.name}.`)).toBeVisible();
  book.out(MILK, 3, TOMORROW);
  await expect(tomorrow).toContainText("2 pieces left");
  expect(book.batches(MILK)).toEqual([[TOMORROW, 2], [NEXT_WEEK, 9]]);
  await agrees();
});

test("9. goods go back to the supplier", async () => {
  await nav(office, "Returned to suppliers");
  await office.getByRole("link", { name: "Return goods" }).click();
  await expect(office.getByRole("heading", { name: "Return goods" })).toBeVisible(); // the list has a Supplier field too
  await office.getByLabel("Supplier", { exact: true }).selectOption({ label: SUPPLIER });
  await scan(office, SOAP.code);
  await office.getByLabel(`Pieces: ${SOAP.name}`).fill("3");
  await office.getByLabel(`Reason: ${SOAP.name}`).fill("Leaking bottles");
  await scan(office, MILK.code);
  await office.getByLabel(`Pieces: ${MILK.name}`).fill("4");
  await office.getByLabel(`Reason: ${MILK.name}`).fill("Dented packs");
  // Not the earliest: two dates are there to choose from.
  const useBy = office.getByLabel(`Use by: ${MILK.name}`);
  await expect(useBy.locator("option")).toHaveCount(3);
  await useBy.selectOption({ index: 2 });
  await expect(useBy.locator("option:checked")).toContainText("9 pieces left");
  await office.getByLabel("Supplier's credit note number").fill("CN-77");
  await office.getByRole("button", { name: "Return to the supplier" }).click();
  await office.getByRole("dialog").getByRole("button", { name: "Return to the supplier" }).click();
  await expect(office.getByText("The return is recorded. The goods are out of the stock.")).toBeVisible();
  await expect(office.getByRole("heading", { name: /SR-/ })).toBeVisible();
  await expect(office.getByText("CN-77", { exact: true })).toBeVisible();
  expect(sql("select credit_note_number from supplier_returns")).toBe("CN-77");
  book.out(SOAP, 3);
  book.out(MILK, 4, NEXT_WEEK);
  await agrees();
});

/** Finds the sale by its receipt and asks for one soap back; the refund is not pressed yet. */
async function bringBack(receipt: string): Promise<Locator> {
  await till.keyboard.press("F9");
  const returns = till.getByRole("dialog", { name: "Returns" });
  await returns.getByLabel("Receipt code").fill(receipt);
  await returns.getByRole("button", { name: "Find sale" }).click();
  await returns.getByLabel(`Quantity to return: ${SOAP.name}`).fill("1");
  return returns;
}
async function refunded(returns: Locator, amount: number): Promise<Print> {
  await expect(returns.getByRole("status")).toHaveText("Refund recorded");
  expect(cents(await returns.getByTestId("return-refund").innerText())).toBe(amount);
  const slip = await printed(till);
  await afterPrint(till);
  await returns.getByRole("button", { name: "Done" }).click();
  await expect(returns).toHaveCount(0);
  return slip;
}
const noteOf = (slip: Print) => /receipt__credit-code"><span class="receipt__code" dir="ltr">([^<]+)</.exec(slip.html)?.[1];

test("10. a sale paid with store credit is refunded to store credit; cash needs a supervisor", async () => {
  // ---- two soaps come back without a receipt: the customer gets a credit note
  await till.keyboard.press("F9");
  const returns = till.getByRole("dialog", { name: "Returns" });
  await returns.getByRole("button", { name: "No receipt" }).click();
  await returns.getByLabel("Product name, SKU or barcode").fill("soap");
  await returns.getByRole("button", { name: new RegExp(SOAP.name) }).click();
  await returns.getByLabel(`Quantity to return: ${SOAP.name}`).fill("2");
  await returns.getByLabel("Refund method").selectOption({ label: "Store credit" });
  await returns.getByLabel("Reason").fill("Unwanted gift");
  await returns.getByRole("button", { name: "Refund" }).click();
  await approve("Refund without a receipt");
  const note = noteOf(await refunded(returns, 2 * SOAP.price));
  expect(note, "the credit note's code is printed").toBeTruthy();
  book.back(SOAP, 2);
  book.refunds.push({ total: 2 * SOAP.price, to: "credit", receipt: false });

  // ---- it pays for two others
  await ring(SOAP.code, SOAP, 2);
  const receipt = await pay(2 * SOAP.price, note);
  book.out(SOAP, 2);
  const code = /receipt__code" dir="ltr">([^<]+)</.exec(receipt.html)![1];

  // ---- one comes back: store credit is chosen already, and a new note is printed
  const first = await bringBack(code);
  await expect(first.getByLabel("Refund method").locator("option:checked")).toHaveText("Store credit");
  await expect(first.getByRole("list", { name: "Refund limits" })).toContainText(`Store credit: up to ${usd(2 * SOAP.price)}`);
  await expect(first.getByRole("list", { name: "Refund limits" })).toContainText("Cash: up to $0.00");
  await first.getByRole("button", { name: "Refund" }).click();
  await approve("Issue refunds");
  const second = noteOf(await refunded(first, SOAP.price));
  expect(second).toBeTruthy();
  expect(second).not.toBe(note);
  book.back(SOAP, 1);
  book.refunds.push({ total: SOAP.price, to: "credit", receipt: true });

  // ---- for the other the customer wants cash: not without a supervisor
  const other = await bringBack(code);
  await other.getByLabel("Refund method").selectOption({ label: "Cash" });
  await other.getByRole("button", { name: "Refund" }).click();
  const cash = "Refund gift cards, store credit or points in cash or to a bank card";
  const asked = till.getByRole("dialog", { name: "Supervisor approval" });
  await expect(asked).toContainText(cash);
  await asked.getByRole("button", { name: "Cancel" }).click();
  await expect(asked).toHaveCount(0);
  expect(sql("select count(*) from returns")).toBe(String(book.refunds.length));
  await other.getByRole("button", { name: "Refund" }).click();
  await approve(cash);
  expect(noteOf(await refunded(other, SOAP.price))).toBeUndefined();
  book.back(SOAP, 1);
  book.refunds.push({ total: SOAP.price, to: "cash", receipt: true });
  await agrees();
});

test("11. the drawer and the Z report balance, and the stock is worth the sum of its products", async () => {
  const sales = sum(book.sales.map((s) => s.total));
  const credit = sum(book.sales.map((s) => s.credit));
  const refunds = sum(book.refunds.map((r) => r.total));
  const toCash = sum(book.refunds.filter((r) => r.to === "cash").map((r) => r.total));
  const drawer = 10_000 + sales - credit - toCash;

  // ---- the cashier counts the drawer
  await till.getByRole("button", { name: "Close shift" }).click();
  await expect(till.getByRole("heading", { name: "Close shift" })).toBeVisible();
  await till.getByLabel("Counted total").fill((drawer / 100).toFixed(2));
  await till.getByRole("button", { name: "Close shift" }).click();
  await expect(till.getByRole("region", { name: "Shift result" })).toContainText(`Expected${usd(drawer)}Counted${usd(drawer)}Variance$0.00`);

  // ---- the Z report
  await nav(office, "Z report");
  await office.getByLabel("Till").selectOption({ label: "Whole store" });
  await expect(office.getByTestId("z-body")).toContainText("Whole store");
  const section = (name: string) => office.getByRole("region", { name, exact: true });
  const text = async (name: string, label: string) =>
    (await section(name).getByRole("row").filter({ has: office.getByRole("rowheader", { name: label, exact: true }) }).getByRole("cell").last().innerText()).trim();
  const amount = async (name: string, label: string) => cents(await text(name, label));
  const tender = async (name: string) => {
    const cells = section("Tenders").getByRole("row").filter({ has: office.getByRole("cell", { name, exact: true }) }).getByRole("cell");
    return { sales: cents(await cells.nth(1).innerText()), refunds: cents(await cells.nth(2).innerText()), net: cents(await cells.nth(3).innerText()) };
  };
  expect(Number(await text("Sales", "Count"))).toBe(book.sales.length);
  expect(await amount("Sales", "Total")).toBe(sales);
  expect(Number(await text("Refunds", "Count"))).toBe(book.refunds.length);
  expect(await amount("Refunds", "Total")).toBe(refunds);
  const [cash, note] = [await tender("Cash"), await tender("Store credit")];
  expect(cash).toEqual({ sales: sales - credit, refunds: toCash, net: sales - credit - toCash });
  expect(note).toEqual({ sales: credit, refunds: refunds - toCash, net: credit - (refunds - toCash) });
  expect(cash.net + note.net).toBe(sales - refunds);
  expect(await amount("Cash", "Expected")).toBe(drawer);
  expect(await amount("Cash", "Variance")).toBe(0);

  // ---- the stock: every movement of the week, and what it is worth
  await agrees();
  const shown = await office.getByRole("row").filter({ has: office.getByRole("button", { name: /^W-/ }) }).evaluateAll((rows) => rows.map((r) => (r as HTMLTableRowElement).cells[4].innerText));
  expect(shown).toHaveLength(ALL.length);
  expect(sum(shown.map(cents))).toBe(book.value());
  await expect(office.getByText(`Value of these ${ALL.length} products: ${usd(book.value())}`)).toBeVisible();
  expect(sql("select p.sku, m.movement_type, sum(m.quantity_delta) from stock_movements m join products p on p.id = m.product_id group by 1, 2 order by 1, 2")).toBe([
    "W-MILK|count_correction|-1", "W-MILK|expired|-3", "W-MILK|opening_balance|80", "W-MILK|receipt_correction|-9", "W-MILK|received|33", "W-MILK|sold|-59", "W-MILK|supplier_return|-4",
    "W-RICE|opening_balance|10",
    "W-SOAP|customer_return|4", "W-SOAP|opening_balance|8", "W-SOAP|sold|-2", "W-SOAP|supplier_return|-3",
    "W-YOG|opening_balance|12", "W-YOG|sold|-3",
  ].join("\n"));
});
