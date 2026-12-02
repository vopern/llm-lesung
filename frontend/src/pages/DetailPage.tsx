import { useEffect, useState } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import {
  ApiError,
  fetchBill,
  type AnalysisDocument,
  type AnalysisRun,
  type BillDetail,
  type Exploit,
  type Finding,
  type Rubric,
  type QuoteLocation,
} from "../api";
import { useI18n } from "../i18n";
import { useTitle } from "../title";
import {
  CONSTITUTIONAL_CATEGORIES,
  RISK_LABELS,
  categoryLabel,
  formatDate,
  formatDateTime,
  musterLabel,
} from "../format";
import { Feedback } from "../components/Feedback";
import { RiskBadge } from "../components/RiskBadge";

// Where a finding's quote stands: a link to that page of the PDF and the
// passage around it, so the quote can be checked without searching.
function QuoteSource({
  location,
  documents,
}: {
  location: QuoteLocation;
  documents: AnalysisDocument[];
}) {
  const { t } = useI18n();
  const doc = documents.find((d) => d.document_id === location.document_id);
  return (
    <div className="quote-source">
      {doc && (
        <a
          className="quote-page-link"
          href={`${doc.pdf_url}#page=${location.page}`}
          target="_blank"
          rel="noopener noreferrer"
        >
          Drs. {doc.dokumentnummer}, {t("quotePage")} {location.page} ↗
        </a>
      )}
      <details className="quote-context">
        <summary>{t("quoteContext")}</summary>
        <p>
          {location.before}
          <mark>{location.match}</mark>
          {location.after}
        </p>
      </details>
    </div>
  );
}

const LIKELIHOOD_KEYS = {
  certain: "likelihoodCertain",
  likely: "likelihoodLikely",
  unlikely: "likelihoodUnlikely",
} as const;
const IMPACT_KEYS = {
  major: "impactMajor",
  moderate: "impactModerate",
  minor: "impactMinor",
} as const;

// The rating the severity follows from, as one line under the badge.
function RubricLine({ rubric }: { rubric: Rubric }) {
  const { t } = useI18n();
  return (
    <p className="finding-rubric">
      {t(LIKELIHOOD_KEYS[rubric.likelihood])} · {t(IMPACT_KEYS[rubric.impact])}
    </p>
  );
}

function FindingCard({
  finding: f,
  documents,
}: {
  finding: Finding;
  documents: AnalysisDocument[];
}) {
  return (
    <article className="finding-card" id={`finding-${f.id}`}>
      <div className="finding-card-head">
        <RiskBadge level={f.severity} />
        <span className="finding-category">{categoryLabel(f.category)}</span>
      </div>
      {f.rubric && <RubricLine rubric={f.rubric} />}
      <h3 className="finding-title">{f.title}</h3>
      <p className="finding-description">{f.description}</p>
      {f.quote && <blockquote className="finding-quote">{f.quote}</blockquote>}
      {f.location && <QuoteSource location={f.location} documents={documents} />}
      <Feedback kind="finding" id={f.id} />
    </article>
  );
}

// An attack from the adversarial pass. Its severity is plain text, not a
// badge: it never enters the bill's severity.
function ExploitCard({ exploit: e }: { exploit: Exploit }) {
  const { t } = useI18n();
  return (
    <article className="finding-card">
      <div className="finding-card-head">
        <span className="finding-category">
          {musterLabel(e.muster)} · {t("exploitSeverity")}: {RISK_LABELS[e.severity]} ·{" "}
          {t("exploitEffort")}: {RISK_LABELS[e.aufwand]}
        </span>
      </div>
      <h3 className="finding-title">{e.titel}</h3>
      <dl className="exploit-facts">
        <dt>{t("exploitActor")}</dt>
        <dd>{e.akteur}</dd>
        <dt>{t("exploitSteps")}</dt>
        <dd>
          <ol>
            {e.schritte.map((s, i) => (
              <li key={i}>{s}</li>
            ))}
          </ol>
        </dd>
        <dt>{t("exploitGain")}</dt>
        <dd>{e.vorteil}</dd>
        <dt>{t("exploitMissing")}</dt>
        <dd>{e.fehlende_absicherung}</dd>
      </dl>
      <blockquote className="finding-quote">{e.quote}</blockquote>
      <Feedback kind="exploit" id={e.id} />
    </article>
  );
}

// A run id from the URL; anything else means the current run.
function runParam(params: URLSearchParams, key: "analysis" | "redteam"): number | null {
  const value = params.get(key);
  return value && /^\d+$/.test(value) ? Number(value) : null;
}

