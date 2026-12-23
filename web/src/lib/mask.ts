/**
 * A card, member or scanned code as the web shows it, like the server's mask_code: four bullets,
 * a space and the last 4 characters.
 */
export const maskCode = (code: string): string => `•••• ${code.slice(-4)}`;
