/** As text, without the random ids: their digits could look like an amount or a card number. */
export const withoutIds = (value: unknown): string =>
  JSON.stringify(value).replace(/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/g, "");
