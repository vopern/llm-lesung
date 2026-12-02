// Minimal i18n for UI chrome only. Data (bill titles, findings, statuses)
// always stays German — intentional, matching the reference site.
import { createContext, useContext } from "react";

export type Lang = "de" | "en";

export type StringKey =
  | "subtitle"
  | "homeTitle"
  | "navBills"
  | "navAbout"
  | "navHighlights"
  | "highlightsTitle"
  | "highlightsIntro"
  | "highlightsToFinding"
  | "highlightsFindingGone"
  | "highlightsEarlier"
  | "highlightsAnalyzedAt"
  | "highlightsMedia"
  | "highlightsEmpty"
  | "riskHigh"
  | "riskMedium"
  | "riskLow"
  | "likelihoodCertain"
  | "likelihoodLikely"
  | "likelihoodUnlikely"
  | "impactMajor"
  | "impactModerate"
  | "impactMinor"
  | "notAnalyzed"
  | "zeroFindings"
  | "statAnalyzed"
  | "statVerfassung"
  | "statVerfassungSub"
  | "allStatuses"
  | "endedStatuses"
  | "searchPlaceholder"
  | "colNumber"
  | "colTitle"
  | "colStatus"
  | "colFindings"
  | "colLastStep"
  | "prev"
  | "next"
  | "rangeOf"
  | "pages"
  | "emptyState"
  | "noMatches"
  | "loading"
  | "errorGeneric"
  | "notFoundTitle"
  | "notFoundBody"
  | "pageNotFoundTitle"
  | "pageNotFoundBody"
  | "backToList"
  | "pdfLink"
  | "initiator"
  | "status"
  | "date"
  | "worstFinding"
  | "runDate"
  | "runSelect"
  | "runCurrent"
  | "runHeading"
  | "runOlder"
  | "summaryHeading"
  | "findingsHeading"
  | "noFindings"
  | "quotePage"
  | "quoteContext"
  | "constitutionalHeading"
  | "constitutionalNote"
  | "exploitsHeading"
  | "exploitsExperimental"
  | "exploitsNote"
  | "noExploits"
  | "exploitActor"
  | "exploitSteps"
  | "exploitGain"
  | "exploitMissing"
  | "exploitSeverity"
  | "exploitEffort"
  | "methodHeading"
  | "methodPromptVersion"
  | "methodModel"
  | "methodAnalyzedAt"
  | "methodDocuments"
  | "methodDocumentsAmended"
  | "docTypeGesetzentwurf"
  | "docTypeBeschlussempfehlung"
  | "relatedNotAnalyzed"
  | "feedbackQuestion"
  | "feedbackUp"
  | "feedbackDown"
  | "feedbackPlaceholder"
  | "feedbackHint"
  | "feedbackSend"
  | "feedbackCancel"
  | "feedbackThanks"
  | "feedbackError"
  | "disclaimer"
  | "footer"
  | "evalLink"
  | "privacyLink"
  | "evalTitle"
  | "evalReports"
  | "evalNoReports";

