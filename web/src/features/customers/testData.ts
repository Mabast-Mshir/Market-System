export const CUSTOMER = {
  id: "0190a000-0000-7000-8000-000000000001", name: "Layla Hassan", phone: "07700 900111", email: "layla@example.com",
  card_code: "•••• ER77", marketing_consent: false, email_receipts: true, created_at: "2026-12-01T09:00:00Z",
  updated_at: "2026-12-01T09:00:00Z", deleted: false, deleted_at: null, created_store_id: "s1",
};
export const HISTORY = {
  items: [{ sale_id: "sale1", receipt_code: "R0001", occurred_at: "2026-12-10T10:00:00Z", total_minor: 1250 }],
  next_cursor: null,
};
export const POINTS = {
  balance: 250, next_cursor: null,
  entries: [
    { id: "e1", kind: "earned", points: 250, balance_after: 250, sale_id: "sale1", return_id: null, reason: null, created_at: "2026-12-10T10:00:00Z" },
  ],
};
