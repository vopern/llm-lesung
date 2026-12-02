import { useEffect, useState, type ReactNode } from "react";
import { evalReportUrl, fetchEvalReports, type EvalReport } from "../api";
import { useI18n } from "../i18n";
import { useTitle } from "../title";
import { formatDateTime } from "../format";

export function EvalPage() {
  const { t, lang } = useI18n();
  useTitle(t("evalLink"));
  const [reports, setReports] = useState<EvalReport[] | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let alive = true;
    fetchEvalReports()
      .then((r) => alive && setReports(r))
      .catch(() => alive && setError(true));
    return () => {
      alive = false;
    };
  }, []);

  return (
    <article className="eval-page prose">
      <h1>{t("evalTitle")}</h1>
      <Summary text={lang === "de" ? SUMMARY_DE : SUMMARY_EN} />
      <p className="method-disclaimer">{t("disclaimer")}</p>

      <h2>{t("evalReports")}</h2>
      {error ? (
        <p className="notice notice-error">{t("errorGeneric")}</p>
      ) : !reports ? (
        <p className="notice">{t("loading")}</p>
      ) : reports.length === 0 ? (
        <p className="notice">{t("evalNoReports")}</p>
      ) : (
        <ul className="eval-reports">
          {reports.map((r) => (
            <li key={r.path}>
              <a href={evalReportUrl(r.path)} target="_blank" rel="noopener noreferrer">
                {r.title} ↗
              </a>
              <span className="related-meta">
                {" · "}
                {formatDateTime(r.modified)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

const RECALL_REPORT = "reports/report-beschlussempfehlungen-retrieved-dev-sonnet-5-5.html";
const AENDERUNGSBEFEHLE_REPORT = "reports/report-aenderungsbefehle-retrieved-dev-sonnet-5-5.html";
const PRECISION_REPORT = "reports/report-beschlussempfehlungen-precision-retrieved-dev-sonnet-5-5.html";

interface SummaryRow {
  cases: ReactNode;
  reads: ReactNode;
  result: ReactNode;
  report: string;
}

interface SummaryGroup {
  question: string;
  rows: SummaryRow[];
}

interface SummaryText {
  intro: string;
  heading: string;
  columns: { question: string; cases: string; reads: string; result: string; report: string };
  groups: SummaryGroup[];
  method: string;
}

const SUMMARY_DE: SummaryText = {
  intro:
    "Anwendung auf vergangene Entwürfe mit bekannten redaktionellen und korrigierten Fehlern, um die Zuverlässigkeit der Fundstücke zu beurteilen.",
  heading: "Wie gut funktioniert’s?",
  columns: {
    question: "Frage",
    cases: "Testfälle",
    reads: "Die Analyse liest",
    result: "Ergebnis",
    report: "Bericht",
  },
  groups: [
    {
      question: "Werden Fehler gefunden?",
      rows: [
        {
          cases: (
            <>
              <strong>Im Ausschuss korrigiert:</strong> Fehler, die der Ausschuss des Bundestages in
              seiner Beschlussempfehlung selbst definiert und behoben hat. Basis: der Gesetzgeber hat die Stelle
              selbst geändert, meist mit Begründung im Bericht.
            </>
          ),
          reads: (
            <>
              Entwurf und geltendes Recht, <strong>nicht</strong> die Beschlussempfehlung
            </>
          ),
          result: (
            <>
              <strong>23 von 49</strong> gefunden (47 %); mit 11 Fällen in der Nähe 69 %
            </>
          ),
          report: RECALL_REPORT,
        },
        {
          cases: (
            <>
              <strong>Nach der Verkündung nicht ausführbar:</strong> Änderungsbefehle, die
              gesetze-im-internet.de als „nicht ausführbar“ vermerkte. Basis: Änderungen wurden beschlossen, konnten
              aber im Gesetzestext nicht umgesetzt werden (z. B. wenn ein Paragraph geändert werden soll der nicht existiert).
            </>
          ),
          reads: "Entwurf, Beschlussempfehlungen und geltendes Recht",
          result: (
            <>
              <strong>4 von 15</strong> gefunden (27 %); mit 1 Fall in der Nähe 33 %
            </>
          ),
          report: AENDERUNGSBEFEHLE_REPORT,
        },
      ],
    },
    {
      question: "Sind gefundene Fehler echt?",
      rows: [
        {
          cases: (
            <>
              <strong>Dieselben 49 Fälle aus dem Ausschuss.</strong> Erkennt das Modell dass die Beschlussempfehlung Fehler korrigiert?
            </>
          ),
          reads: "Entwurf, Beschlussempfehlung und geltendes Recht",
          result: (
            <>
              An <strong>33 von 49</strong> korrigierten Stellen kein Befund mehr (67 %); in der
              Kategorie des behobenen Mangels in <strong>45 von 49</strong> nicht mehr (92 %)
            </>
          ),
          report: PRECISION_REPORT,
        },
      ],
    },
  ],
  method:
    "Gewertet wird mechanisch, über die beanstandete Passage: gefunden, wenn ein Befund die betroffene Stelle " +
    "zitiert; in der Nähe, wenn er bis zu 300 Zeichen daneben zitiert. Ob der Befund den Mangel richtig " +
    "erklärt, lässt sich in den Berichten nachlesen. Stand: Prompt v9, Claude Sonnet 5.5. Etwa 30 % der " +
    "Fälle werden zurückgehalten für zukünftige Messungen.",
};

const SUMMARY_EN: SummaryText = {
  intro:
    "Applied to earlier draft bills with known drafting errors and errors that were corrected, to judge how reliable the findings are.",
  heading: "How well does it work?",
  columns: {
    question: "Question",
    cases: "Test cases",
    reads: "The analysis reads",
    result: "Result",
    report: "Report",
  },
  groups: [
    {
      question: "Are defects found?",
      rows: [
        {
          cases: (
            <>
              <strong>Corrected in committee:</strong> defects the Bundestag committee itself identified
              and fixed in its recommendation for a decision (Beschlussempfehlung). Basis: the
              legislature changed the passage itself, usually giving its reason in the report.
            </>
          ),
          reads: (
            <>
              The draft and the existing law, <strong>not</strong> the recommendation
            </>
          ),
          result: (
            <>
              <strong>23 of 49</strong> found (47 %); with 11 cases nearby 69 %
            </>
          ),
          report: RECALL_REPORT,
        },
        {
          cases: (
            <>
              <strong>Not executable after promulgation:</strong> amendment instructions that
              gesetze-im-internet.de marked as "not executable". Basis: the amendments were enacted
              but could not be carried out in the law's text (e.g. when they amend a section that
              does not exist).
            </>
          ),
          reads: "The draft, the recommendations and the existing law",
          result: (
            <>
              <strong>4 of 15</strong> found (27 %); with 1 case nearby 33 %
            </>
          ),
          report: AENDERUNGSBEFEHLE_REPORT,
        },
      ],
    },
    {
      question: "Are the defects found real?",
      rows: [
        {
          cases: (
            <>
              <strong>The same 49 committee cases.</strong> Does the model recognise that the
              recommendation corrects the defects?
            </>
          ),
          reads: "The draft, the recommendation and the existing law",
          result: (
            <>
              No finding left at <strong>33 of 49</strong> corrected passages (67 %); none in the fixed
              defect's category at <strong>45 of 49</strong> (92 %)
            </>
          ),
          report: PRECISION_REPORT,
        },
      ],
    },
  ],
  method:
    "Scoring is mechanical, by passage alone: found when a finding quotes the affected passage; nearby " +
    "when it quotes a spot up to 300 characters away. Whether the finding names the defect correctly can " +
    "be read in the reports. As of prompt v9, Claude Sonnet 5.5. About 30 % of the cases are held back " +
    "for future measurements.",
};

function Summary({ text }: { text: SummaryText }) {
  const { columns } = text;
  return (
    <>
      <p>{text.intro}</p>
      <h2>{text.heading}</h2>
      <table className="eval-summary">
        <thead>
          <tr>
            <th scope="col">{columns.question}</th>
            <th scope="col">{columns.cases}</th>
            <th scope="col">{columns.reads}</th>
            <th scope="col">{columns.result}</th>
            <th scope="col">
              <span className="visually-hidden">{columns.report}</span>
            </th>
          </tr>
        </thead>
        {text.groups.map((group) => (
          <tbody key={group.question}>
            {group.rows.map((row, i) => (
              <tr key={row.report}>
                {i === 0 && (
                  <th scope="rowgroup" rowSpan={group.rows.length}>
                    {group.question}
                  </th>
                )}
                <td data-label={columns.cases}>{row.cases}</td>
                <td data-label={columns.reads}>{row.reads}</td>
                <td data-label={columns.result}>{row.result}</td>
                <td>
                  <a href={evalReportUrl(row.report)} target="_blank" rel="noopener noreferrer">
                    {columns.report} ↗
                  </a>
                </td>
              </tr>
            ))}
          </tbody>
        ))}
      </table>
      <p>{text.method}</p>
    </>
  );
}