const de: Record<StringKey, string> = {
  subtitle: "Gibt KI nützliche Hinweise auf Fehler in Gesetzentwürfen?",
  homeTitle: "KI-Hinweise auf vermeidbare Fehler in Gesetzentwürfen",
  navBills: "Gesetzentwürfe",
  navAbout: "Info",
  navHighlights: "Fundstücke",
  highlightsTitle: "Fundstücke",
  highlightsIntro:
    "Ausgewählte Befunde.",
  highlightsToFinding: "Zum Befund",
  highlightsFindingGone: "Die Analyse wurde seither erneuert; dieser Befund ist darin nicht mehr enthalten.",
  highlightsEarlier: "Der Befund stammt aus einer früheren Analyse vom",
  highlightsAnalyzedAt: "Analyse vom",
  highlightsMedia: "Berichterstattung",
  highlightsEmpty: "Noch keine Fundstücke.",
  riskHigh: "Hoch",
  riskMedium: "Mittel",
  riskLow: "Niedrig",
  likelihoodCertain: "Wirkung sehr wahrscheinlich",
  likelihoodLikely: "Wirkung wahrscheinlich",
  likelihoodUnlikely: "Wirkung unwahrscheinlich",
  impactMajor: "große Tragweite",
  impactModerate: "mittlere Tragweite",
  impactMinor: "geringe Tragweite",
  notAnalyzed: "nicht analysiert",
  zeroFindings: "keine Befunde",
  statAnalyzed: "analysiert",
  statVerfassung: "Verfassungsrisiko",
  statVerfassungSub: "zählt nicht zum Schweregrad",
  allStatuses: "Alle Status",
  endedStatuses: "Ohne Gesetz beendet",
  searchPlaceholder: "Titel oder Drucksache durchsuchen …",
  colNumber: "Nummer",
  colTitle: "Titel",
  colStatus: "Status",
  colFindings: "Befunde",
  colLastStep: "Letzter Vorgang",
  prev: "Zurück",
  next: "Weiter",
  rangeOf: "von",
  pages: "Seiten",
  emptyState: "Noch keine Analysen — Pipeline ausführen.",
  noMatches: "Keine Gesetzentwürfe für diese Auswahl.",
  loading: "Wird geladen …",
  errorGeneric: "Fehler beim Laden der Daten.",
  notFoundTitle: "Gesetzentwurf nicht gefunden",
  notFoundBody: "Dieser Gesetzentwurf existiert nicht oder wurde entfernt.",
  pageNotFoundTitle: "Seite nicht gefunden",
  pageNotFoundBody: "Unter dieser Adresse gibt es keine Seite.",
  backToList: "Zurück zur Übersicht",
  pdfLink: "Drucksache als PDF",
  initiator: "Urheber",
  status: "Status",
  date: "Datum",
  worstFinding: "Schwerster Befund",
  runDate: "Analyse vom",
  runSelect: "Analyse wählen",
  runCurrent: "aktuell",
  runHeading: "Analyse",
  runOlder: "ältere Analyse",
  summaryHeading: "Gesamteinschätzung",
  findingsHeading: "Befunde",
  quotePage: "Seite",
  quoteContext: "Im Kontext",
  constitutionalHeading: "Verfassungsrisiko und Kompetenz",
  constitutionalNote:
    "Diese Befunde werden ausgewiesen, zählen aber nicht zum Schweregrad.",
  exploitsHeading: "Missbrauchsszenarien",
  exploitsExperimental: "Experimentell",
  exploitsNote:
    "Ein zweiter Durchlauf sucht nach Missbrauchsmöglichkeiten: Welche Schlupflöcher könnte jemand ausnutzen, auch wenn der Entwurf handwerklich fehlerfrei ist? Die Szenarien sind ungeprüft und zählen nicht zum Schweregrad.",
  noExploits: "Keine Missbrauchsszenarien gefunden.",
  exploitActor: "Akteur",
  exploitSteps: "Vorgehen",
  exploitGain: "Vorteil",
  exploitMissing: "Fehlende Absicherung",
  exploitSeverity: "Schwere",
  exploitEffort: "Aufwand",
  noFindings: "Keine konkreten Befunde.",
  methodHeading: "Methodik",
  methodPromptVersion: "Prompt-Version",
  methodModel: "Modell",
  methodAnalyzedAt: "Analysiert am",
  methodDocuments: "Analysierte Dokumente",
  methodDocumentsAmended:
    "Die Befunde beziehen sich auf den Entwurf in der Fassung der Beschlussempfehlung.",
  docTypeGesetzentwurf: "Gesetzentwurf",
  docTypeBeschlussempfehlung: "Beschlussempfehlung",
  relatedNotAnalyzed: "in der Analyse nicht berücksichtigt",
  feedbackQuestion: "Stimmt das?",
  feedbackUp: "Trifft zu",
  feedbackDown: "Trifft nicht zu",
  feedbackPlaceholder: "Anmerkung (optional)",
  feedbackHint:
    "Gespeichert werden Ihre Bewertung und Ihr Text, ohne Angaben zu Ihrer Person. Bitte keine personenbezogenen Daten eintragen.",
  feedbackSend: "Senden",
  feedbackCancel: "Abbrechen",
  feedbackThanks: "Danke, die Rückmeldung ist gespeichert.",
  feedbackError: "Senden fehlgeschlagen. Bitte die Seite neu laden.",
  disclaimer:
    "Die Befunde stammen von einem Sprachmodell. Sie sind ungeprüft und können falsch oder unvollständig sein. Dies ist ein Experiment im maschinellen Lesen: keine Autorität, keine Rechtsberatung und keine politische Empfehlung.",
  footer:
    "Datenquelle: Deutscher Bundestag – DIP · Kein offizielles Angebot des Bundestags",
  evalLink: "Evaluierung",
  privacyLink: "Datenschutz",
  evalTitle: "Evaluierung der Analyse-Pipeline",
  evalReports: "Berichte",
  evalNoReports: "Noch keine Berichte veröffentlicht.",
};

