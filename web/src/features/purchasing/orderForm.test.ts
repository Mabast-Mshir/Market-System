import { describe, expect, it } from "vitest";
import { offer } from "../suppliers/testData";
import { bodyOf, costText, draftOf, holds, isValid, lineOfOffer, lineOfProduct, orderTotal, readLine, rebase, shownAs } from "./orderForm";
import { order, orderLine, rice } from "./testData";

const milk = lineOfOffer(offer());

describe("a line of the form", () => {
  it("shows the known cost only for the pack it is the cost of", () => {
    expect(costText(milk, 2)).toBe("10.00");
    expect(costText({ ...milk, pack: "12" }, 2)).toBe("");
    expect(costText({ ...milk, pack: "12", cost: "5" }, 2)).toBe("5");
  });
  it("reads numbers of both scripts, and refuses what is out of range", () => {
    expect(readLine({ ...milk, packs: "٣" }, 2).packs).toBe(3);
    for (const packs of ["", "0", "1.5", "-1", "100001", "6001234567890"]) expect(readLine({ ...milk, packs }, 2).packs, packs).toBeNull();
    expect(isValid(readLine({ ...milk, cost: "1.234" }, 2), true)).toBe(false);
    expect(isValid(readLine({ ...milk, cost: "" }, 2), true)).toBe(true);
    expect(isValid(readLine(lineOfProduct({ id: "p", sku: "X", name: {}, unit_type: "each" }), 2), true)).toBe(false);
  });
  it("adds up nothing when one cost is unknown", () => {
    expect(orderTotal([{ packs: 3, cost: 600 }, { packs: 2, cost: 1000 }])).toBe(3800);
    expect(orderTotal([{ packs: 3, cost: 600 }, { packs: 2, cost: null }])).toBeNull();
    expect(orderTotal([{ packs: 100_000, cost: 10 ** 12 }])).toBeNull(); // not exact any more
  });
});

describe("a draft", () => {
  it("is unchanged as read, and a cost is sent only with costs.view", () => {
    const draft = draftOf(order());
    expect(bodyOf(draft, true, 2)).toEqual({
      supplier_id: "v1", expected_date: "2026-12-28", notes: null,
      lines: [{ product_id: "p1", packs: 3, pack_size: 12, pack_cost_minor: 600 }, { product_id: "p2", packs: 2, pack_size: 5000, pack_cost_minor: 1000 }],
    });
    expect(JSON.stringify(bodyOf(draft, false, 2))).not.toContain("cost");
    // removed and added again at another cost is a change, although nothing was typed
    const again = { ...draft, lines: [lineOfOffer(offer({ pack_size: 12, pack_cost_minor: 700 })), draft.lines[1]] };
    again.lines[0].packs = "3";
    expect(shownAs(again, 2)).not.toBe(shownAs(draft, 2));
  });
  it("is known to be stored already, whoever stored it", () => {
    const body = bodyOf(draftOf(order()), true, 2);
    expect(holds(order({ updated_at: "2026-12-20T09:00:00Z" }), body)).toBe(true);
    expect(holds(order({ lines: [orderLine({ pack_cost_minor: null }), rice()] }), body)).toBe(false);
    expect(holds(order({ lines: [orderLine({ packs: 4 }), rice()] }), body)).toBe(false);
    expect(holds(order({ lines: [orderLine()] }), body)).toBe(false);
    expect(holds(order({ notes: "x" }), body)).toBe(false);
  });
  it("takes the pack sizes of a newer version from it without costs.view", () => {
    const now = order({ lines: [orderLine({ pack_size: 24, pack_cost_minor: null })] });
    const mine = { ...draftOf(order()), lines: draftOf(order()).lines.map((ln) => ({ ...ln, packs: "9" })) };
    expect(bodyOf(rebase(mine, now, false), false, 2).lines).toEqual([
      { product_id: "p1", packs: 9, pack_size: 24 }, { product_id: "p2", packs: 9, pack_size: 5000 },
    ]);
    expect(rebase(mine, now, true)).toBe(mine);
  });
});
