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
