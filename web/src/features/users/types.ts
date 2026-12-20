import type { TFunction } from "i18next";

/** Shapes of GET/POST/PATCH /api/users and GET /api/roles (the routes return bare dicts). */
export type AdminUser = {
  id: string;
  username: string;
  display_name: string;
  role: string;
  is_active: boolean;
  locked: boolean;
};

export type AdminRole = { code: string; name: string; permissions: string[] };

export const MIN_PASSWORD_LENGTH = 10;

/** Display name of a role: translated for the shipped roles, else the name the server gave. */
export function roleLabel(t: TFunction, code: string, name?: string): string {
  return t(`roleNames.${code}`, { defaultValue: name ?? code });
}
