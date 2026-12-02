// API types matching Contract 4 (LLM_LESUNG_PLAN.md) and the SQLite schema
// (Contract 1). Data fields stay German by design.

export type Risk = "hoch" | "mittel" | "niedrig";
export type Severity = "hoch" | "mittel" | "niedrig";
export type Category =
  | "referenz"
  | "widerspruch"
  | "rechenfehler"
  | "datum"
  | "vollstaendigkeit"
  | "unklarheit"
  | "verfassungsrisiko"
  | "kompetenz";

// One row of GET /api/bills
export interface Bill {
  id: string;
  dokumentnummer: string;
  titel: string;
  status: string | null;
  risk: Risk | null;
  datum: string | null;
  aktualisiert: string | null;
  // Date of the Vorgang's newest document (DIP Vorgang `datum`).
  vorgang_datum: string | null;
  // All findings, constitutional ones included.
  finding_count: number;
  // Risk-bearing findings only, so these reconcile with `risk`.
  findings_hoch: number;
  findings_mittel: number;
  findings_niedrig: number;
  // verfassungsrisiko + kompetenz: reported, but excluded from `risk`.
  findings_verfassung: number;
}

export interface BillsResponse {
  items: Bill[];
  total: number;
  page: number;
  page_size: number;
  // Over all bills, whatever the filter: the stat tiles and the status options.
  counts: Counts;
  statuses: string[]; // in procedural order, latest step first
  ended_statuses: string[]; // procedures that ended without a law
}

// Where a finding's quote stands in the documents the analysis read.
export interface QuoteLocation {
  document_id: string;
  page: number; // 1-based page of the PDF
  before: string;
  match: string; // the quote as the document spells it
  after: string;
}

export interface Finding {
  id: number; // permanent; names this finding in every later run's feedback
  severity: Severity;
  category: Category;
  title: string;
  description: string;
  quote: string | null;
  rubric: Rubric | null; // the model's rating the severity follows from; null: rated before it
  location: QuoteLocation | null; // null: no quote, or not found
}

// A finding's rating on the severity rubric: how much it would matter if it
// takes effect, and whether the wording takes effect as enacted.
export interface Rubric {
  impact: "major" | "moderate" | "minor";
  likelihood: "certain" | "likely" | "unlikely";
}

// One attack from the adversarial pass: what a bad-faith actor gets out of the
// draft as written.
export interface Exploit {
  id: number; // permanent
  muster: string;
  akteur: string;
  titel: string;
  schritte: string[];
  vorteil: string;
  aufwand: Severity;
  quote: string;
  fehlende_absicherung: string;
  severity: Severity;
}

// One document the stored analysis read.
export interface AnalysisDocument {
  document_id: string;
  typ: "gesetzentwurf" | "beschlussempfehlung" | "bestandsrecht";
  dokumentnummer: string;
  datum: string | null;
  pdf_url: string;
  pdf_hash: string | null;
  aktualisiert: string | null;
  text_chars: number | null;
  // Existing §§ only: "geaendert" | "verwiesen".
  rolle?: string;
}

// A related Drucksache DIP lists for the bill's Vorgang, e.g. a
// Beschlussempfehlung. Whether the analysis read it is `analysis_documents`.
export interface RelatedDocument {
  document_id: string;
  typ: "beschlussempfehlung";
  dokumentnummer: string;
  titel: string | null;
  datum: string | null;
  aktualisiert: string | null;
  pdf_url: string;
  pdf_hash: string | null;
}

// One run of either pass, as the detail page's run selectors list them.
export interface AnalysisRun {
  id: number;
  pass: "lektor" | "redteam";
  analyzed_at: string;
  model: string;
  prompt_version: string;
  risk: Risk | null; // null for red-team runs
  finding_count: number; // exploits for red-team runs
}

// GET /api/bills/{id} — all bill columns plus findings, for the runs shown
// (the current ones unless `?analysis=` / `?redteam=` name others).
export interface BillDetail {
  id: string;
  dokumentnummer: string;
  wahlperiode: number;
  titel: string;
  urheber: string | null;
  datum: string | null;
  aktualisiert: string | null;
  status: string | null;
  vorgang_id: string | null;
  pdf_url: string;
  pdf_hash: string | null;
  text_chars: number | null;
  risk: Risk | null;
  summary: string | null;
  prompt_version: string | null;
  model: string | null;
  analyzed_at: string | null;
  analysis_id: number | null; // the Lektor run shown
  redteam_analysis_id: number | null; // the red-team run shown
  // The bill's current run of each pass (null: not run) and all its runs,
  // each pass newest first.
  current: { analysis: number | null; redteam: number | null };
  analyses: AnalysisRun[];
  findings: Finding[];
  // Empty for unanalyzed bills and analyses that predate the column.
  analysis_documents: AnalysisDocument[];
  related_documents: RelatedDocument[];
  // The adversarial pass; `redteamed_at` null means it has not run.
  exploits: Exploit[];
  redteam_summary: string | null;
  redteam_prompt_version: string | null;
  redteam_model: string | null;
  redteamed_at: string | null;
}

