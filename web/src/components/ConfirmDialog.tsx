import { useTranslation } from "react-i18next";
import { Dialog } from "./Dialog";

/** Asks before an action that cannot be undone. */
export function ConfirmDialog({ title, message, confirm, onConfirm, onClose }: {
  title: string;
  message: string;
  confirm: string;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  return (
    <Dialog title={title} onClose={onClose}>
      <p>{message}</p>
      <div className="toolbar">
        <button
          type="button"
          className="btn btn--primary"
          onClick={() => {
            onClose();
            onConfirm();
          }}
        >
          {confirm}
        </button>
        <button type="button" className="btn" data-autofocus onClick={onClose}>
          {t("app.back")}
        </button>
      </div>
    </Dialog>
  );
}
