import { useTranslation } from "react-i18next";

/** In place of a page that failed to draw, in the back office and on the till: no technical details. */
export function PageFailed() {
  const { t } = useTranslation();
  return (
    <main className="login">
      <div className="card login__form" role="alert">
        <h1>{t("pageFailed.title")}</h1>
        <p>{t("pageFailed.text")}</p>
        <button type="button" className="btn btn--primary" onClick={() => window.location.reload()}>{t("pageFailed.reload")}</button>
      </div>
    </main>
  );
}
