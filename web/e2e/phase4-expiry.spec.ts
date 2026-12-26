// The morning round with a phone (360 × 740): what is past its date is thrown away while the
// server's answer gets lost, what expires tomorrow is reduced and one of it sold at the till, a
// broken one is scanned on the waste page. The batches and the stock are checked in the database
// at the end. Runs against the real API through scripts/e2e.sh (E2E_P4_*), after the goods-in spec
// and with data of its own. Requests are only cut or their answers dropped; none is answered by
// the test.
import { expect, test, type APIRequestContext, type Browser, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { randomInt, randomUUID } from "node:crypto";
import { MM_PT, readPdf } from "./pdf";

function env(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set; run this spec through scripts/e2e.sh`);
  return value;
}
const sql = (query: string) =>
  execFileSync("docker", ["exec", "-i", "sm-devdb", "psql", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", env("E2E_P4_DB")], { input: query }).toString().trim();

const CREAM = { sku: "X-CREAM", name: "Round cream 200 ml", code: "6001000009103", price: "2.00" };
const YOG = { sku: "X-YOG", name: "Round yogurt", code: "6001000009110", price: "1.00" };
const KEFIR = { sku: "X-KEFIR", name: "Round kefir", code: "6001000009127", price: "1.00" };
const CLERK_PW = randomUUID();
const CASHIER_PIN = String(randomInt(10_000_000, 99_999_999));

/** The shop's business day (UTC, cut-off 04:00) and the days around it. */
const day = (offset: number) => new Date(Date.now() - 4 * 3_600_000 + offset * 86_400_000).toISOString().slice(0, 10);

async function call<T>(api: APIRequestContext, method: string, path: string, data?: unknown): Promise<T> {
  const answer = await api.fetch(path, { method, data });
  if (!answer.ok()) throw new Error(`${method} ${path}: ${answer.status()} ${await answer.text()}`);
  return answer.status() === 204 ? (undefined as T) : ((await answer.json()) as T);
}

/** Two products with their batches, a stock clerk, and a till with its cashier. */
async function seed(browser: Browser) {
  const context = await browser.newContext();
  const api = context.request;
  await call(api, "POST", "/api/auth/login", { username: "admin", password: env("E2E_P4_ADMIN_PASSWORD") });
  const csv = ["sku,name,name:ar,category,brand,unit_type,tax_class,barcodes,price,status",
    ...[CREAM, YOG, KEFIR].map((p) => `${p.sku},${p.name},,Round,,each,STD,${p.code},${p.price},active`)].join("\n");
  const imported = await api.post("/api/catalogue/import?dry_run=false", { multipart: { file: { name: "round.csv", mimeType: "text/csv", buffer: Buffer.from(`${csv}\n`) } } });
  if (!imported.ok()) throw new Error(await imported.text());
  const idOf = (sku: string) => sql(`select id from products where sku = '${sku}'`);
  const [cream, yog, kefir] = [idOf(CREAM.sku), idOf(YOG.sku), idOf(KEFIR.sku)];
  await call(api, "PUT", `/api/products/${kefir}/supply`, { track_expiry: true });
  const supplier = await call<{ id: string }>(api, "POST", "/api/suppliers", { code: "ROUND", name: "Round Dairy", lead_time_days: 1, active: true });
  const receipt = randomUUID();
  await call(api, "PUT", `/api/goods-in/${receipt}`, { supplier_id: supplier.id, order_id: null });
  // The same yogurt with two dates: the sticker's goods are not those the till would take first.
  const lines = [[cream, 5, day(0)], [yog, 2, day(0)], [yog, 8, day(1)], [kefir, 3, day(30)]].map(([product_id, quantity, expiry_date]) => ({ id: randomUUID(), product_id, quantity, expiry_date }));
  for (const { id, ...line } of lines) await call(api, "PUT", `/api/goods-in/${receipt}/lines/${id}`, { version: 0, ...line });
  await call(api, "POST", `/api/goods-in/${receipt}/post`, { lines: lines.map(({ id }) => ({ id, version: 1 })) });
  // Two more kefirs were found, from before the shop wrote dates down.
  await call(api, "POST", "/api/stock/adjustments", { product_id: kefir, movement_type: "count_correction", quantity_delta: 2, reason: "Older stock", idempotency_key: randomUUID() });
  // Nobody receives goods past their date: these have been here for a while.
  sql(`update stock_batches set expiry_date = '${day(-2)}' where product_id = '${cream}'`);
  await call(api, "POST", "/api/users", { username: "clerk.round", display_name: "Rana Round", role_code: "stock_clerk", password: CLERK_PW });
  const cashier = await call<{ id: string }>(api, "POST", "/api/users", { username: "cashier.round", display_name: "Karim Till", role_code: "cashier", password: randomUUID() });
  await call(api, "PUT", `/api/users/${cashier.id}/pin`, { pin: CASHIER_PIN });
  const till = await call<{ id: string }>(api, "POST", "/api/tills", { code: "T77", name: "Round till" });
  const tillContext = await browser.newContext();
  await call(tillContext.request, "POST", "/api/auth/login", { username: "admin", password: env("E2E_P4_ADMIN_PASSWORD") });
  await call(tillContext.request, "POST", `/api/tills/${till.id}/register-device`);
  await context.close();
  return { cream, yog, kefir, tillContext };
}

type Print = { classes: string; html: string };
/** Keeps what is printed, and leaves it on the page as a print dialog does. */
const recordPrints = () => {
  const w = window as unknown as { __prints: Print[] };
  w.__prints = [];
  window.print = () => {
    w.__prints.push({ classes: document.body.className, html: document.querySelector('body > [id$="-print-root"]')?.innerHTML ?? "" });
  };
};
async function lastPrint(page: Page, count: number): Promise<Print> {
  const all = () => page.evaluate(() => (window as unknown as { __prints: Print[] }).__prints);
  await expect.poll(async () => (await all()).length).toBe(count);
  return (await all())[count - 1];
}
const afterPrint = (page: Page) => page.evaluate(() => window.dispatchEvent(new Event("afterprint")));
const group = (page: Page, name: string) => page.getByRole("region", { name });
const menu = async (page: Page, name: RegExp) => {
  await page.getByRole("button", { name: "Menu" }).click();
  await page.getByRole("dialog").getByRole("link", { name }).click();
};
const narrow = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);

test("the morning round: thrown away once, reduced, and sold from that batch", async ({ browser }) => {
  test.setTimeout(120_000);
  const { cream, yog, kefir, tillContext } = await seed(browser);
  const context = await browser.newContext({ viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true });
  await context.addInitScript(recordPrints);
  const phone = await context.newPage();
  phone.on("dialog", (d) => void d.accept());
  await phone.goto("/");
  await phone.getByLabel("Username").fill("clerk.round");
  await phone.getByLabel("Password").fill(CLERK_PW);
  await phone.getByRole("button", { name: "Sign in" }).click();

  // ---- the menu says that there is something to do
  await menu(phone, /^Expiry dates 3 batches need a look$/);
  const past = group(phone, "Past its date");
  await expect(past).toContainText(CREAM.name);
  await expect(past).toContainText("2 days ago");
  await expect(past.getByRole("link", { name: /Reduce/ })).toHaveCount(0);
  await expect(group(phone, "Today")).toContainText("2 pieces left");
  await expect(group(phone, "Tomorrow")).toContainText("8 pieces left");
  await expect(group(phone, "No date known")).toContainText("2 pieces without a known date");
  await narrow(phone);

  // ---- the list on paper
  await phone.getByRole("button", { name: "Print the list" }).click();
  const list = await lastPrint(phone, 1);
  expect(list.classes).toContain("printing-expiry");
  await phone.emulateMedia({ media: "print" });
  const pdf = readPdf(await phone.pdf({ preferCSSPageSize: true, printBackground: true }));
  await phone.emulateMedia({ media: null });
  expect(pdf.pages).toHaveLength(1);
  expect(Math.abs(pdf.pages[0].widthPt - 210 * MM_PT)).toBeLessThan(1);
  const paper = pdf.text.replace(/\s+/g, "");
  for (const text of [CREAM.name, YOG.name, "Tomorrow", "Thrown away", KEFIR.name, "Check the shelf"]) expect(paper).toContain(text.replace(/\s+/g, ""));
  await afterPrint(phone);

  // ---- the cream is thrown away; the server records it, and its answer gets lost
  const keys: unknown[] = [];
  await phone.route("**/stock/adjustments", async (route) => {
    keys.push(route.request().postDataJSON());
    if (keys.length > 1) return route.continue();
    await route.fetch();
    await route.abort("connectionreset");
  });
  await past.getByRole("button", { name: /Throw away/ }).click();
  const dialog = phone.getByRole("dialog");
  await expect(dialog.getByLabel("How many pieces")).toHaveValue("5");
  await expect(dialog.getByLabel("Expired")).toBeChecked();
  await dialog.getByRole("button", { name: "Throw away" }).click();
  await expect(dialog).toContainText("it is not recorded twice");
  await expect(dialog.getByLabel("How many pieces")).toBeDisabled();
  await dialog.getByRole("button", { name: "Close" }).click();
  await expect(phone.getByText(`${CREAM.name}, 5 pieces: no answer from the server`)).toBeVisible();
  await phone.getByRole("button", { name: `Send again: ${CREAM.name}` }).click();
  await dialog.getByRole("button", { name: "Send again" }).click();
  await expect(phone.getByText(new RegExp(`Thrown away: 5 pieces of ${CREAM.name}\\. Already recorded at`))).toBeVisible();
  await expect(past).toHaveCount(0);
  expect(keys).toHaveLength(2);
  expect(keys[1]).toEqual(keys[0]);

  // ---- one kefir without a date is past the one on its pack: the dated ones stay as they are
  await group(phone, "No date known").getByRole("button", { name: /Throw away/ }).click();
  await dialog.getByLabel("How many pieces").fill("1");
  await dialog.getByRole("button", { name: "Throw away" }).click();
  await expect(phone.getByText(`Thrown away: 1 piece of ${KEFIR.name}.`)).toBeVisible();
  await expect(group(phone, "No date known")).toContainText("1 piece without a known date");

  // ---- three of tomorrow's yogurts are reduced
  await group(phone, "Tomorrow").getByRole("link", { name: /Reduce/ }).click();
  await expect(phone.getByText(day(1).split("-").reverse().join("/"))).toBeVisible();
  const stickers = phone.getByLabel("Number of stickers");
  await expect(stickers).toHaveValue("8");
  await expect(phone.getByText("Current price: $1.00 each")).toBeVisible();
  await phone.getByLabel("Reduced price").fill("0.40");
  await stickers.fill("3");
  await narrow(phone);
  await phone.getByRole("button", { name: "Create and print" }).click();
  const code = /sticker__digits" dir="ltr">(\d{13})</.exec((await lastPrint(phone, 2)).html)![1];
  await afterPrint(phone);
  await expect(phone.getByRole("row", { name: new RegExp(YOG.name) })).toContainText("3 unsold");
  await phone.getByRole("link", { name: "Back to the expiry dates" }).click();
  // the other five have room, but not all eight again
  await group(phone, "Tomorrow").getByRole("link", { name: /Reduce/ }).click();
  await phone.getByLabel("Reduced price").fill("0.40");
  await expect(phone.getByText("Current price: $1.00 each")).toBeVisible();
  await phone.getByRole("button", { name: "Create and print" }).click();
  await expect(phone.getByRole("alert")).toContainText("3 of 8 already have stickers. Still without a sticker: 5.");
  await expect(stickers).toHaveValue("5");

  // ---- one of them is sold at the till
  const till = await tillContext.newPage();
  await till.addInitScript(recordPrints);
  await till.goto("/till");
  await till.getByLabel("Username").fill("cashier.round");
  await till.getByLabel("PIN", { exact: true }).fill(CASHIER_PIN);
  await till.getByRole("button", { name: "Sign in" }).click();
  await till.getByLabel("Opening float").fill("10.00");
  await till.getByRole("button", { name: "Open shift" }).click();
  await till.getByLabel("Scan a barcode").fill(code);
  await till.getByLabel("Scan a barcode").press("Enter");
  await expect(till.getByRole("table", { name: "Basket" })).toContainText("$0.40");
  await till.keyboard.press("F12");
  const pay = till.getByRole("dialog", { name: "Payment" });
  await pay.getByRole("group", { name: "Payment method" }).getByRole("button", { name: "Cash", exact: true }).click();
  await pay.getByLabel("Amount", { exact: true }).fill("0.40");
  await pay.getByRole("button", { name: "Add payment" }).click();
  await pay.getByRole("button", { name: "Complete sale" }).click();
  await expect(pay.getByRole("status")).toHaveText("Sale complete");

  // ---- on the way a broken one is found: scan, kind, date, reason
  await menu(phone, /^Waste$/);
  await expect(phone.getByRole("heading", { name: "Waste" })).toBeVisible();
  await phone.keyboard.type(`${YOG.code}\n`); // the focus is still on the menu's button
  await expect(phone.getByRole("form", { name: YOG.name })).toBeVisible();
  await expect(phone.getByLabel("How many pieces")).toHaveValue("1");
  await phone.getByLabel("Damaged").check();
  await phone.getByRole("group", { name: "Which date is on it?" }).getByRole("radio").first().check(); // today's: the earliest first
  await phone.getByLabel("Broken").check();
  await narrow(phone);
  await phone.getByRole("button", { name: "Record", exact: true }).click();
  await expect(phone.getByText(`Recorded as damaged: 1 piece of ${YOG.name}.`)).toBeVisible();
  await expect(phone.getByLabel("Scan a barcode")).toBeFocused();
  await menu(phone, /^Expiry dates 2 batches need a look$/);
  await expect(group(phone, "Today")).toContainText("1 piece left");
  await expect(group(phone, "Tomorrow")).toContainText("7 pieces left");

  // ---- the database
  const ids = `('${cream}','${yog}','${kefir}')`;
  expect(sql(`select p.sku, m.movement_type, m.quantity_delta, m.reason from stock_movements m join products p on p.id = m.product_id
      where m.product_id in ${ids} and m.movement_type <> 'received' order by m.occurred_at, m.id`))
    .toBe(["X-KEFIR|count_correction|2|Older stock", "X-CREAM|expired|-5|Past its date", "X-KEFIR|expired|-1|Past its date", "X-YOG|sold|-1|", "X-YOG|damaged|-1|Broken"].join("\n"));
  expect(sql(`select p.sku, b.expiry_date, b.quantity_remaining from stock_batches b join products p on p.id = b.product_id where b.product_id in ${ids} order by 1, 2`))
    .toBe([`X-CREAM|${day(-2)}|0`, `X-KEFIR|${day(30)}|3`, `X-YOG|${day(0)}|1`, `X-YOG|${day(1)}|7`].join("\n"));
  expect(sql(`select p.sku, b.quantity from stock_balances b join products p on p.id = b.product_id where b.product_id in ${ids} order by 1`))
    .toBe(["X-CREAM|0", "X-KEFIR|4", "X-YOG|8"].join("\n"));
  await context.close();
  await tillContext.close();
});