// The date of the run shown; with more than one run, a picker for the others,
// and a note when the run shown is not the current one.
function RunField({
  runs,
  shown,
  current,
  analyzedAt,
  onPick,
}: {
  runs: AnalysisRun[];
  shown: number | null;
  current: number | null;
  analyzedAt: string | null;
  onPick: (runId: number) => void;
}) {
  const { t } = useI18n();
  if (runs.length < 2) return <>{formatDate(analyzedAt)}</>;
  return (
    <>
      <select
        className="run-select"
        aria-label={t("runSelect")}
        value={shown ?? ""}
        onChange={(e) => onPick(Number(e.target.value))}
      >
        {runs.map((r) => (
          <option key={r.id} value={r.id}>
            {formatDateTime(r.analyzed_at)}
            {r.id === current ? ` (${t("runCurrent")})` : ""}
          </option>
        ))}
      </select>
      {shown !== current && <span className="run-older"> · {t("runOlder")}</span>}
    </>
  );
}

export function DetailPage() {
  const { id = "" } = useParams();
  const { t } = useI18n();
  // Back to the list as it was left: the list passes its filters and page.
  const location = useLocation();
  const listSearch = (location.state as { listSearch?: string } | null)?.listSearch;
  const backTo = `/${listSearch ?? ""}`;
  // The runs shown live in the URL; no parameter means the current run.
  const [searchParams, setSearchParams] = useSearchParams();
  const analysisParam = runParam(searchParams, "analysis");
  const redteamParam = runParam(searchParams, "redteam");
  const [exploitsOpen] = useState(() => redteamParam !== null);

  const [bill, setBill] = useState<BillDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [error, setError] = useState(false);
  useTitle(
    bill ? `Drs. ${bill.dokumentnummer} – ${bill.titel}` : notFound ? t("notFoundTitle") : undefined
  );

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setNotFound(false);
    setError(false);
    // Another run of the same bill keeps the page on screen while it loads.
    setBill((prev) => (prev && prev.id === id ? prev : null));
    fetchBill(id, { analysis: analysisParam, redteam: redteamParam })
      .then((b) => {
        if (alive) setBill(b);
      })
      .catch((e) => {
        if (!alive) return;
        setBill(null);
        if (e instanceof ApiError && e.status === 404) setNotFound(true);
        else setError(true);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [id, analysisParam, redteamParam]);

  // A link to one finding (#finding-<id>) scrolls to it once the bill is shown.
  useEffect(() => {
    if (bill && location.hash) {
      document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: "start" });
    }
  }, [bill, location.hash]);

  if (loading && !bill) {
    return <p className="notice">{t("loading")}</p>;
  }

  if (notFound) {
    return (
      <div className="detail-message">
        <h1>{t("notFoundTitle")}</h1>
        <p>{t("notFoundBody")}</p>
        <Link className="back-link" to={backTo}>
          ← {t("backToList")}
        </Link>
      </div>
    );
  }

  if (error || !bill) {
    return (
      <div className="detail-message">
        <p className="notice notice-error">{t("errorGeneric")}</p>
        <Link className="back-link" to={backTo}>
          ← {t("backToList")}
        </Link>
      </div>
    );
  }

  // The existing law an analysis read is recorded but not listed.
  const documents = (bill.analysis_documents ?? []).filter((d) => d.typ !== "bestandsrecht");
  const related = bill.related_documents ?? [];
  const craftFindings = bill.findings.filter(
    (f) => !CONSTITUTIONAL_CATEGORIES.has(f.category),
  );
  const constitutionalFindings = bill.findings.filter((f) =>
    CONSTITUTIONAL_CATEGORIES.has(f.category),
  );
  const exploits = bill.exploits ?? [];

  // Run search for one pass, other parameters kept; the current run has none.
  const runSearch = (key: "analysis" | "redteam", runId: number | null) => {
    const next = new URLSearchParams(searchParams);
    if (runId === null) next.delete(key);
    else next.set(key, String(runId));
    return next;
  };
  const pickRun = (key: "analysis" | "redteam", runId: number) => {
    const current = key === "analysis" ? bill.current.analysis : bill.current.redteam;
    setSearchParams(runSearch(key, runId === current ? null : runId), { state: location.state });
  };
  const lektorRuns = bill.analyses.filter((r) => r.pass === "lektor");
  const redteamRuns = bill.analyses.filter((r) => r.pass === "redteam");
  const analyzedIds = new Set(documents.map((d) => d.document_id));
  const docTypeLabel = (typ: string) =>
    typ === "gesetzentwurf"
      ? t("docTypeGesetzentwurf")
      : typ === "beschlussempfehlung"
        ? t("docTypeBeschlussempfehlung")
        : typ;

  return (
    <article className="detail-page">
      <Link className="back-link" to={backTo}>
        ← {t("backToList")}
      </Link>

      <header className="detail-header">
        <div className="detail-header-top">
          <span className="doc-number">{bill.dokumentnummer}</span>
          <span className="worst-finding-label">{t("worstFinding")}</span>
          <RiskBadge level={bill.risk} />
        </div>
        <h1 className="detail-title">{bill.titel}</h1>
        <dl className="detail-meta">
          {bill.urheber && (
            <div>
              <dt>{t("initiator")}</dt>
              <dd>{bill.urheber}</dd>
            </div>
          )}
          <div>
            <dt>{t("status")}</dt>
            <dd>{bill.status ?? "–"}</dd>
          </div>
          <div>
            <dt>{t("date")}</dt>
            <dd>{formatDate(bill.datum)}</dd>
          </div>
          {bill.analyzed_at && (
            <div>
              <dt>{t("runHeading")}</dt>
              <dd>
                <RunField
                  runs={lektorRuns}
                  shown={bill.analysis_id}
                  current={bill.current.analysis}
                  analyzedAt={bill.analyzed_at}
                  onPick={(runId) => pickRun("analysis", runId)}
                />
              </dd>
            </div>
          )}
        </dl>
        <p>
          <a
            className="pdf-link"
            href={bill.pdf_url}
            target="_blank"
            rel="noopener noreferrer"
          >
            {t("pdfLink")} ↗
          </a>
        </p>
        {related.length > 0 && (
          <ul className="related-documents">
            {related.map((d) => {
              const used = analyzedIds.has(d.document_id);
              return (
                <li key={d.document_id}>
                  <a
                    className={used ? "pdf-link" : "pdf-link pdf-link-unused"}
                    href={d.pdf_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={d.titel ?? undefined}
                  >
                    {docTypeLabel(d.typ)} {d.dokumentnummer} ↗
                  </a>
                  <span className="related-meta">
                    {" · "}
                    {formatDate(d.datum)}
                    {!used && <> · {t("relatedNotAnalyzed")}</>}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </header>

      {bill.summary && (
        <section className="detail-summary">
          <h2>{t("summaryHeading")}</h2>
          <p>{bill.summary}</p>
        </section>
      )}

      <section className="detail-findings">
        <h2>{t("findingsHeading")}</h2>
        {craftFindings.length === 0 ? (
          <p className="notice">{t("noFindings")}</p>
        ) : (
          <div className="finding-list">
            {craftFindings.map((f) => (
              <FindingCard key={f.id} finding={f} documents={documents} />
            ))}
          </div>
        )}
      </section>

      {constitutionalFindings.length > 0 && (
        <section className="detail-constitutional">
          <h2>{t("constitutionalHeading")}</h2>
          <p className="section-note">{t("constitutionalNote")}</p>
          <div className="finding-list">
            {constitutionalFindings.map((f) => (
              <FindingCard key={f.id} finding={f} documents={documents} />
            ))}
          </div>
        </section>
      )}

      {bill.redteamed_at && (
        <details className="detail-exploits" open={exploitsOpen}>
          <summary>
            <span className="experimental-tag">{t("exploitsExperimental")}</span>
            {t("exploitsHeading")}{" "}
            <span className="exploit-count">({exploits.length})</span>
          </summary>
          <p className="section-note">{t("exploitsNote")}</p>
          {redteamRuns.length > 1 && (
            <p className="run-line">
              {t("runDate")}{" "}
              <RunField
                runs={redteamRuns}
                shown={bill.redteam_analysis_id}
                current={bill.current.redteam}
                analyzedAt={bill.redteamed_at}
                onPick={(runId) => pickRun("redteam", runId)}
              />
            </p>
          )}
          {exploits.length === 0 ? (
            <p className="notice">{t("noExploits")}</p>
          ) : (
            <>
              {bill.redteam_summary && (
                <p className="exploit-summary">{bill.redteam_summary}</p>
              )}
              <div className="finding-list">
                {exploits.map((e) => (
                  <ExploitCard key={e.id} exploit={e} />
                ))}
              </div>
            </>
          )}
          <p className="exploit-run">
            {t("methodModel")}: {bill.redteam_model ?? "–"} · {t("methodPromptVersion")}:{" "}
            {bill.redteam_prompt_version ?? "–"} · {t("methodAnalyzedAt")}:{" "}
            {formatDateTime(bill.redteamed_at)}
          </p>
        </details>
      )}

      <section className="method-box">
        <h2>{t("methodHeading")}</h2>
        <dl className="method-meta">
          <div>
            <dt>{t("methodPromptVersion")}</dt>
            <dd>{bill.prompt_version ?? "–"}</dd>
          </div>
          <div>
            <dt>{t("methodModel")}</dt>
            <dd>{bill.model ?? "–"}</dd>
          </div>
          <div>
            <dt>{t("methodAnalyzedAt")}</dt>
            <dd>{formatDateTime(bill.analyzed_at)}</dd>
          </div>
          <div>
            <dt>{t("methodDocuments")}</dt>
            <dd>
              {documents.length === 0 ? (
                "–"
              ) : (
                <ul className="method-documents">
                  {documents.map((d) => (
                    <li key={d.document_id}>
                      <a href={d.pdf_url} target="_blank" rel="noopener noreferrer">
                        Drs. {d.dokumentnummer}
                      </a>
                      {" · "}
                      {docTypeLabel(d.typ)}
                      {" · "}
                      {formatDate(d.datum)}
                    </li>
                  ))}
                </ul>
              )}
              {documents.some((d) => d.typ === "beschlussempfehlung") && (
                <p className="method-note">{t("methodDocumentsAmended")}</p>
              )}
            </dd>
          </div>
        </dl>
        <p className="method-disclaimer">{t("disclaimer")}</p>
      </section>
    </article>
  );
}
