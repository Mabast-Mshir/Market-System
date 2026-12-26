import { useTranslation } from "react-i18next";
import { useExpiringCount } from "./useExpiringCount";

/** Beside the menu's entry: how many batches need a look. Nothing while it is none, or unknown. */
export function ExpiryBadge() {
  const { t } = useTranslation();
  const count = useExpiringCount().data?.count ?? 0;
  if (count === 0) return null;
  return (
    <>
      {" "}
      <span className="nav-badge" aria-hidden="true" dir="ltr">{count > 99 ? "99+" : count}</span>
      <span className="sr-only">{t("expiry.badge", { count })}</span>
    </>
  );
}
