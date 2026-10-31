import { Link } from "react-router-dom";
import { useI18n } from "../i18n";
import { useTitle } from "../title";

export function NotFoundPage() {
  const { t } = useI18n();
  useTitle(t("pageNotFoundTitle"));
  return (
    <div className="detail-message">
      <h1>{t("pageNotFoundTitle")}</h1>
      <p>{t("pageNotFoundBody")}</p>
      <Link className="back-link" to="/">
        ← {t("backToList")}
      </Link>
    </div>
  );
}
