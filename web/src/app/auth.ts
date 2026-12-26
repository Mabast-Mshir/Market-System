import { createContext, useContext } from "react";

export type Store = {
  id: string;
  code: string;
  name: string;
  currency_code: string;
  currency_exponent: number;
  default_locale: string;
  prices_include_tax: boolean;
  timezone: string;
  /** "HH:MM" in the store's local time; the business day starts then. */
  business_day_cutoff?: string;
};

/** Shape of GET /api/auth/me (the route returns a bare dict, so it is not in schema.ts). */
export type Me = {
  id: string;
  username: string;
  display_name: string;
  role: string;
  permissions: string[];
  store: Store;
};

export type AuthValue = {
  me: Me | null;
  loading: boolean;
  /** The server has not said yet who is signed in, if anyone: it cannot be reached. */
  unreachable?: { retry: () => void } | null;
  can: (permission: string) => boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
};

export const AuthContext = createContext<AuthValue | null>(null);

export function useAuth(): AuthValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}