const en: Record<StringKey, string> = {
  subtitle: "Does AI give useful hints on errors in draft bills?",
  homeTitle: "AI hints at avoidable errors in draft bills",
  navBills: "Draft bills",
  navAbout: "About",
  navHighlights: "Highlights",
  highlightsTitle: "Highlights",
  highlightsIntro:
    "A hand-picked selection of findings.",
  highlightsToFinding: "Go to finding",
  highlightsFindingGone: "The analysis has since been replaced; this finding is no longer in it.",
  highlightsEarlier: "This finding is from an earlier analysis of",
  highlightsAnalyzedAt: "Analysis of",
  highlightsMedia: "Coverage",
  highlightsEmpty: "No highlights yet.",
  riskHigh: "High",
  riskMedium: "Medium",
  riskLow: "Low",
  likelihoodCertain: "effect very likely",
  likelihoodLikely: "effect likely",
  likelihoodUnlikely: "effect unlikely",
  impactMajor: "major impact",
  impactModerate: "moderate impact",
  impactMinor: "minor impact",
  notAnalyzed: "not analyzed",
  zeroFindings: "no findings",
  statAnalyzed: "analyzed",
  statVerfassung: "Constitutional risk",
  statVerfassungSub: "not part of the severity",
  allStatuses: "All statuses",
  endedStatuses: "Ended without a law",
  searchPlaceholder: "Search title or Drucksache …",
  colNumber: "Number",
  colTitle: "Title",
  colStatus: "Status",
  colFindings: "Findings",
  colLastStep: "Status update",
  prev: "Back",
  next: "Next",
  rangeOf: "of",
  pages: "Pages",
  emptyState: "No analyses yet — run the pipeline.",
  noMatches: "No draft bills match this selection.",
  loading: "Loading …",
  errorGeneric: "Failed to load data.",
  notFoundTitle: "Draft bill not found",
  notFoundBody: "This draft bill does not exist or was removed.",
  pageNotFoundTitle: "Page not found",
  pageNotFoundBody: "There is no page at this address.",
  backToList: "Back to overview",
  pdfLink: "Drucksache as PDF",
  initiator: "Initiator",
  status: "Status",
  date: "Date",
  worstFinding: "Worst finding",
  runDate: "Analysis of",
  runSelect: "Choose analysis",
  runCurrent: "current",
  runHeading: "Analysis",
  runOlder: "earlier analysis",
  summaryHeading: "Overall assessment",
  findingsHeading: "Findings",
  quotePage: "page",
  quoteContext: "In context",
  constitutionalHeading: "Constitutional risk and competence",
  constitutionalNote:
    "These findings are reported but are not part of the severity.",
  exploitsHeading: "Abuse scenarios",
  exploitsExperimental: "Experimental",
  exploitsNote:
    "A second pass looks for ways to misuse the draft: which loopholes could someone exploit, even if it is technically flawless? The scenarios are unreviewed and are not part of the severity.",
  noExploits: "No abuse scenarios found.",
  exploitActor: "Actor",
  exploitSteps: "Steps",
  exploitGain: "Gain",
  exploitMissing: "Missing safeguard",
  exploitSeverity: "Severity",
  exploitEffort: "Effort",
  noFindings: "No concrete findings.",
  methodHeading: "Methodology",
  methodPromptVersion: "Prompt version",
  methodModel: "Model",
  methodAnalyzedAt: "Analyzed at",
  methodDocuments: "Analyzed documents",
  methodDocumentsAmended:
    "Findings refer to the draft as amended by the committee recommendation.",
  docTypeGesetzentwurf: "Draft bill",
  docTypeBeschlussempfehlung: "Committee recommendation",
  relatedNotAnalyzed: "not used in the analysis",
  feedbackQuestion: "Is this right?",
  feedbackUp: "Correct",
  feedbackDown: "Not correct",
  feedbackPlaceholder: "Comment (optional)",
  feedbackHint:
    "Your rating and text are stored, with nothing about you. Please enter no personal data.",
  feedbackSend: "Send",
  feedbackCancel: "Cancel",
  feedbackThanks: "Thanks, your feedback is saved.",
  feedbackError: "Sending failed. Please reload the page.",
  disclaimer:
    "The findings are generated by a language model. They are unreviewed and may be wrong or incomplete. This is an experiment in machine reading: not an authority, and not legal advice or a political recommendation.",
  footer:
    "Data source: Deutscher Bundestag – DIP · Not an official Bundestag service",
  evalLink: "Evaluation",
  privacyLink: "Privacy",
  evalTitle: "Evaluation of the analysis pipeline",
  evalReports: "Reports",
  evalNoReports: "No reports published yet.",
};

export const DICTS: Record<Lang, Record<StringKey, string>> = { de, en };

export const STORAGE_KEY = "llm-lesung.lang";

export function loadLang(): Lang {
  try {
    const v = localStorage.getItem(STORAGE_KEY);
    if (v === "de" || v === "en") return v;
  } catch {
    // ignore (e.g. storage disabled)
  }
  return "de";
}

export function saveLang(lang: Lang): void {
  try {
    localStorage.setItem(STORAGE_KEY, lang);
  } catch {
    // ignore
  }
}

export interface I18nContextValue {
  lang: Lang;
  setLang: (lang: Lang) => void;
  t: (key: StringKey) => string;
}

export const I18nContext = createContext<I18nContextValue | null>(null);

export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext);
  if (!ctx) throw new Error("useI18n must be used within I18nProvider");
  return ctx;
}
