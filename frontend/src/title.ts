import { useEffect } from "react";
import { useI18n } from "./i18n";

// The tab title on client-side navigation, matching what the server sets on page
// load. null: the home page's title; undefined: leave it (e.g. while loading).
export function useTitle(title: string | null | undefined) {
  const { t } = useI18n();
  const home = `LLM-Lesung – ${t("homeTitle")}`;
  useEffect(() => {
    if (title !== undefined) document.title = title === null ? home : `${title} · LLM-Lesung`;
  }, [title, home]);
}
