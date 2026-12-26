// Goods-in on a phone in a stockroom with poor signal: a delivery received at 360 × 740 while the
// connection is cut, answers get lost, the page is loaded again and a colleague edits the same
// line; the clerk scans faster than the connection answers, removes a line, opens the delivery in a
// second tab and goes on while the delivery is being finished. Nothing may be lost or doubled, which is checked in the database at the end. Runs against
// the real API through scripts/e2e.sh (E2E_P4_*), with data of its own. Requests are only cut or
// their answers dropped; none is answered by the test.
import { expect, test, type APIRequestContext, type Browser, type Page, type Route } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";

function env(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set; run this spec through scripts/e2e.sh`);
  return value;
}
const sql = (query: string) =>
  execFileSync("docker", ["exec", "-i", "sm-devdb", "psql", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", env("E2E_P4_DB")], { input: query }).toString().trim();

const MILK = { sku: "G-MILK", name: "Goods-in milk 1 L", case: "16001000009018" };
const YOG = { sku: "G-YOG", name: "Goods-in yogurt" };
const RICE = { sku: "G-RICE", name: "Goods-in rice" };
const SOAP = { sku: "G-SOAP", name: "Goods-in soap", code: "6001000009028" };
const CLERK_PW = randomUUID();

async function call<T>(api: APIRequestContext, method: string, path: string, data?: unknown): Promise<T> {
  const answer = await api.fetch(path, { method, data });
  if (!answer.ok()) throw new Error(`${method} ${path}: ${answer.status()} ${await answer.text()}`);
  return answer.status() === 204 ? (undefined as T) : ((await answer.json()) as T);
}

/** Products, a supplier with its packs, a sent order and two stock clerks. */
async function seed(browser: Browser) {
  const context = await browser.newContext();
  const api = context.request;
  await call(api, "POST", "/api/auth/login", { username: "admin", password: env("E2E_P4_ADMIN_PASSWORD") });
  const product = (p: { sku: string; name: string }, unit_type: string) =>
    call<{ id: string }>(api, "POST", "/api/products", { sku: p.sku, name: { en: p.name }, unit_type, tax_class_code: "STD" });
  const [milk, yog, rice] = [await product(MILK, "each"), await product(YOG, "each"), await product(RICE, "weight")];
  const soap = await product(SOAP, "each");
  await call(api, "POST", `/api/products/${soap.id}/barcodes`, { code: SOAP.code });
  await call(api, "PUT", `/api/products/${yog.id}/supply`, { track_expiry: true });
  const supplier = await call<{ id: string }>(api, "POST", "/api/suppliers", { code: "STOCKROOM", name: "Stockroom Foods", lead_time_days: 1, active: true });
  const offer = (id: string, pack_size: number, extra = {}) =>
    call(api, "PUT", `/api/suppliers/${supplier.id}/products/${id}`, { pack_size, expected_updated_at: null, ...extra });
  await offer(milk.id, 24, { pack_cost_minor: 2400, case_barcode: MILK.case });
  await offer(yog.id, 12, { pack_cost_minor: 600 });
  await offer(rice.id, 25_000);
  const order = await call<{ id: string; number: string; updated_at: string }>(api, "POST", "/api/purchase-orders", {
    supplier_id: supplier.id, idempotency_key: randomUUID(),
    lines: [{ product_id: milk.id, packs: 4 }, { product_id: yog.id, packs: 2 }, { product_id: rice.id, packs: 1 }],
  });
  await call(api, "POST", `/api/purchase-orders/${order.id}/send`, { expected_updated_at: order.updated_at });
  for (const [username, display_name] of [["clerk.phone", "Paula Phone"], ["clerk.desk", "Dana Desk"]]) {
    await call(api, "POST", "/api/users", { username, display_name, role_code: "stock_clerk", password: CLERK_PW });
  }
  await context.close();
  return { order, milk, yog, rice };
}

async function signIn(page: Page, username: string) {
  page.on("dialog", (d) => void d.accept()); // the browser's question before a reload
  await page.goto("/");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(CLERK_PW);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
}
/** A scanner types fast and ends with Enter, wherever the focus is: outside the scan box only codes
 *  of eight digits or more are heard. */
const scan = (page: Page, code: string) => page.keyboard.type(`${code}\n`);
const row = (page: Page, name: string) => page.getByRole("region", { name: "Received so far" }).getByRole("row", { name: new RegExp(name) });

test("a delivery survives a cut connection, a reload and a colleague, and gets into stock once", async ({ browser }) => {
  test.setTimeout(120_000);
  const { order, milk, yog, rice } = await seed(browser);
  const phoneContext = await browser.newContext({ viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true });
  const deskContext = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const [phone, desk] = [await phoneContext.newPage(), await deskContext.newPage()];
  await signIn(phone, "clerk.phone");

  // ---- the order is chosen and the first case scanned
  await phone.getByRole("button", { name: "Menu" }).click();
  await phone.getByRole("dialog").getByRole("link", { name: "Deliveries" }).click();
  await phone.getByRole("link", { name: "Receive a delivery" }).click();
  await phone.getByRole("button", { name: `Receive ${order.number}` }).click();
  await expect(phone.getByLabel("Scan a barcode")).toBeFocused();
  // two cases, scanned faster than the slow connection answers
  const slow = async (route: Route) => {
    await new Promise((go) => setTimeout(go, 700));
    await route.continue();
  };
  await phone.route("**/stock/scan", slow);
  await scan(phone, MILK.case);
  await phone.waitForTimeout(400);
  await scan(phone, MILK.case);
  await phone.waitForTimeout(500); // the first answer comes just before the next scan
  await scan(phone, SOAP.code);
  await expect(phone.getByRole("form", { name: SOAP.name })).toBeVisible();
  await expect(phone.getByText(`${MILK.name}: 48 pieces added to the delivery`)).toBeVisible();
  await expect(row(phone, MILK.name)).toContainText("48 pieces");
  await expect(row(phone, MILK.name)).toContainText("Saved");
  // ---- a Bluetooth scanner types slowly and unevenly into the quantity: it is a scan all the same
  await phone.getByLabel("How many pieces").fill("5");
  await phone.waitForTimeout(600);
  for (const [i, c] of [...MILK.case].entries()) {
    await phone.keyboard.press(c);
    await phone.waitForTimeout(i % 3 === 0 ? 60 : 5);
  }
  await phone.keyboard.press("Enter");
  // leaving while it is looked up asks first
  await phone.getByRole("link", { name: "Check and finish" }).click();
  await expect(phone.getByRole("dialog")).toContainText("1 scan is still being looked up.");
  await phone.getByRole("button", { name: "Stay on this page" }).click();
  await expect(phone.getByText(`${MILK.name} is waiting. Finish ${SOAP.name} first.`)).toBeVisible();
  await expect(phone.getByLabel("How many pieces")).toHaveValue("5");
  await phone.unroute("**/stock/scan", slow);

  // ---- a line that should not be there is saved and removed again
  await phone.getByRole("button", { name: "Save line" }).click();
  await expect(row(phone, SOAP.name)).toContainText("Saved");
  await expect(phone.getByRole("heading", { name: `${MILK.name} is already on this delivery` })).toBeVisible();
  await phone.getByRole("button", { name: "Close" }).click();
  await phone.getByRole("button", { name: `Remove ${SOAP.name}` }).click();
  await phone.getByRole("dialog").getByRole("button", { name: "Remove" }).click();
  await expect(row(phone, SOAP.name)).toHaveCount(0);
  await expect(phone.getByLabel("Scan a barcode")).toBeFocused();
  const receiptId = phone.url().split("/").at(-1)!;

  // ---- what a person types, quickly, with digits and ended by Enter, is not a scan
  await phone.getByRole("button", { name: "Change Delivery note number" }).click();
  await phone.getByLabel("Delivery note number").pressSequentially("Leaking 12345678", { delay: 20 });
  await phone.keyboard.press("Enter");
  await expect(phone.getByText("Delivery note number: Leaking 12345678")).toBeVisible();
  await phone.getByLabel("Scan a barcode").click();

  // ---- the session ends in the middle of a line: after signing in it is still there
  await scan(phone, SOAP.code);
  await phone.getByLabel("How many pieces").fill("3");
  await phoneContext.clearCookies();
  await phone.waitForTimeout(600);
  await scan(phone, MILK.case);
  await phone.getByLabel("Username").fill("clerk.phone");
  await phone.getByLabel("Password").fill(CLERK_PW);
  await phone.getByRole("button", { name: "Sign in" }).click();
  await expect(phone.getByLabel("How many pieces")).toHaveValue("3");
  await expect(phone.getByText(/1 scan was lost before it was looked up/)).toBeVisible();
  await phone.getByRole("button", { name: "OK" }).click();
  await phone.getByRole("button", { name: "Close without saving" }).click();

  // ---- the connection goes: the work goes on
  await phoneContext.setOffline(true);
  await scan(phone, MILK.case);
  await expect(phone.getByText("From memory: no connection")).toBeVisible();
  await phone.getByRole("button", { name: "Add 1 pack (24 pieces)" }).click();
  await expect(row(phone, MILK.name)).toContainText("Not saved yet");
  await expect(row(phone, MILK.name)).toContainText("72 pieces");
  await phone.getByRole("region", { name: "Still to come" }).getByRole("button", { name: new RegExp(YOG.name) }).click();
  await phone.getByRole("button", { name: /All that is still to come/ }).click();
  const next = new Date(Date.now() + 90 * 86_400_000).toISOString();
  // The product's details could not be read, so the page does not know that a date is needed.
  const date = phone.getByRole("button", { name: "Add date" });
  if (await date.isVisible()) await date.click();
  await phone.getByLabel("Day").pressSequentially(next.slice(8, 10) + next.slice(5, 7) + next.slice(2, 4));
  await phone.getByRole("button", { name: "Save line" }).click();
  await expect(phone.getByText("2 lines not saved yet")).toBeVisible();

  // ---- the page loads again while nothing gets through; a colleague works on the same line
  // Meanwhile the supplier packs the milk by 12: what the phone remembers of the code is no longer so.
  sql(`update supplier_products set pack_size = 12 where product_id = '${milk.id}'`);
  const cut = (route: Route) => route.abort("connectionfailed");
  await phone.route("**/lines/**", cut);
  await phoneContext.setOffline(false);
  await phone.reload();
  await expect(phone.getByText("2 lines not saved yet")).toBeVisible();
  await expect(row(phone, YOG.name)).toContainText("24 pieces");
  await expect(row(phone, MILK.name)).toContainText(`Code ${MILK.case} is a pack of 12 pieces, not 24 pieces.`);
  await phone.getByRole("button", { name: "The line is right" }).click();
  await expect(row(phone, MILK.name)).not.toContainText("is a pack of 12");
  expect(await phone.evaluate(() => JSON.stringify({ ...sessionStorage }))).not.toMatch(/cost_minor|Stockroom/);
  // a second tab starts with a copy of what is pending, and must not use it
  const [twin] = await Promise.all([phoneContext.waitForEvent("page"), phone.evaluate(() => void window.open(location.href))]);
  await expect(twin.getByText(/open in another tab/)).toBeVisible();
  expect(await twin.evaluate(() => sessionStorage.length)).toBe(0);
  await twin.close();
  await signIn(desk, "clerk.desk");
  await desk.goto("/goods-in");
  await expect(desk.getByRole("row", { name: /Stockroom Foods/ })).toContainText("Paula Phone");
  await desk.getByRole("link", { name: /Continue: Stockroom Foods/ }).click();
  await desk.getByRole("button", { name: `Change ${MILK.name}` }).click();
  await desk.getByRole("button", { name: "Some are damaged" }).click();
  await desk.getByLabel("Damaged pieces, not put into stock").fill("2");
  await desk.getByRole("button", { name: "Save line" }).click();
  await expect(row(desk, MILK.name)).toContainText("2 pieces");
  await expect(row(desk, MILK.name)).toContainText("Saved");

  // ---- the signal is back, but the first answer about the yogurt gets lost
  await phone.unroute("**/lines/**", cut);
  const ids: string[] = [];
  await phone.route("**/lines/**", async (route) => {
    const body = route.request().postDataJSON() as { product_id: string };
    if (body.product_id !== yog.id) return route.continue();
    ids.push(route.request().url());
    if (ids.length > 1) return route.continue();
    await route.fetch(); // the server records it
    await route.abort("connectionreset");
  });
  await phone.getByRole("button", { name: "Try now" }).click();
  await expect(row(phone, MILK.name)).toContainText("A colleague changed this line");
  await expect(row(phone, YOG.name)).toContainText("Saved", { timeout: 15_000 });
  expect(ids).toHaveLength(2);
  expect(new Set(ids).size).toBe(1);

  // ---- finishing waits for the decision
  await phone.getByRole("link", { name: "Check and finish" }).click();
  await expect(phone.getByRole("button", { name: "Finish delivery" })).toBeDisabled();
  await phone.getByRole("link", { name: "Back to receiving" }).click();
  await phone.getByRole("button", { name: "Compare" }).click();
  await expect(phone.getByRole("dialog").getByRole("row", { name: /Damaged/ })).toContainText("2 pieces");
  await phone.getByRole("button", { name: "Save mine instead" }).click();
  await expect(row(phone, MILK.name)).toContainText("Saved");
  await expect(phone.getByText(/not saved yet|needs? your attention/i)).toHaveCount(0);

  // ---- finished once, though the answer is lost
  await phone.getByRole("link", { name: "Check and finish" }).click();
  await expect(phone.getByRole("row", { name: new RegExp(MILK.name) })).toContainText("24 pieces short");
  await expect(phone.getByRole("row", { name: new RegExp(YOG.name) })).toContainText("As ordered");
  let answer = () => {};
  const held = new Promise<void>((go) => (answer = go));
  await phone.route("**/post", async (route) => {
    await held;
    await route.fetch();
    await route.abort("connectionreset");
  });
  await phone.getByRole("button", { name: "Finish delivery" }).click();
  await expect(phone.getByRole("dialog")).toContainText(`Order ${order.number} stays open`);
  await phone.getByRole("dialog").getByRole("button", { name: "Finish delivery" }).click();
  // meanwhile the clerk goes back and scans on
  await phone.getByRole("link", { name: "Back to receiving" }).click();
  await expect(phone.getByText(/This delivery is being finished/)).toBeVisible();
  await scan(phone, SOAP.code);
  await expect(phone.getByText(`${SOAP.name} was not taken: the delivery is being finished.`)).toBeVisible();
  answer();
  await expect(phone.getByRole("heading", { name: /Delivery GR-/ })).toBeVisible({ timeout: 15_000 });
  expect(await phone.evaluate(() => sessionStorage.length)).toBe(0);
  expect(await phone.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);

  // ---- the database
  const ids_ = `('${milk.id}','${yog.id}','${rice.id}')`;
  expect(sql(`select p.sku, m.movement_type, m.quantity_delta from stock_movements m join products p on p.id = m.product_id where m.product_id in ${ids_} order by 1`))
    .toBe(["G-MILK|received|72", "G-YOG|received|24"].join("\n"));
  expect(sql(`select p.sku, b.quantity from stock_balances b join products p on p.id = b.product_id where b.product_id in ${ids_} and b.quantity <> 0 order by 1`))
    .toBe(["G-MILK|72", "G-YOG|24"].join("\n"));
  expect(sql(`select count(*), min(quantity_remaining), min(expiry_date) from stock_batches where product_id = '${yog.id}'`)).toBe(`1|24|${next.slice(0, 10)}`);
  expect(sql(`select p.sku, l.quantity, l.damaged_quantity from goods_receipt_lines l join products p on p.id = l.product_id where l.receipt_id = '${receiptId}' order by 1`))
    .toBe(["G-MILK|72|0", "G-YOG|24|0"].join("\n"));
  expect(sql(`select count(*) from goods_receipt_deleted_lines where receipt_id = '${receiptId}'`)).toBe("1");
  expect(sql(`select status from purchase_orders where id = '${order.id}'`)).toBe("partly_received");
  await phoneContext.close();
  await deskContext.close();
});
