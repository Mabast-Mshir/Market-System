// A stock count while the shop trades: two clerks with phones (360 × 740), one at the shelf and one
// in the stockroom. The till sells in between, also while an entry waits on a phone, the connection is cut and a page loaded again, an
// answer gets lost, a wrong product is taken out. Then the manager reviews it: a mistyped delivery
// is corrected before posting, what nobody found is set to zero, and what arrived meanwhile is
// spared. Stock, batches and movements are checked in the database at the end. Runs against the
// real API through scripts/e2e.sh (E2E_P4_*), after the expiry spec and with data of its own.
// Requests are only cut or their answers dropped; none is answered by the test.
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

const TEA = { sku: "K-TEA", name: "Counted tea", code: "6001000009202", box: "16001000009209" };
const COFFEE = { sku: "K-COFFEE", name: "Counted coffee", code: "6001000009219" };
const JAM = { sku: "K-JAM", name: "Counted jam", code: "6001000009226" };
const HONEY = { sku: "K-HONEY", name: "Counted honey", code: "6001000009233" };
const SOAP = { sku: "K-SOAP", name: "Counted soap", code: "6001000009240" };
const ALL = [TEA, COFFEE, JAM, HONEY, SOAP];
const PW = randomUUID();
const PIN = String(randomInt(10_000_000, 99_999_999));
const day = (offset: number) => new Date(Date.now() - 4 * 3_600_000 + offset * 86_400_000).toISOString().slice(0, 10);

async function call<T>(api: APIRequestContext, method: string, path: string, data?: unknown): Promise<T> {
  const answer = await api.fetch(path, { method, data });
  if (!answer.ok()) throw new Error(`${method} ${path}: ${answer.status()} ${await answer.text()}`);
  return answer.status() === 204 ? (undefined as T) : ((await answer.json()) as T);
}
type Line = { id: string; product_id: string; quantity: number; expiry_date: string | null; pack_size?: number; pack_cost_minor?: number };

async function seed(browser: Browser) {
  const admin = await browser.newContext();
  const api = admin.request;
  const signIn = (context: { request: APIRequestContext }) => call(context.request, "POST", "/api/auth/login", { username: "admin", password: env("E2E_P4_ADMIN_PASSWORD") });
  await signIn(admin);
  const csv = ["sku,name,name:ar,category,brand,unit_type,tax_class,barcodes,price,status",
    ...ALL.map((p) => `${p.sku},${p.name},,Counted goods,,each,STD,${p.code},1.00,active`)].join("\n");
  const imported = await api.post("/api/catalogue/import?dry_run=false", { multipart: { file: { name: "count.csv", mimeType: "text/csv", buffer: Buffer.from(`${csv}\n`) } } });
  if (!imported.ok()) throw new Error(await imported.text());
  const [tea, coffee, jam, honey, soap] = ALL.map((p) => sql(`select id from products where sku = '${p.sku}'`));
  const supplier = await call<{ id: string }>(api, "POST", "/api/suppliers", { code: "COUNTED", name: "Counted Foods", lead_time_days: 1, active: true });
  await call(api, "PUT", `/api/suppliers/${supplier.id}/products/${tea}`, { pack_size: 24, case_barcode: TEA.box, expected_updated_at: null });
  async function deliver(...lines: [string, number, number | null][]) {
    const receipt = randomUUID();
    await call(api, "PUT", `/api/goods-in/${receipt}`, { supplier_id: supplier.id, order_id: null });
    const sent = lines.map(([product_id, quantity, days]): Line => ({ id: randomUUID(), product_id, quantity, expiry_date: days === null ? null : day(days), pack_size: 1, pack_cost_minor: 50 }));
    for (const { id, ...line } of sent) await call(api, "PUT", `/api/goods-in/${receipt}/lines/${id}`, { version: 0, ...line });
    await call(api, "POST", `/api/goods-in/${receipt}/post`, { lines: sent.map(({ id }) => ({ id, version: 1 })) });
    return { receipt, line: sent[0].id };
  }
  const mistyped = await deliver([tea, 100, 200]); // 40 came
  await deliver([coffee, 30, 100], [jam, 5, 90]);
  for (const [username, display_name, role_code] of [["count.one", "Salma Shelf", "stock_clerk"], ["count.two", "Sami Store", "stock_clerk"], ["count.boss", "Badr Boss", "manager"]]) {
    await call(api, "POST", "/api/users", { username, display_name, role_code, password: PW });
  }
  const cashier = await call<{ id: string }>(api, "POST", "/api/users", { username: "cashier.count", display_name: "Karim Count", role_code: "cashier", password: randomUUID() });
  await call(api, "PUT", `/api/users/${cashier.id}/pin`, { pin: PIN });
  const till = await call<{ id: string }>(api, "POST", "/api/tills", { code: "T78", name: "Count till" });
  const tillContext = await browser.newContext();
  await signIn(tillContext);
  await call(tillContext.request, "POST", `/api/tills/${till.id}/register-device`);
  return {
    ids: { tea, coffee, jam, honey, soap }, tillContext, admin,
    honeyArrives: () => deliver([honey, 6, 60]),
    mend: () => call(api, "POST", `/api/goods-in/${mistyped.receipt}/lines/${mistyped.line}/correct`, { base_sequence: 0, quantity: 40, reason: "Typed 100, 40 came", idempotency_key: randomUUID() }),
  };
}