export interface Counts {
  hoch: number;
  mittel: number;
  niedrig: number;
  unanalysiert: number;
  total: number;
  // Bills with a verfassungsrisiko/kompetenz finding; overlaps the risk counts.
  verfassung: number;
}

// Name + address make the Impressum; email the contact links.
export interface Operator {
  name: string | null;
  address: string[];
  email: string | null;
}

// Raised when a fetch returns a non-2xx status. `status` lets callers
// distinguish 404 (bill not found) from other failures.
export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function getJson<T>(url: string): Promise<T> {
  let res: Response;
  try {
    res = await fetch(url, { headers: { Accept: "application/json" } });
  } catch (e) {
    throw new ApiError(0, `Netzwerkfehler: ${(e as Error).message}`);
  }
  if (!res.ok) {
    throw new ApiError(res.status, `HTTP ${res.status} für ${url}`);
  }
  return (await res.json()) as T;
}

export interface BillsQuery {
  risk?: Risk | null;
  status?: string | null;
  q?: string | null;
  verfassung?: boolean;
  page?: number;
  page_size?: number;
}

export function fetchBills(query: BillsQuery = {}): Promise<BillsResponse> {
  const params = new URLSearchParams();
  if (query.risk) params.set("risk", query.risk);
  if (query.status) params.set("status", query.status);
  if (query.q) params.set("q", query.q);
  if (query.verfassung) params.set("verfassung", "1");
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.page_size ?? 20));
  return getJson<BillsResponse>(`/api/bills?${params.toString()}`);
}

// Run ids pick an earlier run of that pass; absent means the current run.
export interface BillRuns {
  analysis?: number | null;
  redteam?: number | null;
}

export function fetchBill(id: string, runs: BillRuns = {}): Promise<BillDetail> {
  const params = new URLSearchParams();
  if (runs.analysis != null) params.set("analysis", String(runs.analysis));
  if (runs.redteam != null) params.set("redteam", String(runs.redteam));
  const query = params.toString();
  return getJson<BillDetail>(`/api/bills/${encodeURIComponent(id)}${query ? `?${query}` : ""}`);
}

// Null when the server has no operator file.
export function fetchOperator(): Promise<Operator | null> {
  return getJson<Operator | null>("/api/operator");
}

// --- Highlights (GET /api/highlights) ----------------------------------------

export interface HighlightMedia {
  url: string;
  outlet: string | null;
  title: string | null;
  date: string | null;
}

export interface Highlight {
  bill_id: string;
  dokumentnummer: string;
  titel: string;
  risk: Risk | null;
  headline: string;
  why: string | null;
  added: string | null;
  media: HighlightMedia[];
  // The entry's own copy of the finding.
  finding: HighlightFinding;
  // The finding in the bill's current analysis (by id, else by exactly that title and quote).
  finding_id: number | null;
  // Without one: the earlier analysis that holds the finding, or null.
  earlier: HighlightEarlier | null;
}

export interface HighlightEarlier {
  finding_id: number; // the finding within that analysis
  analysis_id: number;
  analyzed_at: string;
  model: string;
  prompt_version: string;
  location: QuoteLocation | null;
  pdf_url: string | null; // the PDF the location refers to
}

export interface HighlightFinding {
  severity: Risk | null;
  category: string | null;
  title: string;
  quote: string | null;
  analyzed_at: string | null;
}

export function fetchHighlights(): Promise<Highlight[]> {
  return getJson<Highlight[]>("/api/highlights");
}

// --- Reader feedback (POST /api/feedback) -----------------------------------

export type FeedbackKind = "finding" | "exploit";
export type FeedbackVerdict = "up" | "down";

export async function postFeedback(
  kind: FeedbackKind,
  id: number,
  verdict: FeedbackVerdict,
  text: string,
): Promise<void> {
  const res = await fetch("/api/feedback", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, id, verdict, text }),
  });
  if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status} für /api/feedback`);
}

// --- Evaluation reports (GET /api/eval) -------------------------------------
// HTML reports placed by hand in the server's evaluation folder.

export interface EvalReport {
  path: string;
  title: string;
  modified: string;
}

export function fetchEvalReports(): Promise<EvalReport[]> {
  return getJson<EvalReport[]>("/api/eval");
}

export function evalReportUrl(path: string): string {
  return `/api/eval/reports/${path.split("/").map(encodeURIComponent).join("/")}`;
}
