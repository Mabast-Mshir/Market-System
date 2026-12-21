import { screen } from "@testing-library/react";
import { beforeAll, expect, it, vi } from "vitest";
import { initI18n } from "../../i18n";
import { FakeServer, renderTill, SHIFT } from "./testUtils";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";

beforeAll(() => initI18n("en"));

it("till layout uses logical properties: class names snapshot, nothing physical", async () => {
  const server = new FakeServer();
  server.attach(vi.mocked(apiFetch));
  server.signedIn = true;
  server.shift = { ...SHIFT };
  const { container } = renderTill();
  await screen.findByRole("button", { name: "Cash movement" });
  const classes = [...new Set([...container.querySelectorAll("[class]")].flatMap((e) => [...e.classList]))].sort();
  expect(classes.filter((c) => /left|right/i.test(c))).toEqual([]);
  expect(classes).toMatchSnapshot();
});