async function signIn(page: Page, username: string) {
  page.on("dialog", (d) => void d.accept()); // the browser's question before a reload
  await page.goto("/");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(PW);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
}
const openCounts = async (page: Page) => {
  await page.getByRole("button", { name: "Menu" }).click();
  await page.getByRole("dialog").getByRole("link", { name: "Stock counts" }).click();
};
/** A scanner types fast and ends with Enter, wherever the focus is. */
const scan = (page: Page, code: string) => page.keyboard.type(`${code}\n`);
const counted = (page: Page) => page.getByRole("region", { name: "Counted so far" });
const row = (page: Page, name: string, place = "") => counted(page).getByRole("row", { name: new RegExp(`${name}.*${place}`) });
const narrow = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
async function type(page: Page, name: string, quantity: string) {
  await expect(page.getByRole("form", { name })).toBeVisible();
  await page.getByLabel("How many pieces are here?").fill(quantity);
}

/** Cash, to the penny: everything here costs 1.00. */
async function sell(till: Page, product: { name: string; code: string }, times: number) {
  const basket = till.getByRole("table", { name: "Basket" });
  for (let i = 1; i <= times; i++) {
    await till.getByLabel("Scan a barcode").fill(product.code);
    await till.getByLabel("Scan a barcode").press("Enter");
    await expect(basket.getByRole("row", { name: new RegExp(product.name) })).toHaveCount(i);
  }
  await till.keyboard.press("F12");
  const pay = till.getByRole("dialog", { name: "Payment" });
  await pay.getByRole("group", { name: "Payment method" }).getByRole("button", { name: "Cash", exact: true }).click();
  await pay.getByLabel("Amount", { exact: true }).fill(`${times}.00`);
  await pay.getByRole("button", { name: "Add payment" }).click();
  await pay.getByRole("button", { name: "Complete sale" }).click();
  await expect(pay.getByRole("status")).toHaveText("Sale complete");
  await pay.getByRole("button", { name: "Done" }).click();
}

test("two phones count while the shop sells, and only what is really missing is corrected", async ({ browser }) => {
  test.setTimeout(150_000);
  const { ids, tillContext, admin, honeyArrives, mend } = await seed(browser);
  const small = { viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true };
  const [shelfContext, storeContext, bossContext] = [await browser.newContext(small), await browser.newContext(small), await browser.newContext(small)];
  const [shelf, store, boss] = [await shelfContext.newPage(), await storeContext.newPage(), await bossContext.newPage()];
  await signIn(shelf, "count.one");
  await signIn(store, "count.two");

  // ---- one starts the count of a category at the shelf, the other joins in the stockroom
  await openCounts(shelf);
  await shelf.getByRole("link", { name: "New count" }).click();
  await shelf.getByRole("radio", { name: /One category/ }).check();
  await shelf.getByLabel("Category", { exact: true }).selectOption({ label: "Counted goods" });
  await shelf.getByRole("button", { name: "Start counting" }).click();
  await expect(shelf.getByText("Where are you counting?")).toBeVisible();
  await expect(shelf.getByLabel("Scan a barcode")).toHaveCount(0);
  const countId = shelf.url().split("/").at(-1)!;
  await shelf.getByRole("radio", { name: "Shelf" }).check();
  await openCounts(store);
  await store.getByRole("row", { name: /Counted goods/ }).getByRole("link", { name: /^Count: SC-/ }).click();
  await store.getByRole("radio", { name: "Stockroom" }).check();

  // ---- ten on the shelf; then the till sells two of them
  await scan(shelf, TEA.code);
  await type(shelf, TEA.name, "10");
  await shelf.getByRole("button", { name: "Save", exact: true }).click();
  await expect(row(shelf, TEA.name)).toContainText("Saved");
  await narrow(shelf);
  const till = await tillContext.newPage();
  await till.goto("/till");
  await till.getByLabel("Username").fill("cashier.count");
  await till.getByLabel("PIN", { exact: true }).fill(PIN);
  await till.getByRole("button", { name: "Sign in" }).click();
  await till.getByLabel("Opening float").fill("10.00");
  await till.getByRole("button", { name: "Open shift" }).click();
  await sell(till, TEA, 2);

  // ---- thirty in the stockroom, piece by piece: a box and six; the next product saves them
  await store.getByLabel(/Count by scanning/).check();
  await scan(store, TEA.box);
  const tally = store.getByRole("region", { name: TEA.name });
  await expect(tally).toContainText("24 pieces");
  for (let i = 0; i < 7; i++) await scan(store, TEA.code);
  await expect(tally).toContainText("31 pieces");
  await store.getByRole("button", { name: "Take back 1 piece" }).click();
  await expect(tally).toContainText("30 pieces");
  await scan(store, COFFEE.code);
  await expect(row(store, TEA.name, "Stockroom")).toContainText("30 pieces");
  await expect(row(store, TEA.name, "Shelf")).toContainText("Salma Shelf");
  await store.getByLabel(/Count by scanning/).uncheck(); // the one coffee is saved too
  await expect(row(store, COFFEE.name)).toContainText("1 piece");
  await expect(row(store, COFFEE.name)).toContainText("Saved");

  // ---- the connection goes; the one coffee becomes twelve, and the page is loaded again
  await scan(store, COFFEE.code);
  await expect(store.getByText("Add to 1 piece, or replace?")).toBeVisible();
  await storeContext.setOffline(true);
  await store.getByLabel("How many pieces are here?").fill("12");
  await store.getByRole("button", { name: "Replace 1" }).click();
  await expect(row(store, COFFEE.name)).toContainText("Not saved yet");
  await expect(row(store, COFFEE.name)).toContainText("12 pieces");
  await expect(store.getByRole("button", { name: "I have finished counting" })).toBeDisabled();
  const cut = (route: { abort: (reason: string) => Promise<void> }) => route.abort("connectionfailed");
  await store.route("**/entries/**", cut);
  await storeContext.setOffline(false);
  await store.reload();
  await expect(row(store, COFFEE.name)).toHaveCount(1);
  await expect(row(store, COFFEE.name)).toContainText("Not saved yet");
  await expect(store.getByRole("radio", { name: "Stockroom" })).toBeChecked();
  await store.unroute("**/entries/**", cut);
  await store.getByRole("button", { name: "Try now" }).click();
  await expect(row(store, COFFEE.name)).toContainText("Saved");

  // ---- fifteen on the shelf, without a connection; one of them is sold before that arrives. Then
  // the server records them, and its answer gets lost
  const sent: string[] = [];
  let noSignal = true;
  await shelf.route("**/entries/*", async (route) => {
    if (route.request().method() !== "PUT") return route.continue();
    if (noSignal) return route.abort("connectionfailed"); // route.fetch below would get through all the same
    sent.push(route.request().url());
    if (sent.length > 1) return route.continue();
    await route.fetch();
    await route.abort("connectionreset");
  });
  await scan(shelf, COFFEE.code);
  await expect(shelf.getByText("In the stockroom: 12 pieces. That is kept.")).toBeVisible();
  await type(shelf, COFFEE.name, "15");
  await shelf.getByRole("button", { name: "Save", exact: true }).click();
  await expect(row(shelf, COFFEE.name, "Shelf")).toContainText("Not saved yet");
  await shelf.waitForTimeout(1500); // more than a request takes: the sale is clearly after it
  await sell(till, COFFEE, 1);
  noSignal = false;
  await shelf.getByRole("button", { name: "Try now" }).click();
  await expect(row(shelf, COFFEE.name, "Shelf")).toContainText("Saved", { timeout: 15_000 });
  expect([sent.length, new Set(sent).size]).toEqual([2, 1]);

  // ---- the soap was scanned by mistake; the other phone has some too, and no signal
  await store.route("**/entries/**", cut);
  await scan(store, SOAP.code);
  await type(store, SOAP.name, "2");
  await store.getByRole("button", { name: "Save", exact: true }).click();
  await expect(row(store, SOAP.name)).toContainText("Not saved yet");
  await store.waitForTimeout(1500); // counted clearly before it is taken out
  await scan(shelf, SOAP.code);
  await type(shelf, SOAP.name, "4");
  await shelf.getByRole("button", { name: "Save", exact: true }).click();
  await expect(row(shelf, SOAP.name)).toContainText("Saved");
  await shelf.getByRole("button", { name: `Take ${SOAP.name} out of this count` }).click();
  await shelf.getByRole("dialog").getByRole("button", { name: "Take out of this count" }).click();
  await expect(shelf.getByText(`${SOAP.name} is no longer in this count.`)).toBeVisible();
  await expect(row(shelf, SOAP.name)).toHaveCount(0);
  await store.unroute("**/entries/**", cut);
  await store.getByRole("button", { name: "Try now" }).click();
  await expect(row(store, SOAP.name)).toContainText(/This was taken out of the count at .*Your earlier count \(2 pieces\) was not used\./);
  await store.getByRole("button", { name: "I have noted it" }).click();
  await expect(row(store, SOAP.name)).toHaveCount(0);

  // ---- honey arrives; then the clerks are done, and are told nothing of what was expected
  await honeyArrives();
  await shelf.getByRole("button", { name: "I have finished counting" }).click();
  await shelf.getByRole("dialog").getByRole("button", { name: "Yes, finished" }).click();
  await expect(shelf.getByText("A manager checks the result now.")).toBeVisible();
  for (const text of [/Expected/, /missing/, /Difference/]) await expect(shelf.getByText(text)).toHaveCount(0);
  await narrow(shelf);

  // ---- the manager sees sixty teas missing, and corrects the delivery they were mistyped in
  await signIn(boss, "count.boss");
  await openCounts(boss);
  await boss.getByRole("row", { name: /Counted goods/ }).getByRole("link", { name: /^Review: SC-/ }).click();
  const found = (name: string) => boss.getByRole("table").first().getByRole("row", { name: new RegExp(name) });
  await expect(found(TEA.name)).toContainText("60 pieces missing");
  await expect(found(COFFEE.name)).toContainText("3 pieces missing"); // not 2: what was sold is no surplus
  await expect(found(SOAP.name)).toHaveCount(0);
  await mend();
  await boss.reload();
  await expect(found(TEA.name)).toContainText("✓ agrees");
  await expect(found(TEA.name)).toContainText("The records were corrected by 60 pieces less after the counting.");

  // ---- nobody found the jam; the honey arrived meanwhile and is spared
  await expect(boss.getByText("1 product was not counted, though its stock is not zero: 5 pieces.")).toBeVisible();
  await expect(boss.getByRole("row", { name: new RegExp(HONEY.name) })).toContainText("Some arrived since the count began");
  await boss.getByRole("button", { name: "Not found: set to zero" }).click();
  await expect(boss.getByRole("dialog")).toContainText("1 product was not found. Setting it to zero changes the stock by 5 pieces. Left out is 1 product that has to be counted by hand.");
  await boss.getByRole("dialog").getByRole("button", { name: "Not found: set to zero" }).click();
  await expect(boss.getByText("1 product will be zero when you update the stock. 1 product was left out.")).toBeVisible();
  await expect(found(JAM.name)).toContainText("5 pieces missing");
  await narrow(boss);
  await boss.getByRole("button", { name: "Update the stock", exact: true }).click();
  await expect(boss.getByRole("dialog")).toContainText("Update the stock of 2 products?Missing: \u2068-$4.00\u2069. Extra: \u2068$0.00\u2069. 1 product was not counted and stays as it is.");
  await boss.getByRole("dialog").getByRole("button", { name: "Update the stock" }).click();
  await expect(boss.getByText("Finished. The stock of 2 products was updated.")).toBeVisible({ timeout: 15_000 });
  await narrow(boss);

  // ---- on paper, for the files
  await boss.evaluate(() => void (window.print = () => {}));
  await boss.getByRole("button", { name: "Print the count" }).click();
  await expect(boss.locator("#count-print-root")).toBeAttached();
  await boss.emulateMedia({ media: "print" });
  const pdf = readPdf(await boss.pdf({ preferCSSPageSize: true, printBackground: true }));
  await boss.emulateMedia({ media: null });
  expect(pdf.pages).toHaveLength(1);
  expect(Math.abs(pdf.pages[0].widthPt - 210 * MM_PT)).toBeLessThan(1);
  const paper = pdf.text.replace(/\s+/g, "");
  for (const text of [COFFEE.name, JAM.name, "3 pieces missing", "Badr Boss"]) expect(paper).toContain(text.replace(/\s+/g, ""));
  for (const text of [TEA.name, "$"]) expect(paper).not.toContain(text.replace(/\s+/g, ""));

  // ---- the database
  const mine = `('${Object.values(ids).join("','")}')`;
  expect(sql(`select status from stock_counts where id = '${countId}'`)).toBe("posted");
  expect(sql(`select p.sku, m.movement_type, m.quantity_delta from stock_movements m join products p on p.id = m.product_id where m.product_id in ${mine} order by p.sku, m.id`)).toBe([
    "K-COFFEE|received|30", "K-COFFEE|sold|-1", "K-COFFEE|count_correction|-3", "K-HONEY|received|6", "K-JAM|received|5", "K-JAM|count_correction|-5",
    "K-TEA|received|100", ...(sql(`select count(*) from stock_movements where product_id = '${ids.tea}' and movement_type = 'sold'`) === "2" ? ["K-TEA|sold|-1", "K-TEA|sold|-1"] : ["K-TEA|sold|-2"]), "K-TEA|receipt_correction|-60",
  ].join("\n"));
  expect(sql(`select p.sku, b.quantity from stock_balances b join products p on p.id = b.product_id where b.product_id in ${mine} order by 1`))
    .toBe(["K-COFFEE|26", "K-HONEY|6", "K-JAM|0", "K-SOAP|0", "K-TEA|38"].join("\n"));
  expect(sql(`select p.sku, b.expiry_date, b.quantity_remaining from stock_batches b join products p on p.id = b.product_id where b.product_id in ${mine} order by 1`))
    .toBe([`K-COFFEE|${day(100)}|26`, `K-HONEY|${day(60)}|6`, `K-JAM|${day(90)}|0`, `K-TEA|${day(200)}|38`].join("\n"));
  expect(sql(`select p.sku, e.area, e.quantity from stock_count_entries e join products p on p.id = e.product_id where e.count_id = '${countId}' and e.replaced_at is null order by 1, 2`))
    .toBe(["K-COFFEE|shelf|15", "K-COFFEE|stockroom|12", "K-JAM|shelf|0", "K-TEA|shelf|10", "K-TEA|stockroom|30"].join("\n"));
  expect(sql(`select count(*) from stock_count_claims where count_id = '${countId}'`)).toBe("0");
  for (const context of [shelfContext, storeContext, bossContext, tillContext, admin]) await context.close();
});
