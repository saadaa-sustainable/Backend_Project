// Thin fetch wrappers over this project's FastAPI admin routes
// (app/api/routers/admin.py). Kept deliberately free of any UI concerns —
// pages import types and call functions from here, nothing more.

import { RequestCache } from "./apiCache";

// Default port is 8002 (was 8001 before a stuck-socket incident on
// 2026-08-29). Port 8000 is typically occupied by CTD's api_ae.py in
// local dev on this machine. Override with NEXT_PUBLIC_API_BASE_URL
// in .env.local if you're running this project's FastAPI backend
// somewhere else.
const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8002";

/** Our thumbnail proxy for an Instagram post.
 *
 *  Not the stored thumbnail_url and not instagram.com directly: both
 *  403 in the browser, the first because the URL has expired and the
 *  second because the CDN URL it redirects to is signed against the
 *  requester. The server can fetch it; we cannot. */
/** Our proxy for a profile picture. Same reason as the post
 *  thumbnail, one step worse: the URLs flattened into insta_data are
 *  long dead, 403 even to a server fetch, so there is nothing to proxy
 *  there. The endpoint reads the freshest capture in
 *  raw_dump_instagram instead. */
export function instagramAvatarUrl(username: string): string {
  return `${API_BASE_URL}/admin/analytics/instagram/avatar/${encodeURIComponent(username)}`;
}

export function instagramThumbUrl(shortcode: string): string {
  return `${API_BASE_URL}/admin/analytics/instagram/thumb/${encodeURIComponent(shortcode)}`;
}

export type ColumnKind = "identity" | "numeric" | "jsonb" | "other";

export interface TableColumn {
  name: string;
  data_type: string;
  is_nullable: boolean;
  kind: ColumnKind;
  formula: string | null;
}

export interface TableSchema {
  name: string;
  row_count: number | null;
  columns: TableColumn[];
}

export interface TablesResponse {
  source: "information_schema" | "postgrest_openapi";
  tables: TableSchema[];
}

export type IngestSource = "meta" | "shopify" | "instagram";

export type MetaInsightsLevel = "account" | "campaign" | "adset" | "ad";
export type ShopifyObjectType = "shop" | "products" | "orders" | "customers" | "sessions";

export interface IngestRequest {
  sources: IngestSource[];
  date_start?: string; // YYYY-MM-DD -- required when "meta" is in sources
  date_end?: string; // YYYY-MM-DD -- required when "meta" is in sources
  target_table?: string; // required when "instagram" or "shopify" is in sources
  since?: string; // YYYY-MM-DD -- instagram only, optional start-date override
  // Meta only, optional -- omit for all four levels. Execution always runs
  // ad -> adset -> campaign -> account regardless of the order sent here
  // (backend re-sorts to META_LEVEL_FETCH_ORDER).
  meta_levels?: MetaInsightsLevel[];
  // Shopify only, optional -- omit for the default set (shop/products/
  // orders/customers/sessions). Uses date_start/date_end above (a real
  // range, unlike Instagram's single `since`).
  shopify_object_types?: ShopifyObjectType[];
}

export interface IngestSourceResult {
  source: IngestSource;
  status: "started" | "skipped" | "error";
  supports_date_range: boolean;
  detail: string;
}

export interface IngestRunResponse {
  run_id: string;
  started_at: string;
  results: IngestSourceResult[];
}

export type IngestSourceStatusValue = "running" | "succeeded" | "failed" | "skipped" | "stopped";

export interface LevelStatus {
  account_key: string | null;
  account_name: string | null;
  label: string;
  status: "succeeded" | "failed";
  error: string | null;
}

export interface IngestRunStatus {
  run_id: string;
  started_at: string;
  finished_at: string | null;
  sources: Record<
    IngestSource,
    {
      status: IngestSourceStatusValue;
      rows_ingested: number | null;
      error: string | null;
      levels: LevelStatus[];
    }
  >;
}

export interface ObjectTypeCount {
  value: string;
  row_count: number;
}

export interface ObjectTypesResponse {
  table: string;
  column: string;
  values: ObjectTypeCount[];
}

export interface JsonbKey {
  key: string;
  types: string[];
  presence_count: number;
  presence_pct: number;
}

export interface JsonbKeysResponse {
  table: string;
  column: string;
  filter_column: string | null;
  filter_value: string | null;
  rows_scanned: number;
  keys: JsonbKey[];
}

class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const analyticsCache = new RequestCache();
export const ANALYTICS_CACHE_TTL_MS = 5 * 60 * 1000;
// These POST endpoints are read-only queries. Treating them as writes used
// to clear every analytics response whenever a user generated an Explorer.
const ANALYTICS_READ_POSTS = new Set([
  "/admin/analytics/cpis-utm/spend-trends",
  "/admin/analytics/shopify-explorer/query",
  "/admin/analytics/meta-explorer/query",
]);
// Analytics sections should show their Retry control rather than spin
// forever against a stalled backend -- but the bound has to clear the
// slowest query that legitimately succeeds, or it converts a slow page
// into a broken one. The load-time target is not a cancellation
// deadline.
//
// Was 10s. Measured 2026-09-23, /ads-analyse over the full window takes
// 20.6s: the windowed re-sum, the reach anchors and the attribution
// join are each real work over ~6k ads. At 10s that request was aborted
// every time and the section showed Retry, which reads as a backend
// failure rather than as a slow query.
//
// 90s is far above the measured worst case rather than just above it,
// so ordinary variance does not start failing requests again: a cold
// cache, a competing rebuild, or Render taking time to wake after idle.
// Still finite, so a genuinely stalled connection does expose Retry.
export const ANALYTICS_REQUEST_TIMEOUT_MS = 90_000;

export function clearAnalyticsCache(): void {
  analyticsCache.clear();
}

async function request<T>(path: string, init?: RequestInit, timeoutMs?: number): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  const analyticsRead = path.startsWith("/admin/analytics/") && (
    method === "GET" || (method === "POST" && ANALYTICS_READ_POSTS.has(path))
  );
  const effectiveTimeoutMs = analyticsRead
    ? timeoutMs ?? ANALYTICS_REQUEST_TIMEOUT_MS
    : timeoutMs;
  // Browser memory only: never share a user's response through SSR or
  // a public HTTP cache. Include headers and request body in the key.
  if (analyticsRead && typeof window !== "undefined" && !init?.signal && init?.cache !== "reload") {
    const key = JSON.stringify([API_BASE_URL, method, path, init?.body ?? null,
      [...new Headers(init?.headers).entries()].sort(), effectiveTimeoutMs ?? null]);
    return analyticsCache.get(key, () => fetchResponse<T>(path, init, effectiveTimeoutMs), ANALYTICS_CACHE_TTL_MS);
  }
  const result = await fetchResponse<T>(path, init, effectiveTimeoutMs);
  if (method !== "GET" && !analyticsRead && path !== "/admin/assistant/chat") clearAnalyticsCache();
  return result;
}

async function fetchResponse<T>(path: string, init?: RequestInit, timeoutMs?: number): Promise<T> {
  // The timeout belongs to the shared fetch, so concurrent readers do
  // not start separate timers or cancel one another's request.
  const controller = timeoutMs === undefined ? null : new AbortController();
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : undefined;
  const signal = controller
    ? init?.signal ? AbortSignal.any([init.signal, controller.signal]) : controller.signal
    : init?.signal;
  try {
    const res = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      signal,
      headers: {
        "Content-Type": "application/json",
        ...init?.headers,
      },
      cache: "no-store",
    });
    if (!res.ok) {
      const body = await res.text().catch(() => "");
      throw new ApiError(
        `${init?.method ?? "GET"} ${path} failed (${res.status}): ${body.slice(0, 300)}`,
        res.status,
      );
    }
    return await res.json() as T;
  } catch (error) {
    if (controller?.signal.aborted && !init?.signal?.aborted) {
      throw new ApiError(`Loading took longer than ${Math.round(timeoutMs! / 1000)} seconds. Please try again.`, 408);
    }
    throw error;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

export function fetchTables(): Promise<TablesResponse> {
  return request<TablesResponse>("/admin/tables");
}

export function triggerIngest(body: IngestRequest): Promise<IngestRunResponse> {
  return request<IngestRunResponse>("/admin/ingest", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function fetchIngestStatus(runId: string): Promise<IngestRunStatus> {
  return request<IngestRunStatus>(`/admin/ingest/${runId}`);
}

export function stopIngest(runId: string): Promise<IngestRunStatus> {
  return request<IngestRunStatus>(`/admin/ingest/${runId}/stop`, { method: "POST" });
}

export interface FlattenJob {
  key: string;
  label: string;
  source_table: string;
  target_tables: string[];
  auto_enabled: boolean;
  is_stale: boolean;
  source_max_extracted_at: string | null;
  last_run_status: "succeeded" | "failed" | null;
  last_run_at: string | null;
  last_run_triggered_by: "manual" | "auto_poll" | null;
  last_rows_written: Record<string, number> | null;
  last_error: string | null;
}

export function fetchFlattenJobs(): Promise<FlattenJob[]> {
  return request<FlattenJob[]>("/admin/flatten/jobs");
}

export function fetchFlattenJobsForTable(table: string): Promise<FlattenJob[]> {
  return request<FlattenJob[]>(`/admin/flatten/jobs/for-table/${encodeURIComponent(table)}`);
}

export function runFlattenJob(jobKey: string): Promise<FlattenJob> {
  return request<FlattenJob>(`/admin/flatten/jobs/${encodeURIComponent(jobKey)}/run`, {
    method: "POST",
  });
}

export function setFlattenAutoEnabled(jobKey: string, enabled: boolean): Promise<FlattenJob> {
  return request<FlattenJob>(`/admin/flatten/jobs/${encodeURIComponent(jobKey)}/auto`, {
    method: "PUT",
    body: JSON.stringify({ enabled }),
  });
}

export type RawTableSource = "instagram" | "shopify" | "meta";

export interface RawTableOut {
  name: string;
  row_count: number;
  last_updated: string | null;
}

export function fetchRawTables(source: RawTableSource): Promise<RawTableOut[]> {
  return request<RawTableOut[]>(`/admin/tables/raw?source=${source}`);
}

export interface RawTableResponse {
  status: "created" | "failed";
  table_name: string;
  error: string | null;
}

export function createRawTable(tableName: string, source: RawTableSource): Promise<RawTableResponse> {
  return request<RawTableResponse>("/admin/tables/raw", {
    method: "POST",
    body: JSON.stringify({ table_name: tableName, source }),
  });
}

export function fetchObjectTypes(table: string, column = "object_type"): Promise<ObjectTypesResponse> {
  const qs = new URLSearchParams({ column });
  return request<ObjectTypesResponse>(`/admin/tables/${encodeURIComponent(table)}/object-types?${qs}`);
}

export interface JsonbKeysParams {
  column?: string;
  filterColumn?: string | null;
  filterValue?: string | null;
}

export function fetchJsonbKeys(table: string, params: JsonbKeysParams = {}): Promise<JsonbKeysResponse> {
  const qs = new URLSearchParams();
  if (params.column) qs.set("column", params.column);
  // Always send filter_column explicitly, even empty -- the backend
  // defaults this param to "object_type" when it's *omitted*, so a
  // caller that wants "no filter" (tables with no object_type column)
  // must send an empty value, not skip the param, or the backend would
  // wrongly fall back to filtering on a column that doesn't exist there.
  qs.set("filter_column", params.filterColumn ?? "");
  if (params.filterValue !== undefined && params.filterValue !== null) {
    qs.set("filter_value", params.filterValue);
  }
  return request<JsonbKeysResponse>(`/admin/tables/${encodeURIComponent(table)}/jsonb-keys?${qs}`);
}

export interface FieldSpec {
  field: string;
  output_name?: string | null;
}

export interface CustomTableRequest {
  source_table: string;
  object_type?: string | null;
  fields: FieldSpec[];
  table_name: string;
  dry_run: boolean;
  overwrite?: boolean;
}

export interface CustomTableResponse {
  status: "preview" | "created" | "failed";
  table_name: string;
  sql: string;
  preview_columns: string[];
  row_count: number | null;
  error: string | null;
}

export function createCustomTable(body: CustomTableRequest): Promise<CustomTableResponse> {
  return request<CustomTableResponse>("/admin/tables/custom", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function fetchTableColumns(table: string): Promise<TableColumn[]> {
  return request<TableColumn[]>(`/admin/tables/${encodeURIComponent(table)}/columns`);
}

export type JoinType = "inner" | "left" | "right" | "full";

export interface JoinTableSpec {
  table: string;
  object_type?: string | null;
  fields: FieldSpec[];
  join_type?: JoinType;
  join_field?: string | null;
  anchor_join_field?: string | null;
}

export interface JoinedTableRequest {
  tables: JoinTableSpec[];
  table_name: string;
  dry_run: boolean;
}

export interface JoinedTableResponse {
  status: "preview" | "created" | "failed";
  table_name: string;
  sql: string;
  preview_columns: string[];
  row_count: number | null;
  error: string | null;
}

export function createJoinedTable(body: JoinedTableRequest): Promise<JoinedTableResponse> {
  return request<JoinedTableResponse>("/admin/tables/join", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export type MetricOperation = "divide" | "multiply" | "add" | "subtract";
export type OperandBType = "column" | "constant";

export interface CustomMetricRequest {
  name: string;
  operation: MetricOperation;
  column_a: string;
  operand_b_type: OperandBType;
  operand_b_column?: string | null;
  operand_b_constant?: number | null;
  as_percentage: boolean;
  dry_run: boolean;
}

export interface CustomMetricResponse {
  status: "preview" | "created" | "failed";
  table: string;
  column_name: string;
  sql: string;
  error: string | null;
}

export function createCustomMetric(table: string, body: CustomMetricRequest): Promise<CustomMetricResponse> {
  return request<CustomMetricResponse>(`/admin/tables/${encodeURIComponent(table)}/custom-metric`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export type ChatRole = "user" | "assistant";

export interface ChatMessage {
  role: ChatRole;
  content: string;
  sources?: ChatSource[];
}

export interface ChatSource {
  label: string;
  url: string;
  filters: Record<string, unknown>;
  basis: string;
  retrieved_at: string;
  cache_note: string;
  link_note: string;
}

export interface ChatResponse {
  message: string;
  sources: ChatSource[];
}

export function sendChatMessage(
  messages: ChatMessage[], model?: string, mode: "analytics" | "database" = "analytics",
): Promise<ChatResponse> {
  return request<ChatResponse>("/admin/assistant/chat", {
    method: "POST",
    body: JSON.stringify({ messages: messages.map(({ role, content }) => ({ role, content })), model, mode }),
  }, 65_000);
}

export interface AssistantModel {
  id: string;
  label: string;
  provider: "cloudflare" | "anthropic" | "chatgpt" | "openai";
  note: string | null;
  available?: boolean;
}

export function fetchAssistantModels(): Promise<AssistantModel[]> {
  return request<AssistantModel[]>("/admin/assistant/models", undefined, 10_000);
}

export interface ContextDocument {
  id: string;
  filename: string;
  content_type: string;
  uploaded_at: string;
  char_count: number;
}

export function fetchContextDocuments(): Promise<ContextDocument[]> {
  return request<ContextDocument[]>("/admin/assistant/context");
}

export async function uploadContextDocument(file: File): Promise<ContextDocument> {
  const formData = new FormData();
  formData.append("file", file);
  const res = await fetch(`${API_BASE_URL}/admin/assistant/context`, {
    method: "POST",
    body: formData,
    cache: "no-store",
  });
  if (!res.ok) {
    const body = await res.text().catch(() => "");
    throw new ApiError(`POST /admin/assistant/context failed (${res.status}): ${body.slice(0, 300)}`, res.status);
  }
  return res.json() as Promise<ContextDocument>;
}

// --- Cron / Sync Status + Error Logs (app/api/routers/status.py, failed_jobs.py, ops.py) ---

export type BatchStatusValue = "running" | "success" | "partial_failure" | "failed";

export interface BatchSummary {
  batch_id: string;
  endpoint: string;
  account_key: string | null;
  account_name: string | null;
  sync_type: string;
  status: BatchStatusValue;
  records_fetched: number;
  records_failed: number;
  started_at: string;
  finished_at: string | null;
  triggered_by: string;
  error_message: string | null;
}

export interface StatusResponse {
  total_batches: number;
  running: number;
  succeeded: number;
  partial_failures: number;
  failed: number;
  recent_batches: BatchSummary[];
}

export interface StatusParams {
  endpoint?: string;
  account?: string;
  limit?: number;
}

function statusQuery(params: StatusParams): string {
  const qs = new URLSearchParams();
  if (params.endpoint) qs.set("endpoint", params.endpoint);
  if (params.account) qs.set("account", params.account);
  if (params.limit) qs.set("limit", String(params.limit));
  const s = qs.toString();
  return s ? `?${s}` : "";
}

export function fetchStatus(params: StatusParams = {}): Promise<StatusResponse> {
  return request<StatusResponse>(`/status${statusQuery(params)}`);
}

export function fetchLogs(params: StatusParams = {}): Promise<BatchSummary[]> {
  return request<BatchSummary[]>(`/logs${statusQuery(params)}`);
}

export interface FailedJobSchema {
  id: string;
  batch_id: string;
  endpoint: string;
  account_key: string | null;
  account_name: string | null;
  error_message: string;
  attempt_count: number;
  resolved: boolean;
  created_at: string;
  last_attempted_at: string;
}

export function fetchFailedJobs(params: StatusParams = {}): Promise<FailedJobSchema[]> {
  return request<FailedJobSchema[]>(`/failed-jobs${statusQuery(params)}`);
}

export interface RetryFailedJobsResponse {
  retried: number;
  resolved: number;
  still_failing: number;
}

export interface AdLifecycleRow {
  ad_id: string;
  ad_name: string | null;
  account_name: string | null;
  campaign_name: string | null;
  ad_effective_status: string | null;
  category: string | null;
  spend: number | null;
  roas: number | null;
  cost_per_ncp: number | null;
  cost_per_ftewv: number | null;
  purchases: number | null;
  ncp_count: number | null;
  ftewv_count: number | null;
  impressions: number | null;
  ctr_pct: number | null;
  f1_pass: boolean | null;
  f2_pass: boolean | null;
  f3_pass: boolean | null;
  f4_pass: boolean | null;
  lifecycle_refreshed_at: string | null;
}

export interface AdLifecycleResponse {
  rows: AdLifecycleRow[];
  total: number;
  category_counts: Record<string, number>;
}

export type AdLifecycleSort = "spend" | "roas" | "impressions" | "cost_per_ncp" | "cost_per_ftewv";

export interface AdLifecycleParams {
  account_name?: string;
  category?: string;
  ad_effective_status?: string;
  search?: string;
  sort?: AdLifecycleSort;
  limit?: number;
  offset?: number;
}

export function fetchAdLifecycle(params: AdLifecycleParams = {}): Promise<AdLifecycleResponse> {
  const qs = new URLSearchParams();
  if (params.account_name) qs.set("account_name", params.account_name);
  if (params.category) qs.set("category", params.category);
  if (params.ad_effective_status) qs.set("ad_effective_status", params.ad_effective_status);
  if (params.search) qs.set("search", params.search);
  if (params.sort) qs.set("sort", params.sort);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return request<AdLifecycleResponse>(`/admin/analytics/ad-lifecycle${s ? `?${s}` : ""}`);
}

// ---------------------------------------------------------------------
// Ads Analyse -- wide per-ad table (Meta + Shopify-attributed revenue)
// ---------------------------------------------------------------------

export interface AdsAnalyseRow {
  // ── Historical tagging (public.ad_history_milestones) ──────────────
  // What the ad's category WAS on the 14th day of its life, versus the
  // `category` field below which is re-evaluated against today's
  // lifetime metrics. An ad that won its first fortnight and has since
  // decayed reads "Discarded" there and "Winner" here.
  category_at_day_14: string | null;
  // 'ok' | 'not_yet_14_days' | 'partial_history' | 'no_history'.
  // Explains a null verdict instead of leaving it ambiguous: Meta
  // insights in bronze begin 2026-01-01, so ads created earlier have no
  // first fortnight to replay.
  history_status: string | null;
  // Lifetime 50,000-impression crossing and days from first delivery.
  // Null when the threshold has not been crossed or history is unknown.
  impressions_50k_date: string | null;
  days_to_50k: number | null;
  // Recorded crossing date, otherwise first delivery + 14 days (with
  // creation date as a fallback). The result date can be in the future.
  date_of_result: string | null;
  days_to_result: number | null;
  impressions_at_day_14: number | null;

  ad_id: string;
  adset_id: string | null;
  campaign_id: string | null;
  account_id: string | null;
  ad_name: string | null;
  ad_status: string | null;
  ad_effective_status: string | null;
  adset_name: string | null;
  campaign_name: string | null;
  account_name: string | null;
  category: string | null;
  spend: number | null;
  impressions: number | null;
  reach: number | null;
  frequency: number | null;
  purchases: number | null;
  conv_value: number | null;
  meta_conv_value: number | null;
  meta_roas: number | null;
  cost_per_purchase: number | null;
  ctr_pct: number | null;
  shopify_orders: number | null;
  shopify_revenue: number | null;
  /** New vs repeat customers over the window, from our own order
   *  attribution. A customer is NEW on their first ever order, judged
   *  from full order history -- not first-in-window.
   *  new_customers equals new orders and adds up across rows;
   *  repeat_customers is DISTINCT people and does NOT, since one person
   *  can buy from two entities in one window. */
  new_customers: number | null;
  repeat_customers: number | null;
  new_customer_sales: number | null;
  repeat_customer_sales: number | null;
  shopify_aov: number | null;
  shopify_roas: number | null;
  cost_per_shopify_order: number | null;
  gold_refreshed_at: string | null;
  f1_pass: boolean | null;
  f2_pass: boolean | null;
  f3_pass: boolean | null;
  f4_pass: boolean | null;
  ncp_count: number | null;
  ftewv_count: number | null;
  cost_per_ncp: number | null;
  cost_per_ftewv: number | null;
  roas: number | null;
  contrib_margin_pct: number | null;
  profit_efficiency: number | null;
  // Efficiency ratios computed against the lifetime fleet benchmarks.
  blended_eff: number | null;
  delivery_eff: number | null;
  sales_spend_eff: number | null;
  cpr_eff: number | null;
  ftv_contrib_eff: number | null;
  ftev_volume: number | null;
  ncp_cost_eff: number | null;
  roas_eff: number | null;
  profit_vol_eff: number | null;
  cpr_1000: number | null;
  cpc_link: number | null;
  checkout_compl_pct: number | null;
  cr_lc_pct: number | null;
  atc_lc_pct: number | null;
  ci_atc_pct: number | null;
  ad_created_date: string | null;
  // Tier-2 derivables (backend computes in SELECT)
  link_clicks_raw: number | null;
  atc_count: number | null;
  ci_count: number | null;
  engagement_count: number | null;
  cost_per_1000: number | null;
  meta_shop_diff_pct: number | null;
  pct_reach_ftewv: number | null;
  ltv_reach: number | null;
  ltv_frequency: number | null;
  first_seen_date: string | null;
  /** Which level holds the budget: 'CBO' (campaign, Meta reallocates
   *  between ad sets), 'ABO' (each ad set), or 'NONE'. Verified mutually
   *  exclusive — no entity carries a budget at both levels. Ads never
   *  hold one, so an ad reports its ad set's answer. */
  budget_type: string | null;
  /**
   * De-duplicated reach, from public.ad_reach_cumulative.
   *
   * `reach` above is still a sum of daily rows, which double-counts
   * anyone who saw the ad on more than one day -- measured at 2.55x the
   * truth over a 15-day window. These five come from snapshots Meta
   * itself de-duplicated, so they are the only reach figures on the row
   * that count people rather than person-days.
   *
   * NULL (not 0) when no snapshot covers the window.
   */
  previous_reach: number | null;
  latest_reach: number | null;
  /** MAX(0, latest - previous): people new since the epoch. */
  incremental_reach: number | null;
  /** Windowed spend per 1,000 new people; NULL when none were new. */
  cost_per_1000_incremental_reach: number | null;
  /** Share of the reach of every ad under the same filters. */
  reach_weight_pct: number | null;
  /** Which snapshot dates the two anchors came from -- they can trail
   *  the requested window when the backfill is sparse. */
  reach_prev_as_of: string | null;
  reach_latest_as_of: string | null;
  // Asset resolution from content_asset_register /
  // content_iterated_register / content_graphic_register /
  // content_influencer_posts.
  asset_id: string | null;
  asset_media: "video" | "graphic" | "influencer" | null;
  /** How the register identifier was reached:
   *   'asset_id'   -- the id (asset_id / requisition_id / post_id) appears
   *                   VERBATIM inside ad_name. Always preferred.
   *   'recovered'  -- the ad name spells a real id differently
   *                   ('ITE_Feb19' for 'ITE-Feb-19', 'SIF-0791-P1' for
   *                   'SIF-791-P1'). Re-spelled by
   *                   scripts/recover_asset_ids.py and only kept because
   *                   the canonical id was confirmed to exist in a
   *                   register -- never an invented asset. */
  asset_match_source: "asset_id" | "recovered" | null;
  /** true when the ad name resolves to MORE THAN ONE registered asset
   * (e.g. CPL010-0785-0736 carries two codes). A winner was picked
   * deterministically; the row is flagged for a human to adjudicate. */
  asset_name_conflict: boolean | null;
  // Per-ad media (ad_media silver, built from raw_dump_meta joins).
  // Coverage ~19% today (ads whose creative has an asset_feed_spec).
  // All null for the other 81% -- follow-up: /adcreatives fetcher.
  thumbnail_url: string | null;
  video_url: string | null;
  video_id: string | null;
  landing_page_url: string | null;
  link_display_url: string | null;
  is_video: boolean | null;
  // <page_id>_<post_id>. When present, the frontend builds a Facebook
  // post iframe embed to show the post exactly as it appears in
  // Ads Manager Preview -- 78% coverage today.
  effective_object_story_id: string | null;
  // Instagram permalink from CTD's ad_thumbnails mirror (89% coverage).
  // Feeds https://www.instagram.com/{p|reel}/{shortcode}/embed/captioned/
  // -- works for dark-post ads, unlike the FB plugin path.
  instagram_permalink: string | null;
  video_source_url: string | null;
}

export interface AdsAnalyseTotals {
  ad_count: number;
  spend: number;
  impressions: number;
  reach: number;
  purchases: number;
  conv_value: number;
  // null in 'delivery' mode when the picked window predates the daily
  // Shopify series -- unknown, not zero. The tiles render "—".
  shopify_orders: number | null;
  shopify_revenue: number | null;
  ncp_count: number;
  ftewv_count: number;
  avg_meta_roas: number | null;
  avg_shopify_roas: number | null;
  avg_ctr_pct: number | null;
  // 2026-09-14: Overview-Performance sums, added so the Creative
  // Testing tab can render CTD's 8-tile block (hook / thruplay /
  // hold / engagement rates + CT ROAS + outbound CTR). Server returns
  // 0 in delivery-window mode because no daily source exists yet.
  thruplays: number;
  three_sec_video_plays: number;
  outbound_clicks: number;
  post_engagements: number;
}

export interface AdsAnalyseResponse {
  rows: AdsAnalyseRow[];
  total: number;
  /** The optional customer breakdown timed out; its fields remain null. */
  customer_mix_unavailable?: boolean;
  /** Ad count per category under the current filters (except `category` itself).
   * Powers the KPI tiles that mirror CTD's Creative Testing view. */
  category_counts: Record<string, number>;
  /** Aggregate totals for the KPI strip -- kwikengage-style Marketing Insights row.
   * Reflects the same filter set as `rows`. */
  totals: AdsAnalyseTotals;
}

export type AdsAnalyseDateField = "created" | "first_seen" | "delivery";

export type AdsAnalyseSort =
  | "spend"
  | "meta_roas"
  | "shopify_roas"
  | "shopify_revenue"
  | "impressions"
  | "cost_per_ncp"
  | "cost_per_ftewv"
  | "contrib_margin_pct"
  | "roas";

export interface AdsAnalyseParams {
  account_name?: string;
  campaign_name?: string;
  ad_effective_status?: string;
  category?: string;
  /** Filter to ads that passed / failed a specific F-test. Backend accepts
   * each F flag independently; combine them for e.g. "F1+F2 passed but F3
   * failed" -- exactly the CTD Creative Testing power-user pattern. */
  f1_pass?: boolean;
  f2_pass?: boolean;
  f3_pass?: boolean;
  f4_pass?: boolean;
  search?: string;
  only_with_shopify_orders?: boolean;
  /** Hide ads with 'copy' in the name (Meta's ad-duplication naming).
   * Matches CTD Creative Testing's 'Excl. copy' toggle. Filter is applied
   * server-side so KPI tiles + totals stay honest under the toggle. */
  excl_copy?: boolean;
  /** Naming-convention token to substring-match in ad_name (case-insensitive).
   * Matches CTD's Content type dropdown -- IFAD / GAD / VID / STATIC. */
  content_type?: string;
  /** Filter on whether the ad resolved to a creative asset.
   * true  = Asset ID column has a value (any match source);
   * false = Asset ID column is empty;
   * undefined = no filter. Applied server-side to base_where, so the
   * count, category tiles and KPI strip move with the table. */
  has_asset_id?: boolean;
  /** 'CBO' | 'ABO' | 'NONE', or comma-separated for several. */
  budget_type?: string;
  /** Multi-Filter rules, JSON-encoded. Compiled and evaluated
   *  server-side -- fields and operators are whitelisted there. */
  multi_filter?: string;
  /** The Inspector's numeric rules as JSON; the server applies the ones it can, ANDed. */
  numeric_filter?: string;
  /** When both from_date and to_date are set, the window is applied
   * per date_field: 'created' filters rows by ad_created_date;
   * 'first_seen' filters by first_seen_date; 'delivery' keeps every
   * row but overlays windowed spend/impressions/reach. YYYY-MM-DD. */
  from_date?: string;
  to_date?: string;
  date_field?: AdsAnalyseDateField;
  sort?: AdsAnalyseSort;
  limit?: number;
  offset?: number;
}

export function fetchAdsAnalyse(params: AdsAnalyseParams = {}): Promise<AdsAnalyseResponse> {
  const qs = new URLSearchParams();
  if (params.account_name) qs.set("account_name", params.account_name);
  if (params.campaign_name) qs.set("campaign_name", params.campaign_name);
  if (params.ad_effective_status) qs.set("ad_effective_status", params.ad_effective_status);
  if (params.category) qs.set("category", params.category);
  if (params.f1_pass !== undefined) qs.set("f1_pass", String(params.f1_pass));
  if (params.f2_pass !== undefined) qs.set("f2_pass", String(params.f2_pass));
  if (params.f3_pass !== undefined) qs.set("f3_pass", String(params.f3_pass));
  if (params.f4_pass !== undefined) qs.set("f4_pass", String(params.f4_pass));
  if (params.search) qs.set("search", params.search);
  if (params.only_with_shopify_orders) qs.set("only_with_shopify_orders", "true");
  if (params.excl_copy) qs.set("excl_copy", "true");
  if (params.content_type) qs.set("content_type", params.content_type);
  // Explicit undefined check: `false` is a real filter value here
  // (show only ads with an EMPTY Asset ID), not "unset".
  if (params.has_asset_id !== undefined) qs.set("has_asset_id", String(params.has_asset_id));
  if (params.budget_type) qs.set("budget_type", params.budget_type);
  if (params.multi_filter) qs.set("multi_filter", params.multi_filter);
  if (params.numeric_filter) qs.set("numeric_filter", params.numeric_filter);
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  if (params.date_field) qs.set("date_field", params.date_field);
  if (params.sort) qs.set("sort", params.sort);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return request<AdsAnalyseResponse>(`/admin/analytics/ads-analyse${s ? `?${s}` : ""}`);
}

// ---------------------------------------------------------------------
// Last Click UTM -- order-level Shopify -> Meta attribution
// ---------------------------------------------------------------------

export type UtmChannel =
  | "Meta"
  | "Google"
  | "Organic (IG)"
  | "Retention"
  | "Brand Collab"
  | "AI"
  | "Organic (Direct)"
  | "Loyalty"
  | "Other";

export interface UtmOrderRow {
  order_id: string;
  name: string | null;
  total_price: number | null;
  created_at: string | null;
  customer_id: string | null;
  utm_source: string | null;
  utm_medium: string | null;
  utm_campaign: string | null;
  utm_content: string | null;
  utm_term: string | null;
  tier: string | null;
  matched_ad_id: string | null;
  matched_ad_name: string | null;
  matched_adset_id: string | null;
  matched_campaign_id: string | null;
  matched_campaign_name: string | null;
  /** The value the cascade matched ON -- utm_content, utm_term or
   *  utm_campaign depending on the step. The tier names the rule that
   *  fired; this names the input it fired on. */
  matched_value: string | null;
  contact_email: string | null;
  customer_num_orders: number | null;
  channel: UtmChannel;
  has_match: boolean;
}

export interface ChannelSummary {
  count: number;
  sales: number;
}

export interface SourceBreakdown {
  utm_source: string | null;
  count: number;
  sales: number;
}

export interface UtmOrderResponse {
  rows: UtmOrderRow[];
  total: number;
  channel_counts: Record<UtmChannel, ChannelSummary>;
  /** Cascade step -> {orders, sales}. */
  tier_summary: Record<string, ChannelSummary>;
  /** channel -> step -> {count, sales}. Lets the step tiles be scoped to
   *  Meta or Google, which is the only honest way to read a match rate:
   *  "unmatched" across ALL orders is mostly organic traffic that was
   *  never a candidate for an ad match. */
  tier_by_channel: Record<UtmChannel, Record<string, ChannelSummary>>;
  channel_sources: Record<UtmChannel, SourceBreakdown[]>;
}

/** Google campaign id -> last-click sales over spend, for the date window. */
export type GoogleCampaignRoas = Record<string, { orders: number; sales: number; spend: number; roas: number | null }>;
export function fetchGoogleCampaignRoas(from_date?: string, to_date?: string): Promise<GoogleCampaignRoas> {
  const qs = new URLSearchParams();
  if (from_date) qs.set("from_date", from_date);
  if (to_date) qs.set("to_date", to_date);
  return request<GoogleCampaignRoas>(`/admin/analytics/last-click-utm/google-campaign-roas?${qs}`);
}

/** One distinct (utm_content, adset) naming mismatch -- the grain
 *  someone fixing ad names actually works at, not one row per order. */
export interface NameMissRow {
  utm_content: string | null;
  utm_term: string | null;
  adset_name: string | null;
  campaign_name: string | null;
  orders: number;
  sales: number;
  /** Ads that DO live in that adset -- what utm_content could have hit.
   *  Empty means the adset holds no ads at all, which is a different
   *  problem (missing ads, not drifted names). */
  candidate_ad_names: string[];
  ads_in_adset: number;
}

export interface NameMissResponse {
  rows: NameMissRow[];
  /** Totals are over the WHOLE window, not over `rows` (which `limit`
   *  caps) -- a KPI that silently means "of the first 200" is the same
   *  defect as a tile computed from the loaded page. */
  total_rows: number;
  total_orders: number;
  total_sales: number;
  adsets_affected: number;
  /** Mismatches whose adset holds no ads at all -- missing ads, not
   *  drifted names, and not something a rename would fix. */
  rows_without_ads: number;
}

export function fetchNameMisses(params: {
  from_date?: string;
  to_date?: string;
  limit?: number;
} = {}): Promise<NameMissResponse> {
  const qs = new URLSearchParams();
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  if (params.limit) qs.set("limit", String(params.limit));
  const s = qs.toString();
  return request<NameMissResponse>(
    `/admin/analytics/last-click-utm/name-misses${s ? `?${s}` : ""}`,
  );
}

export interface LastClickUtmParams {
  channel?: UtmChannel;
  tier?: string;
  /** Comma-separated (multi-select popover in CTD). */
  utm_source?: string;
  utm_medium?: string;
  /** Comma-separated terms, prefix with "!" to exclude (CTD's IN/EX pill). */
  utm_campaign?: string;
  utm_content?: string;
  utm_term?: string;
  /** Same IN/EX comma format; matches matched_ad_name. */
  matched_value?: string;
  only_matched?: boolean;
  only_unmatched?: boolean;
  search?: string;
  from_date?: string; // YYYY-MM-DD
  to_date?: string;
  sort?: "created_at" | "total_price" | "customer_num_orders";
  limit?: number;
  offset?: number;
}

export function fetchLastClickUtm(params: LastClickUtmParams = {}): Promise<UtmOrderResponse> {
  const qs = new URLSearchParams();
  if (params.channel) qs.set("channel", params.channel);
  if (params.tier) qs.set("tier", params.tier);
  if (params.utm_source) qs.set("utm_source", params.utm_source);
  if (params.utm_medium) qs.set("utm_medium", params.utm_medium);
  if (params.utm_campaign) qs.set("utm_campaign", params.utm_campaign);
  if (params.utm_content) qs.set("utm_content", params.utm_content);
  if (params.utm_term) qs.set("utm_term", params.utm_term);
  if (params.matched_value) qs.set("matched_value", params.matched_value);
  if (params.only_matched) qs.set("only_matched", "true");
  if (params.only_unmatched) qs.set("only_unmatched", "true");
  if (params.search) qs.set("search", params.search);
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  if (params.sort) qs.set("sort", params.sort);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return request<UtmOrderResponse>(`/admin/analytics/last-click-utm${s ? `?${s}` : ""}`);
}

// ---------------------------------------------------------------------
// Landing Page Analysis
// ---------------------------------------------------------------------

/** One landing page with metrics from BOTH sources, deliberately not
 *  merged. They disagree on the same page because each defines a
 *  session and a landing page differently, so the column labels carry
 *  the source and the reader can see the gap. */
export interface LandingPageRow {
  landing_page_path: string;
  /** Shopify: reliable at the top of the funnel. */
  shopify_sessions: number | null;
  /** Session counts, carried beside the rates so the summary band can
   *  draw Shopify's funnel without multiplying a rounded rate back up.
   *  `shopify_checkout_sessions` undercounts ~10x — GoKwik owns the
   *  checkout and Shopify never sees the completion. */
  shopify_atc_sessions: number | null;
  shopify_checkout_sessions: number | null;
  shopify_atc_rate: number | null;
  shopify_bounce_rate: number | null;
  /** GA4: the only working checkout tail — Shopify's reads ~10x low
   *  because GoKwik owns the checkout and Shopify never sees it. */
  ga4_sessions: number | null;
  ga4_pdp_views: number | null;
  ga4_add_to_carts: number | null;
  ga4_checkouts: number | null;
  ga4_purchases: number | null;
  ga4_bounce_rate: number | null;
  /** How far apart the two sources are on what they BOTH measure, as
   *  GA4 minus Shopify. Null whenever either side is missing: a page
   *  only one source saw has no disagreement to report. */
  sessions_delta: number | null;
  sessions_delta_pct: number | null;
  /** Percentage POINTS, not percent — it is the gap between two rates. */
  bounce_rate_delta: number | null;
  /** Funnel ratios, derived in SQL from the summed counts above — not
   *  stored, because each depends on the chosen date range. Computed
   *  server-side so ORDER BY works across all 21,667 pages rather than
   *  just the 50 currently on screen. */
  conversion_rate: number | null;
  pdp_to_atc_rate: number | null;
  pdp_to_checkout_rate: number | null;
  atc_to_checkout_rate: number | null;
  checkout_to_purchase_rate: number | null;
  pdp_to_purchase_rate: number | null;
  /** Last-click orders and revenue credited to this page, from GA4's
   *  per-order attribution — Shopify's own journey summary is populated
   *  for 4% of orders on this store, so it cannot answer this.
   *
   *  The rupees are still Shopify's `total_price` wherever the order
   *  joins (95.7% of them), so they agree with every other revenue
   *  figure in the app.
   *
   *  These four move with the `source` filter; every other column on
   *  the row stays whole-traffic. Null means GA4 attributed no order
   *  here, which at 74% order coverage is not a claim of zero. */
  last_click_orders: number | null;
  last_click_revenue: number | null;
  last_click_aov: number | null;
  last_click_rev_per_session: number | null;
}

/** The funnel figures summed over EVERY page the filters match, not
 *  over the rows returned. Computed server-side as window aggregates on
 *  the statement that already runs, so they describe the whole set and
 *  do not move when more rows are loaded. */
export interface LandingPageTotals {
  /** Pages matching the filters — the same number as `total`. */
  pages: number;
  ga4_sessions: number;
  ga4_pdp_views: number;
  ga4_add_to_carts: number;
  ga4_checkouts: number;
  ga4_purchases: number;
  shopify_sessions: number;
  shopify_atc_sessions: number;
  shopify_checkout_sessions: number;
  /** Narrowed by `source`, exactly as the row columns are. */
  last_click_orders: number;
  last_click_revenue: number;
}

export interface LandingPageResponse {
  rows: LandingPageRow[];
  total: number;
  totals: LandingPageTotals;
  /** The channel the last-click columns were narrowed to, or null for
   *  combined. Echoed by the server rather than read back off the
   *  client's own request state. */
  source: string | null;
  /** Channels the filter accepts, server-ordered, so the control cannot
   *  drift from the classifier behind it. */
  sources: string[];
}

/** One entity, seen from both ends of the order's journey.
 *
 *  Both revenue figures carry the order's FULL value — an order worth
 *  ₹100 that ad X opened and ad Y closed adds 100 to X's
 *  first_click_revenue and 100 to Y's last_click_revenue, with no
 *  fractional split. So a column totals correctly down the page; a
 *  row's two numbers must never be added across. */
export interface FirstClickRow {
  source: string;
  /** What to show: the source name, or the ad/ad set name where the id
   *  resolves, falling back to the raw id where it does not. */
  label: string;
  /** Meta's own ad id, at ad grain, where the entity is an id Meta has told
   *  us about. Null at source, ad set and campaign grain, and null for the kwikengage,
   *  sagepilot-ai, affiliate and google tokens that share utm_content with
   *  real ad ids — a dash there, never a token dressed up as an ad id. */
  ad_id: string | null;
  /** The channel the entity belongs to — what explains an unresolved id. */
  channel: string;
  /** Meta spend for this entity over the selected window. Null at source
   *  grain, and null for an entity Meta never billed — rendered as a dash,
   *  deliberately not a zero. */
  spend: number | null;
  /** Selected-window Meta spend counted once if this entity opened an order.
   *  Zero when absent on this side and spend is known; null when unavailable. */
  first_click_spend: number | null;
  /** Same window spend when this entity closed an order. Overlaps first-click
   *  spend for entities at both ends; do not add these columns together. */
  last_click_spend: number | null;
  /** Full value of every order this entity OPENED. */
  first_click_revenue: number;
  /** Full value of every order this entity CLOSED. Overlaps the above. */
  last_click_revenue: number;
  /** Each side's revenue over the shared selected-window `spend`. Null without orders on
   *  that side or below ₹1,000 of spend — a dash, not a rate on tiny spend.
   *  In the same ratio as the revenue pair, so read a column down, not a
   *  row across. */
  first_click_roas: number | null;
  last_click_roas: number | null;
  /** Null when the source only ever appears as a closer in this window. */
  avg_days_to_convert: number | null;
  avg_sessions: number | null;
  /** The entity's spend over ALL history held, ignoring the selected dates.
   *  Null at source grain and for entities Meta never billed. */
  lifetime_spend: number | null;
  /** Lifetime first-click revenue over lifetime spend, on the same ₹1,000
   *  floor as the windowed pair. Reads lower than the windowed ROAS for an
   *  ad that has been running a while — the window shows its recent form,
   *  this shows what it has returned in total. */
  lifetime_first_click_roas: number | null;
}

export interface FirstClickResponse {
  rows: FirstClickRow[];
  /** Rows in this page. */
  total: number;
  /** Entities matching the filters before the limit. Greater than `total`
   *  means the table is truncated and must say so. */
  matched: number;
  orders_reattributed: number;
  orders_total: number;
  /** Which date the window meant for the FIRST-click side. */
  basis?: "order" | "first_touch";
  /** Orders left OUT because they carried an entity at one end only,
   *  and what they were worth. The section counts a pair or nothing,
   *  which is what makes the two revenue columns total the same — but
   *  that exclusion is real money and has to be shown, or the section
   *  silently got smaller and nobody reading it knows why. */
  orders_unpaired?: number;
  revenue_unpaired?: number;
  /** The window's revenue over EVERY matching entity, not the page.
   *  A headline figure must not move when the row limit changes: summed
   *  over the page these two disagree, because the table sorts by
   *  first-click revenue and the top 200 by that measure are not the top
   *  200 by last-click revenue. */
  first_click_revenue_total?: number;
  last_click_revenue_total?: number;
}

export interface FirstClickParams {
  /** "source" | "ad" | "adset" | "campaign" — what the journey's two ends are keyed on. */
  grain?: string;
  from_date?: string;
  to_date?: string;
  sort?: string;
  /** Sort direction. NULLs stay last either way, so a dash never leads. */
  direction?: "asc" | "desc";
  limit?: number;
  /** Which date the window means for the FIRST-click side. "order"
   *  (default) counts orders that CLOSED in the dates; "first_touch"
   *  counts journeys OPENED in them. The last-click side never moves —
   *  the last touch is the converting session. */
  basis?: "order" | "first_touch";
}

export interface FirstClickDailyRow {
  day: string;
  /** Orders in this window whose journey OPENED on this day. */
  opened_revenue: number;
  opened_orders: number;
  /** Only ever non-zero on the window's first day: orders in this window
   *  whose journey opened BEFORE it. Kept so the days sum to the window,
   *  reported apart so day one is not inflated by a tail of unknown
   *  length. Never add it into `opened_revenue` — it is not same-day
   *  activity, and it moves if the window boundary moves. */
  carried_in_revenue: number;
  carried_in_orders: number;
  /** Orders that CLOSED on this day. Never clamped: the last touch is
   *  the converting session, so it is always in-window. */
  closed_revenue: number;
  closed_orders: number;
  /** The entity's spend when one is named, otherwise every ad's — which
   *  is the account's daily spend, not the spend of these rows. Null at
   *  source grain. */
  spend: number | null;
}

export interface FirstClickDailyResponse {
  rows: FirstClickDailyRow[];
  grain: string;
  entity: string | null;
  opened_total: number;
  carried_in_total: number;
  /** How many journeys the carried-in figure covers. */
  carried_in_orders_total: number;
  closed_total: number;
  spend_total: number | null;
}

export interface FirstClickDailyParams {
  grain?: string;
  from_date?: string;
  to_date?: string;
  /** Scope to one ad id / ad set id / source. Omit for every entity. */
  entity?: string;
}

/** Day-wise first click. `opened_revenue + carried_in_revenue` totals the
 *  window exactly and equals what `fetchFirstClick` reports on
 *  `basis="order"`; `closed_revenue` covers the same orders counted at
 *  their other end, so it must never be added to either. */
export function fetchFirstClickDaily(
  params: FirstClickDailyParams = {},
): Promise<FirstClickDailyResponse> {
  const qs = new URLSearchParams();
  if (params.grain) qs.set("grain", params.grain);
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  if (params.entity) qs.set("entity", params.entity);
  const s = qs.toString();
  return request<FirstClickDailyResponse>(
    `/admin/analytics/first-click/daily${s ? `?${s}` : ""}`,
  );
}

export function fetchFirstClick(params: FirstClickParams = {}): Promise<FirstClickResponse> {
  const qs = new URLSearchParams();
  if (params.grain) qs.set("grain", params.grain);
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  if (params.sort) qs.set("sort", params.sort);
  if (params.direction) qs.set("direction", params.direction);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.basis) qs.set("basis", params.basis);
  const s = qs.toString();
  return request<FirstClickResponse>(`/admin/analytics/first-click${s ? `?${s}` : ""}`);
}

export interface LandingPageParams {
  search?: string;
  /** One of "collections" | "products" | "home" | "pages" | "other"; omit for all pages. */
  page_type?: string;
  /** "men" | "women" | "other"; omit for all. The three partition the
   *  set, so their counts add up to the unfiltered total. */
  gender?: string;
  /** A channel name from the response's `sources`; omit for combined.
   *  Narrows the last-click columns only. */
  source?: string;
  sort?: string;
  from_date?: string;
  to_date?: string;
  limit?: number;
  offset?: number;
}

export function fetchLandingPages(params: LandingPageParams = {}): Promise<LandingPageResponse> {
  const qs = new URLSearchParams();
  if (params.search) qs.set("search", params.search);
  if (params.page_type) qs.set("page_type", params.page_type);
  if (params.gender) qs.set("gender", params.gender);
  if (params.source) qs.set("source", params.source);
  if (params.sort) qs.set("sort", params.sort);
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return request<LandingPageResponse>(`/admin/analytics/landing-pages${s ? `?${s}` : ""}`);
}

export interface LandingPageAdRow {
  landing_page_path: string;
  ad_id: string;
  ad_name: string | null;
  ad_status: string | null;
  campaign_name: string | null;
  adset_name: string | null;
  account_name: string | null;
  preview_link: string | null;
  ad_link: string | null;
  impressions: number | null;
  spend: number | null;
  conv_value: number | null;
  purchases: number | null;
  meta_roas: number | null;
  shopify_orders: number | null;
  shopify_sales: number | null;
  shopify_roas: number | null;
  roas_gap_pct: number | null;
  page_sessions: number | null;
  page_atc_rate: number | null;
  page_bounce_rate: number | null;
  page_cost_per_sess: number | null;
}

export interface LandingPageAdBreakdownResponse {
  rows: LandingPageAdRow[];
  total: number;
}

export function fetchLandingPageAdBreakdown(landingPagePath: string): Promise<LandingPageAdBreakdownResponse> {
  const encoded = landingPagePath.split("/").filter(Boolean).map(encodeURIComponent).join("/");
  return request<LandingPageAdBreakdownResponse>(`/admin/analytics/landing-pages/${encoded}/ads`);
}

// ---------------------------------------------------------------------
// Shopify Explorer -- ad-hoc metric x dimension pivot
// ---------------------------------------------------------------------

export interface ShopifyExplorerField {
  key: string;
  label: string;
}

export interface ShopifyExplorerSchemaDataset {
  key: string;
  label: string;
  date_dimension: string | null;
  dimensions: ShopifyExplorerField[];
  metrics: ShopifyExplorerField[];
}

export interface ShopifyExplorerSchemaResponse {
  datasets: ShopifyExplorerSchemaDataset[];
}

export function fetchShopifyExplorerSchema(): Promise<ShopifyExplorerSchemaResponse> {
  return request<ShopifyExplorerSchemaResponse>(`/admin/analytics/shopify-explorer/schema`);
}

export interface ShopifyExplorerQueryRequest {
  dataset: string;
  dimensions: string[];
  metrics: string[];
  date_from?: string;
  date_to?: string;
  limit?: number;
}

export interface ShopifyExplorerQueryResponse {
  columns: string[];
  rows: Record<string, string | number | null>[];
}

export function queryShopifyExplorer(body: ShopifyExplorerQueryRequest): Promise<ShopifyExplorerQueryResponse> {
  return request<ShopifyExplorerQueryResponse>(`/admin/analytics/shopify-explorer/query`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

// ---------------------------------------------------------------------
// Meta Explorer -- ad-hoc metric x dimension pivot over the full-width
// Meta insights tables (ad_lifecycle / adset_insights / campaign_insights)
// ---------------------------------------------------------------------

export interface MetaExplorerSchemaDataset {
  key: string;
  label: string;
  date_dimension: string | null;
  dimensions: ShopifyExplorerField[];
  metrics: ShopifyExplorerField[];
}

export interface MetaExplorerSchemaResponse {
  datasets: MetaExplorerSchemaDataset[];
}

export function fetchMetaExplorerSchema(): Promise<MetaExplorerSchemaResponse> {
  return request<MetaExplorerSchemaResponse>(`/admin/analytics/meta-explorer/schema`);
}

export interface MetaExplorerQueryRequest {
  dataset: string;
  dimensions: string[];
  metrics: string[];
  date_from?: string;
  date_to?: string;
  limit?: number;
}

export interface MetaExplorerQueryResponse {
  columns: string[];
  rows: Record<string, string | number | null>[];
}

export function queryMetaExplorer(body: MetaExplorerQueryRequest): Promise<MetaExplorerQueryResponse> {
  return request<MetaExplorerQueryResponse>(`/admin/analytics/meta-explorer/query`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

// ---------------------------------------------------------------------
// Customer Journey -- order <-> ad match, extended to the customer
// ---------------------------------------------------------------------

export interface CustomerJourneyOrderRow {
  order_id: string;
  name: string | null;
  total_price: number | null;
  created_at: string | null;
  tier: string | null;
  matched_ad_id: string | null;
  matched_ad_name: string | null;
  matched_campaign_id: string | null;
  matched_campaign_name: string | null;
  customer_id: string | null;
  customer_name: string | null;
  customer_email: string | null;
  customer_city: string | null;
  customer_country: string | null;
  customer_lifetime_orders: number | null;
  customer_lifetime_spend: number | null;
  rfm_group: string | null;
  predicted_spend_tier: string | null;
  customer_cohort_month: string | null;
  days_since_last_order: number | null;
}

export interface CustomerJourneyResponse {
  rows: CustomerJourneyOrderRow[];
  total: number;
  rfm_counts: Record<string, number>;
}

export interface CustomerJourneyParams {
  rfm_group?: string;
  tier?: string;
  only_matched?: boolean;
  only_with_customer?: boolean;
  search?: string;
  sort?: "created_at" | "total_price" | "customer_lifetime_spend";
  limit?: number;
  offset?: number;
}

export function fetchCustomerJourney(params: CustomerJourneyParams = {}): Promise<CustomerJourneyResponse> {
  const qs = new URLSearchParams();
  if (params.rfm_group) qs.set("rfm_group", params.rfm_group);
  if (params.tier) qs.set("tier", params.tier);
  if (params.only_matched) qs.set("only_matched", "true");
  if (params.only_with_customer) qs.set("only_with_customer", "true");
  if (params.search) qs.set("search", params.search);
  if (params.sort) qs.set("sort", params.sort);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return request<CustomerJourneyResponse>(`/admin/analytics/customer-journey${s ? `?${s}` : ""}`);
}

export interface CustomerJourneyDetailOrderRow {
  order_id: string;
  name: string | null;
  total_price: number | null;
  created_at: string | null;
  tier: string | null;
  matched_ad_id: string | null;
  matched_ad_name: string | null;
  matched_campaign_name: string | null;
}

export interface CustomerJourneyDetailResponse {
  customer_id: string;
  customer_name: string | null;
  email: string | null;
  lifetime_orders: number | null;
  lifetime_spend: number | null;
  rfm_group: string | null;
  predicted_spend_tier: string | null;
  first_order_date: string | null;
  last_order_date: string | null;
  orders: CustomerJourneyDetailOrderRow[];
  ads_touched: string[];
}

export function fetchCustomerJourneyDetail(customerId: string): Promise<CustomerJourneyDetailResponse> {
  return request<CustomerJourneyDetailResponse>(`/admin/analytics/customer-journey/${encodeURIComponent(customerId)}`);
}

// ---------------------------------------------------------------------
// CPIS -- cost per NCP / cost per item sold, by master SKU
// ---------------------------------------------------------------------

export type CpisWindow = "1d" | "7d" | "30d";

export interface CpisRow {
  master_sku: string;
  window_key: CpisWindow;
  window_from: string | null;
  window_to: string | null;
  units_sold: number | null;
  ending_inventory_units: number | null;
  avg_sell_through_rate: number | null;
  matched_ad_count: number | null;
  // Windowed metrics (computed from raw_dump_meta) — respect the picked window.
  ad_spend: number | null;
  ncp_count: number | null;
  cost_per_ncp: number | null;
  cost_per_unit_sold: number | null;
  // Lifetime reference values (from cpis_by_sku direct storage) so the
  // UI can show "windowed / lifetime" pairs.
  ad_spend_lifetime: number | null;
  ncp_count_lifetime: number | null;
}

export interface CpisResponse {
  rows: CpisRow[];
  total: number;
}

export interface CpisParams {
  window?: CpisWindow;
  search?: string;
  only_matched?: boolean;
  sort?: "ad_spend" | "cost_per_ncp" | "cost_per_unit_sold" | "units_sold";
  limit?: number;
  offset?: number;
}

export function fetchCpis(params: CpisParams = {}): Promise<CpisResponse> {
  const qs = new URLSearchParams();
  if (params.window) qs.set("window", params.window);
  if (params.search) qs.set("search", params.search);
  if (params.only_matched) qs.set("only_matched", "true");
  if (params.sort) qs.set("sort", params.sort);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return request<CpisResponse>(`/admin/analytics/cpis${s ? `?${s}` : ""}`);
}

export interface CpisMatchedAdRow {
  ad_id: string;
  ad_name: string | null;
  ad_effective_status: string | null;
  account_name: string | null;
  category: string | null;
  spend: number | null;
  ncp_count: number | null;
  conv_value: number | null;
  roas: number | null;
  cost_per_ncp: number | null;
  impressions: number | null;
  clicks: number | null;
  ctr: number | null;
}

export interface CpisMatchedAdsResponse {
  master_sku: string;
  ads: CpisMatchedAdRow[];
}

export function fetchCpisMatchedAds(masterSku: string): Promise<CpisMatchedAdsResponse> {
  return request<CpisMatchedAdsResponse>(`/admin/analytics/cpis/${encodeURIComponent(masterSku)}/ads`);
}

// ---------------------------------------------------------------------
// CPIS via UTM-attributed orders (order.utm_content -> ad_id,
// order.line_items.sku -> master_sku). Real attribution, not correlation.
// See app/services/gold/cpis_utm.py for the module-level rationale.
// ---------------------------------------------------------------------

export type CpisUtmWindow = "7d" | "30d" | "90d";

export type CpisUtmSort =
  | "ad_spend"
  | "attributed_orders"
  | "attributed_units"
  | "attributed_revenue"
  | "cost_per_order"
  | "cost_per_unit_sold"
  | "roas";

export interface CpisUtmRow {
  master_sku: string;
  window_key: CpisUtmWindow;
  window_from: string | null;
  window_to: string | null;
  // Product context (from raw_dump_shopify products with SKU-tag match)
  product_name: string | null;
  category: string | null;
  product_type_count: number | null;
  price_min: number | null;
  price_max: number | null;
  variant_count: number | null;
  available_variant_count: number | null;
  // Name-matched (primary attribution: SKU code in ad_name)
  name_matched_ads: number | null;
  name_matched_spend: number | null;
  // UTM-matched spend (2026-09-02). For each SKU, sum of windowed spend
  // for the SET of ad_ids that appeared in this SKU's UTM-attributed
  // orders. Answers "how much did I spend on ads that actually reached
  // buyers of this SKU?" -- much broader than name_matched (which only
  // catches ads NAMED after the SKU). Deliberately double-counts across
  // SKUs -- an ad selling SMCP+SDCP counts 100% for both.
  utm_matched_ads: number | null;
  utm_matched_spend: number | null;
  utm_matched_ncp: number | null;
  name_matched_ncp: number | null;
  name_matched_roas_lifetime: number | null;
  name_matched_nc_roas: number | null;
  active_creative_count: number | null;
  winning_creative_count: number | null;
  /** The same counts over the distinct assets those ads run. */
  name_matched_assets?: number | null;
  utm_matched_assets?: number | null;
  active_asset_count?: number | null;
  winning_asset_count?: number | null;
  active_spend_per_day: number | null;
  lc_avg_order_value: number | null;
  lc_avg_qty_per_order: number | null;
  // Sparkline: daily spend series for the picked window + previous
  // period total (same-length days before window_from) for a % change
  // comparison. Nulls when no name-matched ads had any spend.
  spend_trend_current: number[] | null;
  spend_trend_prev_total: number | null;
  // Inventory -- ONE Shopify source (2026-09-04). units_in_stock and
  // both in-stock rates roll up from raw_dump_shopify
  // products.variants[].inventoryQuantity on master_sku, so they
  // reconcile with each other and with variant_count above. Rates are
  // 0-100 percentages, already rounded to 1dp server-side.
  units_in_stock: number | null;
  // Denominator for variant_in_stock_rate. NOT variant_count above:
  // that counts non-price-test listings (the catalogue entry), this
  // counts every variant SKU holding stock (the inventory).
  variant_total_ct: number | null;
  variant_in_stock_ct: number | null;
  variant_in_stock_rate: number | null;
  // size_* counts DISTINCT sizes (the _<size> suffix on the variant
  // SKU) still available in ANY color -- catches size-run gaps the
  // variant rate hides. null when the SKU has no size-suffixed variants.
  size_total_ct: number | null;
  size_in_stock_ct: number | null;
  size_in_stock_rate: number | null;
  // Per-size stock breakdown, e.g. {"XS":12, "S":65, "M":29, ...}.
  // Not in the main table; kept for CSV export and drilldown.
  stock_by_size: Record<string, number | null> | null;
  // MapleMonk inventory-planning (variant-latest, aggregated per
  // master_sku from bq_inventory_daily's 90-day pull)
  mm_as_of_date: string | null;
  mm_variant_ct: number | null;
  mm_current_stock: number | null;
  mm_total_inprogress: number | null;
  mm_daily_quantity: number | null;
  mm_t45_quantity: number | null;
  mm_total_sales_45d: number | null;
  // Every DoQ variant MapleMonk publishes, aggregated to master SKU
  // (AVG across variants -- DoQ is a per-variant rate).
  mm_doq_7: number | null;
  mm_doq_15: number | null;
  mm_doq_30: number | null;
  mm_doq_45: number | null;
  mm_doq_90: number | null;
  mm_doq_365: number | null;
  mm_doq_7_30: number | null;
  mm_doq_30_45: number | null;
  mm_weighted_doq_45: number | null;
  mm_weightage_doq: number | null;
  mm_monthly_doq: number | null;
  mm_yearly_doq: number | null;
  mm_v_doq: number | null;
  mm_oos_days_30: number | null;
  mm_oos_days_90: number | null;
  mm_lead_time: number | null;
  mm_buffer_days: number | null;
  // Business-model columns (2026-09-03, matches ops sheet formulas):
  //   COGS = SP*35%, Gross Margin % = 65%, LOG&RTN = SP*10%, Contribution = SP*55%
  selling_price: number | null;
  cogs: number | null;
  gross_margin_pct: number | null;
  contribution_margin: number | null;
  logistics_return: number | null;
  // DoQ (Daily Order Quantity): mean units sold per day over the
  // trailing 30 days, from Shopify. A RATE (units/day), not days --
  // which is what makes total_doh = units_in_stock / daily_order_qty
  // come out in days. Replaces the MapleMonk mm_doq_30 column, which
  // was itself already a days figure; the two are not interchangeable.
  daily_order_qty: number | null;
  units_sold_30d: number | null;
  // ISO timestamp of the Shopify products snapshot behind
  // units_in_stock and the price ladder. Shown on the KPI tile so a
  // stale ingest doesn't read as a stock movement.
  inventory_as_of: string | null;
  ip_doq: number | null;
  total_doh: number | null;
  oos_pct: number | null;
  /** Days the worst variant was out of stock in the trailing 30. Replaces
   *  mm_oos_days_30, which froze at 2026-10-01 with the BigQuery pull. */
  oos_days_30: number | null;
  tentative_replenish_date: string | null;
  halo_sale_pct: number | null;
  pipeline_avail_to_test: number | null;
  // Per-SKU untested-asset backlog counts. Rendered as three columns
  // in the CPIS table so a merchant can see "how many videos / graphics
  // / influencer posts I still have queued for this SKU."
  // Influencer is 0 for every SKU today (SIF-<n>-P<n> nomenclature
  // carries no product code); tooltip explains.
  untested_video_ct: number | null;
  untested_graphic_ct: number | null;
  /** Assets that HAVE run but spent nothing in the picked window --
   *  proven creative sitting idle. SKU comes from the ad the asset ran
   *  under, not the asset's own nomenclature, which is why influencer
   *  has a real count here and none in the untested columns. */
  tested_idle_video_ct: number | null;
  tested_idle_graphic_ct: number | null;
  tested_idle_influencer_ct: number | null;
  untested_influencer_ct: number | null;
  // Return metrics from BQ (MapleMonk consolidated returns, joined
  // per-window). null when the SKU has no rows in master_sku_returns
  // (small / new SKU with no return history yet).
  return_rate_pct: number | null;
  return_units: number | null;
  refund_value: number | null;
  // gross ROAS * (1 - return_rate/100). Same nulling behaviour.
  net_roas: number | null;
  // Creative-testing cadence: 1 test / week per 1L of weekly ad spend.
  // Compare against untested_video_ct + untested_graphic_ct to see if
  // the backlog covers next week's requirement.
  weekly_ad_spend: number | null;
  required_creatives_per_week: number | null;
  // UTM-attributed (secondary comparison signal). Two spend allocations
  // populated in one refresh pass -- attribution-mode toggle picks which
  // to render:
  //   equal   : each order carries the same slice of ad spend, then
  //             within-order split by line-item revenue
  //   value_weighted : each order carries spend proportional to its own
  //                    value (bigger baskets absorb more)
  // Both reconcile to the exact same total Meta ad-spend.
  attributed_orders: number | null;
  attributed_units: number | null;
  attributed_revenue: number | null;
  matched_ad_count: number | null;
  ad_spend: number | null;              // equal-per-order
  cost_per_order: number | null;
  cost_per_unit_sold: number | null;
  roas: number | null;
  ad_spend_vw: number | null;           // value-weighted
  cost_per_order_vw: number | null;
  cost_per_unit_sold_vw: number | null;
  /** CPIS spec Step 8. acos = allocated spend / product sales, as a
   *  percentage. break_even_cpis = unit profit before ads, the most one
   *  unit can carry in ad spend before it loses money. headroom =
   *  break_even_cpis - CPIS; NEGATIVE means every unit sold loses money.
   *  break_even_cpis has no _vw twin -- it is a property of the product,
   *  not of how spend was allocated. */
  /** Basket value of the attributed orders, counted once per order.
   *  attributed_revenue is this SKU's own lines only, so order_revenue
   *  is always >= it. This is what LC AOV divides. */
  order_revenue: number | null;
  /** Total units in those same baskets, every SKU counted. The
   *  unit-count twin of order_revenue; equals attributed_units +
   *  halo_units. */
  order_units: number | null;
  /** Everything this SKU sold in the window, from every order.
   *  attributed_revenue is the part that orders naming a Meta ad sold. */
  total_revenue?: number | null;
  total_units?: number | null;
  acos: number | null;
  acos_vw: number | null;
  break_even_cpis: number | null;
  headroom: number | null;
  headroom_vw: number | null;
  roas_vw: number | null;
  // Halo counterpart -- basket effect from the same ad-driven orders.
  // Not counted in CPIS / ROAS (those use primary only).
  halo_orders: number | null;
  halo_units: number | null;
  halo_revenue: number | null;
  halo_spend: number | null;
  primary_weight: number | null;
  // Derived: attributed_revenue / attributed_units
  avg_selling_price: number | null;
}

export type CpisAttributionMode = "equal" | "value_weighted";

export interface CpisUtmResponse {
  rows: CpisUtmRow[];
  total: number;
  attribution_mode: "equal" | "value_weighted";
  // Reconciliation totals for the picked window (added 2026-09-03).
  // The KPI strip surfaces these so the "Ad spend" tile reflects the
  // true Meta window total, not just the paginated-row sum:
  //   meta_total_spend   Meta actual spend in the window (from silver)
  //   attributed_spend   slice attributed to a catalog SKU (across ALL SKUs)
  //   untethered_spend   meta_total_spend - attributed_spend
  meta_total_spend: number | null;
  attributed_spend: number | null;
  untethered_spend: number | null;
  //   untethered_*       why the untethered slice is untethered. The
  //                      three always sum to untethered_spend:
  //                        ad_unknown    an order named the ad but the
  //                                      ad is missing from ad_lifecycle
  //                        lag           the ad converted in the window,
  //                                      on a different day than it spent
  //                        no_conversion the ad drove no attributed order
  untethered_ad_unknown: number | null;
  untethered_lag: number | null;
  untethered_no_conversion: number | null;
  /** Newest day meta_total_spend actually covers. Earlier than the
   *  requested end whenever Meta has not landed the tail of the window
   *  yet, so the KPI strip labels itself with this rather than with
   *  the dates the user picked. */
  spend_through: string | null;
  /** DISTINCT attributed orders in the window. The per-SKU
   *  attributed_orders column counts orders CONTAINING that SKU, so
   *  summing it across SKUs double-counts mixed baskets; this does not. */
  attributed_orders_distinct: number | null;
  /** How the allocated spend reached a product (Equal / Order only):
   *  straight from a one-product page, shared by a mixed page's orders,
   *  or the fallback share (no link, or no order on the page). */
  spend_direct?: number | null;
  spend_shared?: number | null;
  spend_fallback?: number | null;
  /** Meta orders in the window and how many name a known ad. Only those
   *  can carry spend; the rest are unattributed Meta orders. */
  meta_orders?: number | null;
  meta_orders_identified?: number | null;
  meta_revenue_unidentified?: number | null;
  /** Product sales over every SKU: from orders naming a Meta ad, and
   *  from all orders. */
  paid_revenue?: number | null;
  total_revenue?: number | null;
  /** Ads and spend by how each ad was tied to a product: its asset, its
   *  name, a manual tag, or untagged (still on the landing-page rule). */
  product_routes?: { route: string; ads: number; spend: number }[] | null;
}

export type CpisUntaggedAd = {
  ad_id: string;
  ad_name: string | null;
  account_name: string | null;
  reason: string | null;
  asset_id: string | null;
  landing_page_url: string | null;
  spend: number;
};

/** Spending ads no asset, ad name or manual tag ties to a product. */
export function fetchCpisUntaggedAds(
  params: { window?: CpisUtmWindow; from_date?: string; to_date?: string; limit?: number } = {},
): Promise<{ window_from: string; window_to: string; ads: CpisUntaggedAd[] }> {
  const qs = new URLSearchParams();
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.from_date && params.to_date) {
    qs.set("from_date", params.from_date);
    qs.set("to_date", params.to_date);
  } else if (params.window) {
    qs.set("window", params.window);
  }
  return request(`/admin/analytics/cpis-utm/untagged-ads?${qs}`);
}

export interface CpisUtmParams {
  window?: CpisUtmWindow;
  attribution_mode?: "equal" | "value_weighted";
  // Custom date range. When both are set, overrides `window` and pulls
  // a summed row set from cpis_by_sku_daily on the fly.
  from_date?: string;    // YYYY-MM-DD
  to_date?:   string;    // YYYY-MM-DD
  search?: string;
  // Default false server-side: the table shows the whole live catalogue,
  // with attribution columns at zero for SKUs no ad drove. Set true to
  // narrow to SKUs with at least one attributed order in the window.
  only_matched?: boolean;
  // Include archived SKUs -- zero stock, no active listing, nothing sold
  // in 30 days. ~11 of the 97 master SKUs. Off by default.
  include_archived?: boolean;
  sort?: CpisUtmSort;
  limit?: number;
  offset?: number;
}

export interface CpisDailyPoint {
  day: string;
  ad_spend: number;
  attributed_orders: number;
}

export interface CpisDailySeriesResponse {
  window_from: string | null;
  window_to: string | null;
  points: CpisDailyPoint[];
  max_spend: number;
  max_orders: number;
  /** Where the series really ends, when the newest days were partial. */
  truncated_to: string | null;
}

export function fetchCpisDailySeries(params: {
  window?: string; from_date?: string; to_date?: string;
  attribution_mode?: "equal" | "value_weighted";
} = {}): Promise<CpisDailySeriesResponse> {
  const qs = new URLSearchParams();
  if (params.from_date && params.to_date) {
    qs.set("from_date", params.from_date);
    qs.set("to_date", params.to_date);
  } else if (params.window) {
    qs.set("window", params.window);
  }
  if (params.attribution_mode) qs.set("attribution_mode", params.attribution_mode);
  return request<CpisDailySeriesResponse>(
    `/admin/analytics/cpis-utm/daily-series?${qs}`);
}

export function fetchCpisUtm(params: CpisUtmParams = {}): Promise<CpisUtmResponse> {
  const qs = new URLSearchParams();
  if (params.attribution_mode) qs.set("attribution_mode", params.attribution_mode);
  if (params.from_date && params.to_date) {
    qs.set("from_date", params.from_date);
    qs.set("to_date",   params.to_date);
  } else if (params.window) {
    qs.set("window", params.window);
  }
  if (params.search) qs.set("search", params.search);
  if (params.only_matched !== undefined) qs.set("only_matched", String(params.only_matched));
  if (params.include_archived) qs.set("include_archived", "true");
  if (params.sort) qs.set("sort", params.sort);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return request<CpisUtmResponse>(`/admin/analytics/cpis-utm${s ? `?${s}` : ""}`);
}

export interface CpisSpendTrendResponse {
  master_sku: string;
  window_key: CpisUtmWindow;
  window_from: string | null;
  window_to: string | null;
  spend_trend_current: number[];
  spend_trend_prev_total: number | null;
}

export function fetchCpisSpendTrends(
  masterSkus: string[], window: CpisUtmWindow, fromDate?: string, toDate?: string,
): Promise<{ rows: CpisSpendTrendResponse[] }> {
  return request("/admin/analytics/cpis-utm/spend-trends", {
    method: "POST",
    body: JSON.stringify({
      master_skus: [...new Set(masterSkus)].sort(), window,
      ...(fromDate && toDate ? { from_date: fromDate, to_date: toDate } : {}),
    }),
  });
}

// ---------------------------------------------------------------------
// Instagram — per-post Silver read over public.insta_data
// ---------------------------------------------------------------------

export interface InstagramPostRow {
  id: string;
  source_id: string | null;
  media_id: string | null;
  ig_object_id: string | null;
  username: string | null;
  media_owner_username: string | null;
  caption: string | null;
  media_url: string | null;
  thumbnail_url: string | null;
  media_type: string | null;
  media_product_type: string | null;
  media_audio_type: string | null;
  permalink: string | null;
  shortcode: string | null;
  posted_at: string | null;
  is_comment_enabled: boolean | null;
  is_shared_to_feed: boolean | null;
  is_ai_generated: boolean | null;
  like_count: number | null;
  comments_count: number | null;
  total_like_count: number | null;
  total_comments_count: number | null;
  total_views_count: number | null;
  saved_count: number | null;
  shares_count: number | null;
  reposts_count: number | null;
  insights_reach: number | null;
  insights_views: number | null;
  avg_watch_time_ms: number | null;
  total_watch_time_ms: number | null;
  reels_skip_rate_pct: number | null;
  insights_follows: number | null;
  insights_profile_visits: number | null;
  insights_profile_activity: number | null;
  insights_navigation: number | null;
  insights_replies: number | null;
  insights_total_interactions: number | null;
  ingested_at: string | null;
}

export interface InstagramProfile {
  username: string | null;
  ig_user_id: string | null;
  biography: string | null;
  website: string | null;
  profile_picture_url: string | null;
  followers_count: number | null;
  follows_count: number | null;
  media_count: number | null;
}

export interface InstagramSummary {
  total_posts: number;
  total_reach: number;
  total_views: number;
  total_likes: number;
  total_comments: number;
  avg_engagement_rate_pct: number | null;
  media_type_counts: Record<string, number>;
  profiles: InstagramProfile[];
  silver_last_ingested_at: string | null;
}

export interface InstagramPostsResponse {
  rows: InstagramPostRow[];
  total: number;
  summary: InstagramSummary;
}

export type InstagramSort =
  | "posted_at"
  | "like_count"
  | "comments_count"
  | "insights_reach"
  | "insights_views"
  | "total_views_count"
  | "insights_total_interactions";

export interface InstagramParams {
  username?: string;
  media_type?: string;
  media_product_type?: string;
  search?: string;
  from_date?: string;
  to_date?: string;
  sort?: InstagramSort;
  limit?: number;
  offset?: number;
}

export function fetchInstagram(params: InstagramParams = {}): Promise<InstagramPostsResponse> {
  const qs = new URLSearchParams();
  if (params.username) qs.set("username", params.username);
  if (params.media_type) qs.set("media_type", params.media_type);
  if (params.media_product_type) qs.set("media_product_type", params.media_product_type);
  if (params.search) qs.set("search", params.search);
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  if (params.sort) qs.set("sort", params.sort);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return request<InstagramPostsResponse>(`/admin/analytics/instagram${s ? `?${s}` : ""}`);
}

// ---------------------------------------------------------------------
// Saturation curve -- real Python-computed power-law fit (spend vs.
// conversions), not a canned table
// ---------------------------------------------------------------------

export type SaturationYMetric = "ncp_count" | "purchases" | "ftewv_count";

export interface SaturationPoint {
  ad_id: string;
  ad_name: string | null;
  spend: number;
  y: number;
}

export interface SaturationFit {
  a: number;
  b: number;
  r_squared: number;
  is_saturating: boolean;
  curve_points: { x: number; y: number }[];
}

export interface SaturationCurveResponse {
  y_metric: SaturationYMetric;
  y_label: string;
  points: SaturationPoint[];
  fit: SaturationFit | null;
  excluded_zero_or_missing: number;
}

export interface SaturationCurveParams {
  y_metric?: SaturationYMetric;
  master_sku?: string;
  category?: string;
  account_name?: string;
}

export function fetchSaturationCurve(params: SaturationCurveParams = {}): Promise<SaturationCurveResponse> {
  const qs = new URLSearchParams();
  if (params.y_metric) qs.set("y_metric", params.y_metric);
  if (params.master_sku) qs.set("master_sku", params.master_sku);
  if (params.category) qs.set("category", params.category);
  if (params.account_name) qs.set("account_name", params.account_name);
  const s = qs.toString();
  return request<SaturationCurveResponse>(`/admin/analytics/saturation-curve${s ? `?${s}` : ""}`);
}

// ---------------------------------------------------------------------
// Overview summary -- powers the Dashboard tab's widget tiles
// ---------------------------------------------------------------------

export interface BreakdownItem {
  label: string;
  value: number;
}

export interface TopLandingPage {
  landing_page_path: string;
  sessions: number;
  ad_spend: number;
}

export interface TopCpisSku {
  master_sku: string;
  ad_spend: number;
  cost_per_ncp: number | null;
}

// Silver-table refresh cascade -- fires the 3 CPIS refresh scripts in
// sequence as a background asyncio task. Returns a run_id that can be
// used to tail progress via /logs?run_id=<id>.
export interface RefreshSilverResponse {
  run_id: string;
  started_at: string;
  scripts: string[];
}

export function triggerSilverRefresh(): Promise<RefreshSilverResponse> {
  return request<RefreshSilverResponse>(`/admin/refresh/silver-all`, { method: "POST" });
}

// CPIS data-freshness probe. Used to cap the date-range picker's
// default to_date to the freshest day the underlying tables have --
// avoids showing empty ranges when a merchant opens the page.
export interface CpisDataFreshness {
  max_meta_day: string | null;    // freshest Meta insight day (YYYY-MM-DD)
  max_orders_day: string | null;  // freshest Shopify processed_at day
  max_daily_day: string | null;   // freshest day in cpis_by_sku_daily
  distinct_skus: number;
  computed_at: string;
}

export function fetchCpisDataFreshness(): Promise<CpisDataFreshness> {
  return request<CpisDataFreshness>(`/admin/analytics/cpis-utm/data-freshness`);
}

// Untested assets — three media types (video / graphic / influencer),
// each backed by its own mirrored table from the legacy CTD dashboard.
// The endpoint normalizes them to a common row shape so a single UI
// component renders all three with media-aware column tweaks.
export type UntestedMedia = "video" | "graphic" | "influencer";

export interface UntestedAssetRow {
  id: string;
  media: UntestedMedia;
  title: string | null;             // username (inf) / product (graphic) / null (video)
  nomenclature: string | null;
  kind: string | null;              // asset_type / graphic_type / content_type
  sub_kind: string | null;          // category / audience_type / deliverable_type
  link: string | null;
  thumbnail: string | null;
  date_produced: string | null;
  created_at: string | null;
  /** Where the RECORD came from — "database" (a live Supabase register
   *  the team maintains today) or "historical" (a Google Sheet from
   *  before those registers existed). Different things to act on: a
   *  database asset that never ran is a live backlog item; a sheet asset
   *  that never ran is mostly archive. */
  /** Ads whose name carries this asset's id. 0 IS "untested". */
  matched_ads: number;
  origin: "database" | "historical";
  source_system: string;
  /** Every link the register holds, labelled, in column order. Graphics
   *  carries up to five (link_1..3, creative, reference_links). */
  links: { label: string; url: string }[];
  candidate_master_sku: string | null;
  matched_master_sku: string | null;
  sku_attributed_orders: number | null;
  sku_ad_spend: number | null;
  sku_cost_per_order: number | null;
}

export interface UntestedAssetsResponse {
  media: UntestedMedia;
  total_rows: number;
  with_sku_match: number;
  without_sku_match: number;
  from_database: number;
  from_historical: number;
  /** The whole register, so "untested" has a denominator. */
  register_total: number;
  matched_assets: number;
  matched_ads: number;
  /** The DAM population: assets the register holds a link for. An asset
   *  with no link cannot be tested, so it is a data gap rather than a
   *  testing backlog. dam_tested + dam_untested === dam_total. */
  dam_total: number;
  dam_tested: number;
  dam_untested: number;
  /** Register rows with no link at all. dam_total + without_link ===
   *  total_rows when match_state is "all". */
  without_link: number;
  rows: UntestedAssetRow[];
  computed_at: string;
}

export interface UntestedAssetsParams {
  media?: UntestedMedia;
  /** untested (default) / matched / all. "all" is what makes the
   *  matched_ads column worth reading. */
  match_state?: "untested" | "matched" | "all";
  has_sku?: boolean;
  /** The DAM filter. true = only assets with a link (the set that
   *  can actually be tested), false = only those without. */
  has_link?: boolean;
}

export function fetchUntestedAssets(params: UntestedAssetsParams = {}): Promise<UntestedAssetsResponse> {
  const q = new URLSearchParams();
  if (params.media) q.set("media", params.media);
  if (params.has_sku !== undefined) q.set("has_sku", String(params.has_sku));
  if (params.has_link !== undefined) q.set("has_link", String(params.has_link));
  if (params.match_state) q.set("match_state", params.match_state);
  const qs = q.toString();
  return request<UntestedAssetsResponse>(`/admin/analytics/untested${qs ? `?${qs}` : ""}`);
}

// Dashboard tab -- per-widget fetchers. Fire in parallel and render
// each widget as its own data arrives (progressive loading).
export interface DashboardKpis {
  total_spend: number;
  total_impressions: number;
  total_shopify_revenue: number;
  total_shopify_orders: number;
  /** The Meta-driven slice of the two above, selected by the same
   *  utm_source rule that builds `total_sessions` (meta_sessions).
   *  The session band divides by Meta sessions, so it must use these
   *  and not the all-traffic totals. */
  meta_shopify_revenue?: number;
  meta_shopify_orders?: number;
  /** Meta + Google Ads + Kwikchat. The all-traffic tabs divide by
   *  this; only the Meta tab divides by `total_spend` alone. */
  google_spend?: number;
  kwikchat_spend?: number;
  blended_spend?: number;
  /** Days of the window whose Kwikchat figure is the flat estimate. */
  kwikchat_estimated_days?: number;
  /** Customers whose FIRST EVER Shopify order falls inside the selected
   *  window — acquired in it, not merely active in it. Windowed on the
   *  same calendar as `total_spend`, so Acquisition MER divides two
   *  figures covering one period.
   *
   *  OPTIONAL, though the server always sends it. `request()` casts the
   *  JSON without validating it, and useCachedFetch serves payloads out
   *  of sessionStorage for five minutes — so a tab opened before this
   *  field shipped, or one talking to an older server mid-deploy, hands
   *  back an object that is missing it. Typed honestly so the compiler
   *  makes callers handle that instead of throwing
   *  `Cannot read properties of undefined` at render. */
  new_customers?: number;
  /** What those customers spent on that first order. Optional for the
   *  same reason as `new_customers`. */
  new_customer_revenue?: number;
  /** Set only when a window reaches back past the daily spend table's floor
   *  (2025-12-29). Spend/impressions before that day are missing, so the
   *  figure is partial -- surface it rather than let it read as a decline. */
  spend_data_from?: string | null;
}

export interface DashboardSessions {
  /** Meta-driven sessions -- what the session ratios divide by, since
   *  their numerators (ad spend, attributed revenue, attributed orders)
   *  are all Meta's. */
  total_sessions: number | null;
  /** All traffic, for stating what share of it Meta accounts for. */
  all_sessions: number | null;
  /** GA4 revenue ÷ GA4 active user-DAYS over the selected range, both
   *  figures GA4's own. Summed from a daily table, so it answers every
   *  date range rather than only stored presets.
   *
   *  It is NOT GA4's own window ARPU and will read lower: GA4
   *  deduplicates active users per query, so someone active on eight
   *  days is one user there and eight user-days here — 31.42 against
   *  GA4's 37.52 over a 30-day window. The card names the denominator. */
  ga4_arpu?: number | null;
  /** User-days over the range, not unique users. */
  ga4_active_users?: number | null;
  ga4_revenue?: number | null;
  /** GA4's own session and purchase counts, for the Google tab.
   *  ALL traffic: GA4 cannot be narrowed to Meta from the data we
   *  hold -- its landing pages carry no query string and its
   *  channel_group files most Meta traffic under Organic Social. */
  ga4_sessions?: number | null;
  ga4_purchases?: number | null;
  session_data_from: string | null;
  session_data_to: string | null;
  available_days: number;
}

export interface DashboardSessionTrendPoint {
  day: string;
  sessions: number | null;
  ad_spend: number | null;
  attributed_revenue: number;
  attributed_orders: number;
  cost_per_session: number | null;
  revenue_per_session: number | null;
  /** Fraction: 0.05 means 5%. */
  conversion_rate: number | null;
  /** GA4 revenue ÷ GA4 active users for THIS day. Exact at day grain —
   *  one day is one deduplication window — unlike the card's figure,
   *  which sums these denominators and so counts a repeat visitor once
   *  per day. Null where GA4 has no row for the day. */
  ga4_arpu?: number | null;
  ga4_active_users?: number | null;
  /** The same three ratios on GA4's own figures, so the chart can
   *  follow the source tab. GA4 is all traffic, so
   *  `ga4_cost_per_session` is Meta spend over every GA4 session --
   *  the one line here that mixes two sources. */
  ga4_sessions?: number | null;
  ga4_cost_per_session?: number | null;
  ga4_revenue_per_session?: number | null;
  ga4_conversion_rate?: number | null;
  /** Shopify's whole shop -- every traffic source, the superset the
   *  Meta figures above are a part of. */
  /** Meta + Google Ads + Kwikchat for the day. */
  blended_spend?: number | null;
  all_sessions?: number | null;
  all_revenue?: number;
  all_orders?: number;
  all_cost_per_session?: number | null;
  all_revenue_per_session?: number | null;
  all_conversion_rate?: number | null;
}

export interface DashboardSessionTrend {
  points: DashboardSessionTrendPoint[];
  spend_data_from: string | null;
  spend_data_to: string | null;
}

/** `?date_from=&date_to=` when both are given, else no query string —
 *  an empty range must hit the same URL the unfiltered tile caches under. */
function dashboardRange(from?: string | null, to?: string | null): string {
  return from && to
    ? `?date_from=${encodeURIComponent(from)}&date_to=${encodeURIComponent(to)}`
    : "";
}

// Unwindowed, kpis + category read ad_performance_summary (lifetime, all
// history). Given a range they switch to insights_daily_by_ad, which only
// reaches back to 2025-12-29 — hence spend_data_from on the response.
export const fetchDashboardKpis = (from?: string | null, to?: string | null) =>
  request<DashboardKpis>(`/admin/analytics/dashboard/kpis${dashboardRange(from, to)}`);
export const fetchDashboardSessions = (from?: string | null, to?: string | null) =>
  request<DashboardSessions>(`/admin/analytics/dashboard/sessions${dashboardRange(from, to)}`);
export const fetchDashboardSessionTrend = (from?: string | null, to?: string | null) =>
  request<DashboardSessionTrend>(`/admin/analytics/dashboard/session-trend${dashboardRange(from, to)}`);
/** One day of the MER series. `mer` is null where a day has revenue but
 *  no spend recorded yet -- Meta reports a day behind. */
export interface BlendedMerPoint {
  day: string;
  revenue: number;
  meta_spend: number;
  google_spend: number;
  kwikchat_spend: number;
  mer: number | null;
}

export interface BlendedMerResponse {
  revenue: number;
  meta_spend: number;
  google_spend: number;
  /** A flat placeholder until real figures arrive. Omitting it made
   *  every spend-divided ratio read high. */
  kwikchat_spend: number;
  /** Days in the window still carrying the estimate. Non-zero means
   *  the card must say so. */
  kwikchat_estimated_days: number;
  total_spend: number;
  mer: number | null;
  google_share_of_spend: number | null;
  points: BlendedMerPoint[];
  days_missing_meta: number;
  days_missing_google: number;
  /** The window actually measured: the days BOTH platforms report,
   *  inside whatever range was asked for. Often narrower than the
   *  picker, since Meta's spend lands a day behind Google's. */
  window_from: string | null;
  window_to: string | null;
  window_clamped: boolean;

  /** The media plan's D2C block, over the same window. */
  new_customers: number;
  returning_customers: number;
  sales_first_time: number;
  sales_returning: number;
  /** returning / (new + returning). NOT the plan's cell, which divides
   *  by new + RTO-adjusted-new + returning and so counts the new cohort
   *  twice — 19.64% there against 32.8% on the same inputs. */
  returning_customer_pct: number | null;
  /** returning sales / (first-time + returning). Matches the plan. */
  returning_revenue_pct: number | null;
  /** (Meta + Google) ÷ new customers. The plan adds Kwikchat and uses
   *  an RTO-adjusted denominator, so it reads higher. */
  blended_cac: number | null;
}

export const fetchDashboardBlendedMer = (from?: string | null, to?: string | null) =>
  request<BlendedMerResponse>(`/admin/analytics/dashboard/blended-mer${dashboardRange(from, to)}`);
/** One PERIOD of the media plan's Blended MER tab -- month, quarter or
 *  year. Every figure is recomputed from the daily rows at that grain,
 *  never averaged up from monthly results. */
export interface MerMonth {
  /** First day of the period. */
  month: string;
  revenue: number;
  meta_spend: number;
  google_spend: number;
  kwikchat_spend: number;
  kwikchat_estimated: boolean;
  ad_spend: number;
  meta_claimed: number;
  meta_mer: number | null;
  google_claimed: number;
  google_mer: number | null;
  platform_claimed: number;
  platform_mer: number | null;
  mer: number | null;
  a_mer: number | null;
  blended_cac: number | null;
  new_customers: number;
  returning_customers: number;
  sales_first_time: number;
  sales_returning: number;
  returning_customer_pct: number | null;
  returning_revenue_pct: number | null;
  contribution_margin: number | null;
  contribution_margin_pct: number | null;
  incremental_roas: number | null;
  partial: boolean;
}

export type MerGrain = "month" | "quarter" | "year";

export const fetchDashboardMerByPeriod = (grain: MerGrain = "month", periods = 12) =>
  request<MerMonth[]>(
    `/admin/analytics/dashboard/mer-by-period?grain=${grain}&periods=${periods}`);
export const fetchDashboardCategoryBreakdown = (from?: string | null, to?: string | null) =>
  request<BreakdownItem[]>(`/admin/analytics/dashboard/category-breakdown${dashboardRange(from, to)}`);

export const fetchDashboardChannelBreakdown = (from?: string | null, to?: string | null) =>
  request<BreakdownItem[]>(`/admin/analytics/dashboard/channel-breakdown${dashboardRange(from, to)}`);
export const fetchDashboardTopLandingPages = (from?: string | null, to?: string | null) =>
  request<TopLandingPage[]>(`/admin/analytics/dashboard/top-landing-pages${dashboardRange(from, to)}`);
export const fetchDashboardTopCpisSkus = (from?: string | null, to?: string | null) =>
  request<TopCpisSku[]>(`/admin/analytics/dashboard/top-cpis-skus${dashboardRange(from, to)}`);

/** One day's figures for one row of the comparative section. Which keys
 *  are populated depends on the dimension: sales/units for products,
 *  sessions/atc/conversion_rate for landing pages. */
export interface ComparativeMetrics {
  sales: number | null;
  units: number | null;
  sessions: number | null;
  atc: number | null;
  /** Percent, 0-100. Purchases/sessions on GA4; reached-checkout/sessions
   *  on Shopify, which has no purchase event at this grain. */
  conversion_rate: number | null;
}

export type ComparativeBasis = "yesterday" | "last_week" | "last_month";

export interface ComparativeRow {
  /** master_sku for products, landing page path for landing pages. */
  key: string;
  current: ComparativeMetrics;
  yesterday: ComparativeMetrics;
  last_week: ComparativeMetrics;
  last_month: ComparativeMetrics;
}

export interface ComparativeResponse {
  dimension: "products" | "landing-pages";
  source: "ga4" | "shopify" | null;
  anchor: string;
  /** The anchor is today, so its figures cover only the hours so far and
   *  are not comparable with the three complete days beside them. */
  anchor_is_partial: boolean;
  basis_days: Record<ComparativeBasis, string>;
  rows: ComparativeRow[];
  totals: ComparativeRow;
  row_count: number;
}

export const fetchDashboardComparative = (
  dimension: "products" | "landing-pages",
  source: "ga4" | "shopify",
  anchor?: string | null,
  limit = 25,
) => {
  const qs = new URLSearchParams({ dimension, source, limit: String(limit) });
  if (anchor) qs.set("anchor", anchor);
  return request<ComparativeResponse>(`/admin/analytics/dashboard/comparative?${qs.toString()}`);
};

export function retryFailedJobs(maxJobs = 100): Promise<RetryFailedJobsResponse> {
  return request<RetryFailedJobsResponse>(`/failed-jobs/retry?max_jobs=${maxJobs}`, {
    method: "POST",
  });
}

export interface SchedulerJobOut {
  id: string;
  name: string;
  trigger: string;
  next_run_time: string | null;
}

export interface SchedulerStatusResponse {
  enabled: boolean;
  running: boolean;
  timezone: string;
  jobs: SchedulerJobOut[];
}

export function fetchSchedulerStatus(): Promise<SchedulerStatusResponse> {
  return request<SchedulerStatusResponse>("/admin/scheduler");
}

export type FileErrorSource = "shopify" | "instagram";

export interface FileErrorEntry {
  timestamp: string;
  label: string;
  object_type: string;
  message: string;
}

export interface FileErrorsResponse {
  source: FileErrorSource;
  total: number;
  errors: FileErrorEntry[];
}

export function fetchFileErrors(source: FileErrorSource, limit = 50): Promise<FileErrorsResponse> {
  return request<FileErrorsResponse>(`/admin/errors/files?source=${source}&limit=${limit}`);
}

export { ApiError };

// ---------------------------------------------------------------------
// Creative Testing -- ASSET grain
// ---------------------------------------------------------------------
// One row per creative asset, counted once, not per ad. "New" vs
// "Iteration" is decided by the asset's own creation date in its
// register, never by the ad's date -- 46% of mapped ads carry "copy" in
// the name, so dating off ads would make every duplicated creative look
// newly tested.

export interface CreativeTestingRow {
  asset_id: string;
  media: "video" | "graphic" | "influencer" | null;
  asset_created: string | null;
  /** Original asset/post URL and optional thumbnail from the creative register. */
  preview_url?: string | null;
  thumbnail_url?: string | null;
  /** Both ad links belong to this asset's highest-spend ad. */
  preview_ad_id?: string | null;
  ad_preview_url?: string | null;
  destination_url?: string | null;
  /** Best verdict any ad of this asset reached. */
  category: string | null;
  /** One of the asset's ad names -- Product Focus is derived from it. */
  sample_ad_name: string | null;
  kind: "new" | "iteration";
  /** Times reused beyond its first outing. 0 = new. */
  iteration_count: number;
  ads: number;
  copy_ads: number;
  ads_in_window: number;
  first_ad_date: string | null;
  /** First ad carrying this asset that was CREATED inside the selected
   *  date range — when the creative went live on Meta for this window.
   *  Distinct from first_ad_date, which is its first launch ever: an
   *  asset that ran in 2025 and was put back up this week reports this
   *  week here and 2025 there. */
  launched_in_window: string | null;
  /** Earliest ad for this asset whose name does NOT contain "copy" —
   *  when the creative was genuinely first put in the air. Used as
   *  the stand-in when the register carries no production date. */
  first_original_ad_date: string | null;
  last_ad_date: string | null;
  account_name: string | null;
  name_conflict: boolean | null;
  spend: number | null;
  impressions: number | null;
  purchases: number | null;
  conv_value: number | null;
  ncp_count: number | null;
  ftewv_count: number | null;
  roas: number | null;
  cost_per_ncp: number | null;
  cost_per_ftewv: number | null;
  ctr_pct: number | null;

  // --- inspector columns, asset grain --------------------------------
  // Ratios are recomputed from the SUMS server-side, never averaged from
  // per-ad ratios. Fields marked LIFETIME cannot follow the date filter:
  // insights_daily_by_ad has no usable daily source for them.
  link_clicks: number | null;          // LIFETIME
  spend_lifetime: number | null;       // LIFETIME
  purchases_lifetime: number | null;   // LIFETIME
  impressions_lifetime: number | null; // LIFETIME
  /** Distinct campaigns / ad sets the asset ran across. An asset has no
   *  single campaign or ad set, so there are no id columns for these. */
  campaigns: number | null;
  adsets: number | null;
  any_active: boolean | null;
  f1_pass: boolean | null;
  f2_pass: boolean | null;
  f3_pass: boolean | null;
  f4_pass: boolean | null;
  sample_campaign_name: string | null;
  /** UPPER BOUND -- reach does not de-duplicate people across ads of the
   *  same asset. frequency_upper is therefore a LOWER bound. */
  reach_upper: number | null;
  frequency_upper: number | null;
  pct_reach_ftewv: number | null;
  atc_count: number | null;
  ci_count: number | null;
  engagement_count: number | null;     // LIFETIME
  shopify_orders: number | null;       // LIFETIME
  shopify_revenue: number | null;      // LIFETIME
  shopify_roas: number | null;         // LIFETIME
  cost_per_shopify_order: number | null;
  meta_shop_diff_pct: number | null;
  thruplays: number | null;            // LIFETIME
  three_sec_plays: number | null;
  outbound_clicks: number | null;      // LIFETIME
  post_engagements: number | null;     // LIFETIME
  cost_per_1000: number | null;
  cpc_link: number | null;             // LIFETIME
  atc_lc_pct: number | null;           // LIFETIME
  ci_atc_pct: number | null;
  checkout_compl_pct: number | null;   // LIFETIME
  cr_lc_pct: number | null;            // LIFETIME
  profit_efficiency: number | null;
  contrib_margin_pct: number | null;
}

export interface CreativeTestingTotals {
  assets: number;
  new_creatives: number;
  /** Retested and STILL under 50,000 lifetime impressions across every ad
   *  that ever carried the asset. Lifetime, not the selected window: the
   *  question is whether the creative has ever had a fair run, and a
   *  single month cannot answer that. */
  historical_discarded: number;
  /** Retested and over the 50,000 floor — it cleared the bare minimum, so
   *  its performance figures carry weight. */
  refresh_discarded: number;
  /** Scoped to the selected window, so it reconciles with what Meta
   *  charged over those dates. */
  spend: number;
  impressions: number;
  purchases: number;
  conv_value: number;
  ncp_count: number;
  ftewv_count: number;
  roas: number | null;
  cost_per_ncp: number | null;
  cost_per_ftewv: number | null;
  /** Windowed, like everything else, since the daily insights fetch
   *  started carrying video_thruplay_watched_actions / outbound_clicks /
   *  inline_post_engagement on 2026-09-17. */
  thruplays: number;
  three_sec_plays: number;
  outbound_clicks: number;
  post_engagements: number;
  /** Lifetime impressions, kept for reference. No rate divides by it. */
  impressions_lifetime: number;
}

export interface CreativeTestingResponse {
  rows: CreativeTestingRow[];
  total: number;
  totals: CreativeTestingTotals;
  category_counts: Record<string, number>;
  kind_counts: Record<string, number>;
  /** Assets carrying a link that no ad has ever used, keyed by media.
   *  Same rule as the Untested Assets tab. NOT windowed: an asset with
   *  no ad has no date to fall inside. */
  unmatched_counts: Record<string, number>;
  /** Everything Meta spent in the window, matched to a creative or not. */
  meta_total_spend?: number;
  /** The part of it on ads matched to any registered creative. */
  meta_matched_spend?: number;
}

export interface CreativeTestingParams {
  from_date: string;
  to_date: string;
  kind?: "new" | "historical_discarded" | "refresh_discarded" | "iteration";
  media?: "video" | "graphic" | "influencer";
  category?: string;
  account_name?: string;
  search?: string;
  /** JSON MultiFilterState. Asset grain -- see _CT_MF_FIELDS on the API
   *  for the fields it accepts; an unknown field is skipped, not an
   *  error, so the two lists must agree. */
  multi_filter?: string;
  sort?: string;
  limit?: number;
  offset?: number;
}

export function fetchCreativeTesting(
  params: CreativeTestingParams,
): Promise<CreativeTestingResponse> {
  const qs = new URLSearchParams();
  qs.set("from_date", params.from_date);
  qs.set("to_date", params.to_date);
  if (params.kind) qs.set("kind", params.kind);
  if (params.media) qs.set("media", params.media);
  if (params.category) qs.set("category", params.category);
  if (params.account_name) qs.set("account_name", params.account_name);
  if (params.search) qs.set("search", params.search);
  if (params.multi_filter) qs.set("multi_filter", params.multi_filter);
  if (params.sort) qs.set("sort", params.sort);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  return request<CreativeTestingResponse>(`/admin/analytics/creative-testing?${qs}`);
}

/** One ad that named a given asset, in launch order. */
export interface CreativeTestingAdRow {
  ad_id: string;
  ad_name: string | null;
  ad_preview_url?: string | null;
  destination_url?: string | null;
  ad_status: string | null;
  category: string | null;
  ad_created_date: string | null;
  is_copy: boolean;
  /** 0 = the original outing, 1 = 1st iteration, 2 = 2nd, ... */
  iteration_index: number;
  spend: number | null;
  impressions: number | null;
  purchases: number | null;
  conv_value: number | null;
  ncp_count: number | null;
  ftewv_count: number | null;
  roas: number | null;
  cost_per_ncp: number | null;
  cost_per_ftewv: number | null;
  ctr_pct: number | null;
  f1_pass: boolean | null;
  f2_pass: boolean | null;
  f3_pass: boolean | null;
  f4_pass: boolean | null;
}

export interface CreativeTestingAdsResponse {
  asset_id: string;
  media: string | null;
  ads: CreativeTestingAdRow[];
}

export function fetchCreativeTestingAds(
  assetId: string,
  timeoutMs?: number,
): Promise<CreativeTestingAdsResponse> {
  return request<CreativeTestingAdsResponse>(
    `/admin/analytics/creative-testing/${encodeURIComponent(assetId)}/ads`,
    undefined,
    timeoutMs,
  );
}

// ---------------------------------------------------------------------
// Ads Analyse -- adset / campaign rollup
// ---------------------------------------------------------------------
// Reach and frequency come from Meta's own per-entity figures
// (adset_insights / campaign_insights), never a SUM over ad rows: Meta
// dedupes a person per entity, so summing ad-level reach counts the same
// human once per ad they saw (CTD measured 30-75% overstatement).

export interface RollupRow {
  entity_id: string;
  entity_name: string | null;
  account_name: string | null;
  ads: number;
  /** The window these figures actually cover -- rows are not all the same. */
  date_start: string | null;
  date_stop: string | null;
  spend: number | null;
  impressions: number | null;
  reach: number | null;
  frequency: number | null;
  clicks: number | null;
  ctr: number | null;
  cpm: number | null;
  purchases: number | null;
  conv_value: number | null;
  roas: number | null;
  cost_per_purchase: number | null;
  cpr_1000: number | null;
  /** Last-click Shopify outcomes for this entity, over the requested
   *  window on the ORDER's own date. Campaign comes straight off
   *  matched_campaign_id; ad set is resolved through the matched ad,
   *  so an order attributed only to a campaign has no ad set and is
   *  correctly absent at that level. */
  shopify_orders: number | null;
  shopify_revenue: number | null;
  /** New vs repeat customers over the window, from our own order
   *  attribution. A customer is NEW on their first ever order, judged
   *  from full order history -- not first-in-window.
   *  new_customers equals new orders and adds up across rows;
   *  repeat_customers is DISTINCT people and does NOT, since one person
   *  can buy from two entities in one window. */
  new_customers: number | null;
  repeat_customers: number | null;
  new_customer_sales: number | null;
  repeat_customer_sales: number | null;
  shopify_roas: number | null;
  cost_per_shopify_order: number | null;
  /** (shopify_revenue - conv_value) / conv_value * 100. Negative means
   *  Meta claimed more than last-click Shopify found, which is normal:
   *  the fleet gap over 2026 is ~1.49x, so around -33% is ordinary.
   *  NULL when there is no Meta conversion value to compare against. */
  meta_shop_diff_pct: number | null;
  /** Which level holds the budget: 'CBO' (campaign, Meta reallocates
   *  between ad sets), 'ABO' (each ad set), or 'NONE'. Verified mutually
   *  exclusive — no entity carries a budget at both levels. Ads never
   *  hold one, so an ad reports its ad set's answer. */
  budget_type: string | null;
  /** New customer purchases in the window, and spend per one. Meta
   *  reports NCP at ad grain only, so both are rolled up from the
   *  ad-level daily table through each ad's parent. */
  ncp_count: number | null;
  cost_per_ncp: number | null;
  /** Ads inside this entity that clear all four creative-scaling gates
   *  from the audit framework. Matters most on a PAUSE row: killing a
   *  weak ad set must not kill the good creatives inside it. */
  scalable_creatives: number;
  /** Ad set rows only — the campaign it sits under. */
  campaign_name: string | null;
  /** When Meta created the entity, not when it first delivered. */
  created_date: string | null;
  /** Created within the last 7 days. A paused ad set built three days
   *  ago has not been judged and must not be read as one that failed. */
  is_new_entity: boolean;
  /** Meta's EFFECTIVE delivery status, not the entity's own on/off
   *  switch: 'ACTIVE' | 'PAUSED' | 'CAMPAIGN_PAUSED' | 'ARCHIVED' |
   *  'WITH_ISSUES'. An ad set switched on under a paused campaign
   *  reports ACTIVE on itself and CAMPAIGN_PAUSED here — it delivers
   *  nothing. 1,471 ad sets are switched on; 255 actually run. */
  effective_status: string | null;
  /** 'SCALE' | 'PAUSE' | 'MONITOR' | 'REPORT' | 'OK' from the Meta Ads
   *  Audit & Decision Framework, or null when there is no 3D/7D window
   *  to judge on. */
  decision: string | null;
  /** The arithmetic behind the verdict. */
  decision_reason: string | null;

  /** Share of the reach of the entities on this page. */
  reach_weight_pct: number | null;
  /** Cumulative unique people from the reach epoch to the day before the
   *  window opened, and to its end. */
  previous_reach: number | null;
  latest_reach: number | null;
  /** Latest − Prev: people reached in the window who had never been
   *  reached before it. */
  incremental_reach: number | null;
  cost_per_1000_incremental_reach: number | null;
  /** The days those two snapshots describe, which need not be the days
   *  that were asked for. */
  reach_prev_as_of: string | null;
  reach_latest_as_of: string | null;

  /** Rolling 3-day window ending at the data's last date, not today. */
  d3_spend: number | null;
  d3_lc_revenue: number | null;
  d3_lc_roas: number | null;
  /** SUMMED daily reach: person-days, deliberately not de-duplicated. */
  d3_reach_proxy: number | null;
  d3_reach_prev: number | null;
  /** Meta's de-duplicated unique reach for this window, and for the
   *  equally long window before it. null when that window has not
   *  been fetched — the delta below reads these two, not the proxy. */
  d3_reach_unique: number | null;
  d3_reach_unique_prev: number | null;
  d3_reach_delta: number | null;
  d3_reach_delta_pct: number | null;
  d3_ftewv: number | null;
  d3_cost_per_ftewv: number | null;
  /** Rolling 7-day window ending at the data's last date, not today. */
  d7_spend: number | null;
  d7_lc_revenue: number | null;
  d7_lc_roas: number | null;
  /** SUMMED daily reach: person-days, deliberately not de-duplicated. */
  d7_reach_proxy: number | null;
  d7_reach_prev: number | null;
  /** Meta's de-duplicated unique reach for this window, and for the
   *  equally long window before it. null when that window has not
   *  been fetched — the delta below reads these two, not the proxy. */
  d7_reach_unique: number | null;
  d7_reach_unique_prev: number | null;
  d7_reach_delta: number | null;
  d7_reach_delta_pct: number | null;
  d7_ftewv: number | null;
  d7_cost_per_ftewv: number | null;
  /** Rolling 14-day window ending at the data's last date, not today. */
  d14_spend: number | null;
  d14_lc_revenue: number | null;
  d14_lc_roas: number | null;
  /** SUMMED daily reach: person-days, deliberately not de-duplicated. */
  d14_reach_proxy: number | null;
  d14_reach_prev: number | null;
  /** Meta's de-duplicated unique reach for this window, and for the
   *  equally long window before it. null when that window has not
   *  been fetched — the delta below reads these two, not the proxy. */
  d14_reach_unique: number | null;
  d14_reach_unique_prev: number | null;
  d14_reach_delta: number | null;
  d14_reach_delta_pct: number | null;
  d14_ftewv: number | null;
  d14_cost_per_ftewv: number | null;
  /** Rolling 28-day window ending at the data's last date, not today. */
  d28_spend: number | null;
  d28_lc_revenue: number | null;
  d28_lc_roas: number | null;
  /** SUMMED daily reach: person-days, deliberately not de-duplicated. */
  d28_reach_proxy: number | null;
  d28_reach_prev: number | null;
  /** Meta's de-duplicated unique reach for this window, and for the
   *  equally long window before it. null when that window has not
   *  been fetched — the delta below reads these two, not the proxy. */
  d28_reach_unique: number | null;
  d28_reach_unique_prev: number | null;
  d28_reach_delta: number | null;
  d28_reach_delta_pct: number | null;
  d28_ftewv: number | null;
  d28_cost_per_ftewv: number | null;
}

export interface DecisionSummary {
  count: number;
  spend: number;
}

export interface RollupResponse {
  level: "adset" | "campaign";
  /** verdict -> totals over EVERY matching entity, not just the page.
   *  Unaffected by the decision filter, so selecting one verdict does
   *  not collapse the other tiles to zero. */
  decision_counts?: Record<string, DecisionSummary>;
  rows: RollupRow[];
  total: number;
}

export interface ScalableCreativeRow {
  ad_id: string;
  ad_name: string | null;
  spend: number;
  lc_roas: number;
  nc_roas: number;
  cost_per_ncp: number | null;
  cost_per_ftewv: number | null;
  ftewv_benchmark: number;
}

/** The creatives worth lifting out of an ad set or campaign before it
 *  is paused. Same window as the table it is opened from. */
export function fetchScalableCreatives(params: {
  level: "adset" | "campaign";
  entity_id: string;
  from_date?: string;
  to_date?: string;
}): Promise<{ entity_id: string; level: string; ads: ScalableCreativeRow[] }> {
  const qs = new URLSearchParams({ level: params.level, entity_id: params.entity_id });
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  return request(`/admin/analytics/ads-analyse/rollup/scalable-creatives?${qs}`);
}

export function fetchAdsAnalyseRollup(params: {
  level: "adset" | "campaign";
  account_name?: string;
  search?: string;
  sort?: string;
  /** 'CBO' | 'ABO' | 'NONE', or comma-separated for several. */
  budget_type?: string;
  /** EFFECTIVE delivery status: ACTIVE | PAUSED | CAMPAIGN_PAUSED |
   *  ARCHIVED | WITH_ISSUES. Comma-separated for several. */
  status?: string;
  /** Rolling last-click ROAS bounds. Same expressions the verdict rule
   *  reads, so 3D>=2.5 + 7D>=2.5 returns exactly the SCALE set. */
  d3_roas_min?: number;
  d3_roas_max?: number;
  d7_roas_min?: number;
  d7_roas_max?: number;
  /** SCALE | PAUSE | MONITOR | REPORT | OK | UNRATED. */
  decision?: string;
  /** Entities Meta created in the last 7 days -- the ones carrying the
   *  NEW badge. 'exclude' drops them, 'only' keeps just them, omitted
   *  keeps everything. They have not had time to be judged, so leaving
   *  them in drags any average read across the table. */
  new_entities?: "exclude" | "only";
  limit?: number;
  /** Window for the Shopify last-click columns, on the ORDER's date.
   *  Defaults server-side to the trailing 30 days — an unbounded sum
   *  would sit three years of orders beside a 30-day spend figure. */
  from_date?: string;
  to_date?: string;
}): Promise<RollupResponse> {
  const qs = new URLSearchParams({ level: params.level });
  if (params.account_name) qs.set("account_name", params.account_name);
  if (params.search) qs.set("search", params.search);
  if (params.sort) qs.set("sort", params.sort);
  if (params.budget_type) qs.set("budget_type", params.budget_type);
  if (params.status) qs.set("status", params.status);
  for (const k of ["d3_roas_min", "d3_roas_max", "d7_roas_min", "d7_roas_max"] as const) {
    // 0 is a real bound (an entity that spent and earned nothing), so
    // test for undefined rather than falsiness.
    if (params[k] !== undefined) qs.set(k, String(params[k]));
  }
  if (params.decision) qs.set("decision", params.decision);
  if (params.new_entities) qs.set("new_entities", params.new_entities);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  return request<RollupResponse>(`/admin/analytics/ads-analyse/rollup?${qs}`);
}

// ---------------------------------------------------------------------
// Ads Analyse -- ads launched per day
// ---------------------------------------------------------------------
// Server-side aggregate over every matching ad. Deliberately NOT derived
// from the loaded rows: those are one page, and charts built from them
// describe 50-100 ads while appearing to describe the whole filter set.

export interface LaunchPoint {
  day: string;
  ads: number;
}

export interface LaunchesResponse {
  /** "created" (ad was built) or "first_seen" (ad first delivered). */
  basis: "created" | "first_seen";
  points: LaunchPoint[];
  total_ads: number;
}

export function fetchAdsAnalyseLaunches(params: {
  from_date: string;
  to_date: string;
  basis?: "created" | "first_seen";
  account_name?: string;
  category?: string;
  ad_effective_status?: string;
  search?: string;
  excl_copy?: boolean;
}): Promise<LaunchesResponse> {
  const qs = new URLSearchParams({
    from_date: params.from_date,
    to_date: params.to_date,
  });
  if (params.basis) qs.set("basis", params.basis);
  if (params.account_name) qs.set("account_name", params.account_name);
  if (params.category) qs.set("category", params.category);
  if (params.ad_effective_status) qs.set("ad_effective_status", params.ad_effective_status);
  if (params.search) qs.set("search", params.search);
  if (params.excl_copy) qs.set("excl_copy", "true");
  return request<LaunchesResponse>(`/admin/analytics/ads-analyse/launches?${qs}`);
}

// ---------------------------------------------------------------------
// Shopify Analytics -- customer acquisition
// ---------------------------------------------------------------------

/** One day of the store's own report, mirrored verbatim -- every figure
 *  is Shopify's own. The three customer fields are null only on the
 *  derived fallback (include_returns), where order grain cannot express
 *  a distinct count. */
export interface ShopifyDayRow {
  day: string;
  orders: number;
  customers: number | null;
  total_sales: number;
  average_order_value: number | null;
  /** net_items_sold -- NET of returns, as the report asks. */
  units: number;
  /** quantity_ordered -- GROSS. The figure ad-side metrics divide by. */
  units_gross: number;
  units_per_order: number | null;
  new_customers: number | null;
  returning_customers: number | null;
  returning_customer_rate: number | null;
  total_sales_first_time: number;
  total_sales_returning: number;
  gross_sales: number;
  discounts: number;
  net_sales: number;
}

export type ShopifyTotals = Omit<ShopifyDayRow, "day"> & {
  /** How much of the window our order mirror holds. `customers` and
   *  `returning_customers` are distinct counts, which do not sum, so
   *  they come from that mirror rather than from the day rows; below
   *  ~99 they understate the window by roughly the shortfall. */
  customers_coverage_pct: number | null;
};

export interface ShopifyChannelRow {
  sales_channel: string;
  orders: number;
  total_sales: number;
  share_pct: number;
}

export interface ShopifyAnalyticsResponse {
  rows: ShopifyDayRow[];
  /** How far each source reaches. `sales` and `orders` are fetched by
   *  different jobs, so one is routinely hours ahead of the other and
   *  the newest day is partial in whichever lags. */
  sales_through: string | null;
  /** The last day the order mirror COVERS, not the last day it holds a
   *  row for: one straggling order should not certify a whole day. */
  orders_through: string | null;
  totals: ShopifyTotals;
  /** Same window shifted back 364 days -- 52 weeks, so the weekday lines
   *  up. Retail demand is weekday-shaped, so a 365-day shift would
   *  compare a Saturday to a Friday and read as a swing that never
   *  happened. */
  previous: ShopifyTotals;
  channels: ShopifyChannelRow[];
  excluded_channels: string[];
  /** "shopify_daily": day figures are Shopify's own. "derived": the
   *  returns-included fallback, aggregated from order grain, with the
   *  distinct-customer metrics unavailable. */
  source: "shopify_daily" | "derived";
}

export function fetchShopifyAnalytics(params: {
  from_date: string;
  to_date: string;
  include_returns?: boolean;
}): Promise<ShopifyAnalyticsResponse> {
  const qs = new URLSearchParams({
    from_date: params.from_date,
    to_date: params.to_date,
  });
  if (params.include_returns) qs.set("include_returns", "true");
  return request<ShopifyAnalyticsResponse>(
    `/admin/analytics/shopify-analytics?${qs.toString()}`,
  );
}

// ── Asset Analysis ────────────────────────────────────────────────
//
// Two results per asset: what its newest iteration earned, and the
// FIRST iteration that reached winner grade. Measured 2026-10-14, 300
// of 3,536 assets reached winner grade and have since fallen out of it
// -- on every other screen those read only as their current result.

export const ASSET_LANES = [
  "Incremental Winners",
  "First Time Ad Winners",
  "Retesting Winners",
  "P0 analysis",
  "P1 analysis",
  "P2 analysis",
  "Result Awaited",
  "Discarded",
  "Unrated",
] as const;
export type AssetLane = (typeof ASSET_LANES)[number];

export interface AssetAnalysisRow {
  asset_id: string;
  media: string | null;
  account_name: string | null;
  lane: string;
  current_result: string | null;
  /** The framework's verdict on all the asset's ads combined. */
  overall_result?: string | null;
  /** The newest ad's verdict, whatever the basis. */
  newest_result?: string | null;
  /** Master SKUs the asset's ads sell. */
  products?: string[];
  first_win_iter: number | null;
  first_win_date: string | null;
  iterations: number;
  ads: number;
  latest_ad_name: string | null;
  first_tested: string | null;
  last_tested: string | null;
  spend: number;
  impressions: number;
  conv_value: number;
  ncp: number;
  ftewv: number;
  purchases: number;
  roas: number | null;
  cost_per_ncp: number | null;
  /** Lifetime impressions / reach, both summed over the asset's ads. */
  frequency?: number | null;
  /** Lifetime impressions over Meta's de-duplicated reach for the asset's ads. */
  dedup_frequency?: number | null;
  /** Ads with a first-click order: the only ads fc_roas is built from. */
  fc_ads?: number;
  fc_roas?: number | null;
  /** Same preview source Creative Testing reads, so a card is a card. */
  preview_url: string | null;
  thumbnail_url: string | null;
}

export interface AssetAnalysisResponse {
  rows: AssetAnalysisRow[];
  total: number;
  totals: {
    assets: number;
    ever_won: number;
    won_then_fell: number;
    spend: number;
    conv_value: number;
    ncp: number;
    roas: number | null;
    median_iterations: number;
  };
  lane_counts: Record<string, number>;
  /** Assets by CURRENT result, with the spend behind each. A different
   *  cut from lane_counts, which folds every winner into First Time /
   *  Retesting so a winner never appears under its own verdict. */
  result_counts?: Record<string, { count: number; spend: number }>;
  accounts: string[];
  products?: string[];
}

export interface AssetAnalysisParams {
  from_date?: string;
  to_date?: string;
  lane?: string;
  media?: string;
  account_name?: string;
  /** active, or its exact complement -- every mapped ad paused,
   *  campaign-paused, adset-paused, archived, with issues, or carrying no
   *  status at all. The two partition the set. */
  status?: "active" | "inactive";
  /** Which verdict is the asset's result: its newest ad's, or all its ads combined. */
  basis?: "current" | "overall";
  /** Master SKU. */
  product?: string;
  /** Comma-separated results to list; counts keep every result's size. */
  result?: string;
  search?: string;
  only?: "ever_won" | "won_fell" | "never";
  sort?: "spend" | "roas" | "iterations" | "last_tested" | "ncp" | "impressions";
  /** Limits of the overall verdict; each defaults to the framework's. */
  min_impressions?: number;
  roas?: number;
  ncp_cost?: number;
  signal_ncp_cost?: number;
  visit_cost?: number;
  test_days?: number;
  limit?: number;
  offset?: number;
}

export function fetchAssetAnalysis(
  params: AssetAnalysisParams = {},
): Promise<AssetAnalysisResponse> {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  });
  const s = qs.toString();
  return request<AssetAnalysisResponse>(`/admin/analytics/asset-analysis${s ? `?${s}` : ""}`);
}

export interface AssetIteration {
  iter_no: number;
  ad_id: string;
  ad_name: string | null;
  campaign_name: string | null;
  account_name: string | null;
  adset_name: string | null;
  ad_effective_status: string | null;
  ad_created_date: string | null;
  category: string | null;
  won: boolean;
  spend: number;
  impressions: number;
  conv_value: number;
  ncp: number;
  roas: number | null;
  purchases: number | null;
  ftewv: number | null;
  link_clicks: number | null;
  shopify_orders: number | null;
  shopify_revenue: number | null;
  shopify_roas: number | null;
  gold_refreshed_at: string | null;
  match_source: string | null;
  name_conflict: boolean | null;
  reach?: number | null;
  /** Null where no order has this ad as its first click. */
  fc_revenue?: number | null;
  fc_orders?: number | null;
  /** Raw counts behind the benchmark scorecard. */
  thruplays?: number | null;
  three_sec_plays?: number | null;
  outbound_clicks?: number | null;
  post_engagements?: number | null;
  add_to_cart?: number | null;
  /** Spend over the same days add_to_cart covers. */
  atc_spend?: number | null;
  /** Outbound clicks and impressions over the daily data's days. */
  daily_outbound_clicks?: number | null;
  daily_impressions?: number | null;
}

export function fetchAssetIterations(
  assetId: string,
): Promise<{ asset_id: string; iterations: AssetIteration[]; reach?: number | null }> {
  return request(`/admin/analytics/asset-analysis/${encodeURIComponent(assetId)}/iterations`);
}


/* ---------------------------------------------------------------- *
 * Campaign Tracker                                                   *
 * ---------------------------------------------------------------- */

export interface CampaignTrackerRow {
  campaign_id: string;
  campaign_name: string;
  status: string | null;
  objective: string | null;
  account_name: string | null;
  adsets: number;
  adsets_active: number;
  ads: number;
  ads_active: number;
  /** Ads CREATED in the trailing window. An ad made today that has not
   *  spent yet still counts -- that is the point of the section. */
  ads_added_7d: number;
  ads_added_30d: number;
  /** Null where the campaign has no ads at all -- a dash, not a zero. */
  newest_ad: string | null;
  newest_adset: string | null;
  days_since_new_ad: number | null;
  spend_7d: number;
}

export interface CampaignTrackerResponse {
  rows: CampaignTrackerRow[];
  total: number;
  matched: number;
  campaigns: number;
  ads_added_7d: number;
  ads_added_30d: number;
  /** Campaigns that spent in the last 7 days whose newest ad is older
   *  than `stale_days`. The number this section exists for. */
  stale_spending: number;
  stale_days: number;
  as_of: string;
}

export interface CampaignTrackerParams {
  status?: string;
  account?: string;
  search?: string;
  stale_days?: number;
  only_stale?: boolean;
  sort?: string;
  direction?: "asc" | "desc";
  limit?: number;
}

export function fetchCampaignTracker(
  params: CampaignTrackerParams = {},
): Promise<CampaignTrackerResponse> {
  const qs = new URLSearchParams();
  if (params.status) qs.set("status", params.status);
  if (params.account) qs.set("account", params.account);
  if (params.search) qs.set("search", params.search);
  if (params.stale_days) qs.set("stale_days", String(params.stale_days));
  if (params.only_stale) qs.set("only_stale", "true");
  if (params.sort) qs.set("sort", params.sort);
  if (params.direction) qs.set("direction", params.direction);
  if (params.limit) qs.set("limit", String(params.limit));
  const q = qs.toString();
  return request<CampaignTrackerResponse>(
    `/admin/analytics/campaign-tracker${q ? `?${q}` : ""}`,
  );
}

/** Additive counts; ratios are derived on the page. */
export interface CampaignMetrics {
  spend: number;
  impressions: number;
  clicks: number;
  purchases: number;
  conv_value: number;
  ncp: number;
  lc_orders: number;
  lc_revenue: number;
  lc_new_orders: number;
  lc_new_revenue: number;
  fc_orders: number;
  fc_revenue: number;
}

export interface CampaignAnalysis {
  campaign_id: string;
  campaign_name: string | null;
  status: string | null;
  objective: string | null;
  account_name: string | null;
  bid_strategy: string | null;
  daily_budget: number | null;
  lifetime_budget: number | null;
  created: string | null;
  totals: CampaignMetrics;
  daily: (CampaignMetrics & { day: string })[];
  adsets: (CampaignMetrics & { adset_id: string | null; adset_name: string | null; status: string | null })[];
}

export interface CampaignAnalysisResponse {
  from_date: string;
  to_date: string;
  campaigns: CampaignAnalysis[];
}

/** First id is the campaign analysed; the rest are compared with it. */
export function fetchCampaignAnalysis(
  campaignIds: string[],
  fromDate?: string,
  toDate?: string,
): Promise<CampaignAnalysisResponse> {
  const qs = new URLSearchParams({ campaign_ids: campaignIds.join(",") });
  if (fromDate) qs.set("from_date", fromDate);
  if (toDate) qs.set("to_date", toDate);
  return request<CampaignAnalysisResponse>(`/admin/analytics/campaign-tracker/analysis?${qs}`);
}


/* ---------------------------------------------------------------- *
 * Meta Hypothesis                                                    *
 * ---------------------------------------------------------------- */

export interface HypothesisRow {
  /** The register's own key. Use this, not `row_index`: a test entered
   *  from the dashboard has no sheet line and carries row_index null. */
  id: number;
  /** 'sheet' | 'dashboard'. */
  source: string;
  row_index: number | null;
  test_date: string | null;
  test_date_parsed: string | null;
  month_of_testing: string | null;
  test_category: string | null;
  hypothesis_code: string | null;
  hypothesis: string | null;
  test_status: string | null;
  primary_kpi: string | null;
  success_criteria: string | null;
  test_threshold: string | null;
  confidence_interval: string | null;
  supporting_metrics: string | null;
  budget_per_day: string | null;
  launch_date: string | null;
  launch_date_parsed: string | null;
  ad_account: string | null;
  entity_raw: string | null;
  entity_names: string[] | null;
  /** 'campaign' | 'adset' | 'campaign~' | 'adset~' (~ = fuzzy), or null
   *  where the typed name matches nothing in Meta. */
  matched_level: string | null;
  matched_id: string | null;
  matched_name: string | null;
  completion_date: string | null;
  completion_date_parsed: string | null;
  total_ad_spend: string | null;
  performance_summary: string | null;
  insight_audience: string | null;
  insight_creative: string | null;
  insight_extra: string | null;
  kpi_change: string | null;
  outcome_next_steps: string | null;
  detail_link: string | null;
  test_result: string | null;
  /** Null on a dashboard row: it was typed here, not ingested. */
  ingested_at: string | null;
}

export interface HypothesisResponse {
  rows: HypothesisRow[];
  total: number;
  matched: number;
  by_category: Record<string, number>;
  by_status: Record<string, number>;
  by_result: Record<string, number>;
  resolved: number;
  sheet_rows: number;
  /** How many of `sheet_rows` were entered here rather than synced. */
  dashboard_rows: number;
  ingested_at: string | null;
}

export interface HypothesisParams {
  category?: string;
  status?: string;
  result?: string;
  account?: string;
  search?: string;
  only_matched?: boolean;
  sort?: string;
  direction?: "asc" | "desc";
  limit?: number;
}

export function fetchMetaHypotheses(
  params: HypothesisParams = {},
): Promise<HypothesisResponse> {
  const qs = new URLSearchParams();
  if (params.category) qs.set("category", params.category);
  if (params.status) qs.set("status", params.status);
  if (params.result) qs.set("result", params.result);
  if (params.account) qs.set("account", params.account);
  if (params.search) qs.set("search", params.search);
  if (params.only_matched) qs.set("only_matched", "true");
  if (params.sort) qs.set("sort", params.sort);
  if (params.direction) qs.set("direction", params.direction);
  if (params.limit) qs.set("limit", String(params.limit));
  const q = qs.toString();
  return request<HypothesisResponse>(
    `/admin/analytics/meta-hypotheses${q ? `?${q}` : ""}`,
  );
}

/** One campaign or ad set the typed name could mean. */
export interface EntityMatch {
  level: "campaign" | "adset";
  id: string;
  name: string;
  account_name: string | null;
  status: string | null;
}

export function searchHypothesisEntity(
  q: string,
  limit = 20,
): Promise<{ matches: EntityMatch[] }> {
  return request<{ matches: EntityMatch[] }>(
    `/admin/analytics/meta-hypotheses/entity-search?q=${encodeURIComponent(q)}` +
      `&limit=${limit}`,
  );
}

/** A test entered from the dashboard. Only the first four are required --
 *  the sheet's own rows are routinely missing everything else, and
 *  refusing a partial test would send the team back to the sheet. */
export interface HypothesisCreate {
  hypothesis: string;
  test_category: string;
  primary_kpi: string;
  test_status?: string;
  hypothesis_code?: string | null;
  success_criteria?: string | null;
  test_threshold?: string | null;
  confidence_interval?: string | null;
  supporting_metrics?: string | null;
  budget_per_day?: string | null;
  ad_account?: string | null;
  launch_date?: string | null;
  completion_date?: string | null;
  matched_level?: "campaign" | "adset" | null;
  matched_id?: string | null;
  matched_name?: string | null;
  created_by?: string | null;
}

export function createMetaHypothesis(
  body: HypothesisCreate,
): Promise<{ id: number; matched_level: string | null; matched_name: string | null }> {
  return request("/admin/analytics/meta-hypotheses", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/* ---------------------------------------------------------------- *
 * Hourly campaign tracker                                           *
 * ---------------------------------------------------------------- */

export interface HourlyRow {
  hour: string;
  day_ist: string;
  hour_of_day: number;
  sessions: number | null;
  sessions_paid: number | null;
  sessions_direct: number | null;
  sessions_meta: number | null;
  sessions_google: number | null;
  /** utm_source -> sessions. The buckets above are lossy; this is what
   *  they were bucketed from. */
  sessions_by_source: Record<string, number> | null;
  /** Summed from order totals — the same basis the Overview uses. */
  revenue: number | null;
  orders: number | null;
  /** Orders on the same denominators as the session buckets. Sum to orders. */
  orders_paid: number | null;
  orders_direct: number | null;
  /** Cancelled, returned, or tagged Return_Prime, and therefore NOT in
   *  revenue/orders above. Report orders (`inf`) ARE counted here —
   *  that is the one tag the tracker and the P&L disagree about. */
  orders_excluded: number | null;
  revenue_excluded: number | null;
  /** The P&L basis — drops orders tagged `inf` or `Return_Prime`, and
   *  KEEPS cancelled ones, which are reported separately below so the
   *  statement can deduct them on their own line. */
  pnl_sales: number | null;
  pnl_orders: number | null;
  /** Units sold with the gift coin excluded; it is not an item sold. */
  pnl_qty: number | null;
  silver_coin_orders: number | null;
  /** Cancellations inside the P&L population — a SUBSET of the three
   *  above, measured rather than assumed, and dated by the order's own
   *  hour so the hours still sum to the day.
   *
   *  Null on rows written before these columns existed; that reads as
   *  no cancellation, which re-ingesting the day fixes. */
  pnl_cancelled_orders: number | null;
  pnl_cancelled_sales: number | null;
  pnl_cancelled_qty: number | null;
  /** Refunded on orders this hour placed, cancelled ones excluded (they
   *  are already deducted at full price). NOT Shopify's `returns`. */
  pnl_refunds: number | null;
  /** How much of the cancelled value Shopify has ALREADY refunded, and
   *  therefore already removed from Total sales. */
  pnl_cancelled_refunded: number | null;
  /** ShopifyQL's own total, a different measure kept as a cross-check. */
  revenue_shopifyql: number | null;
  /** Shopify's OWN Total sales, verbatim — the headline. Returns in it
   *  are dated by the day the REFUND was issued, and cancelled orders
   *  never refunded are still inside it. */
  shopify_total_sales: number | null;
  /** Negative, as ShopifyQL reports it. */
  shopify_returns: number | null;
  revenue_meta: number | null;
  revenue_google: number | null;
  revenue_paid: number | null;
  orders_meta: number | null;
  new_customers: number | null;
  new_customer_revenue: number | null;
  /** The only genuinely hourly one. */
  meta_spend: number | null;
  meta_impressions: number | null;
  kwikchat_spend: number | null;
  /** A daily total shared across the hours by each hour's share of the
   *  day's Google-driven sessions. NULL for an hour its daily capture
   *  does not reach — which is not the same as zero. */
  google_spend: number | null;
  google_spend_as_of: string | null;
  ga4_sessions: number | null;
  ga4_revenue: number | null;
  ga4_active_users: number | null;
  /** Derived server-side, never stored: a stored ratio cannot be re-summed. */
  spend: number | null;
  cost_per_session: number | null;
  cost_per_paid_session: number | null;
  pct_paid: number | null;
  pct_direct: number | null;
  revenue_per_session: number | null;
  revenue_per_meta_session: number | null;
  revenue_per_google_session: number | null;
  revenue_per_paid_session: number | null;
  /** Revenue ÷ orders — basket size, not traffic quality. */
  aov: number | null;
  /** Orders ÷ sessions. The paid and direct variants divide the matching
   *  order count by the matching session count, never the whole-site
   *  numerator over a slice of traffic. */
  conversion_rate: number | null;
  conversion_rate_paid: number | null;
  conversion_rate_direct: number | null;
  amer: number | null;
  ga4_arpu: number | null;
  /** Coins shipped, as distinct from the orders carrying them. */
  silver_coin_qty?: number | null;
  /** Exchange legs: orders no advertising bought. */
  pnl_exchange_orders?: number | null;
  /** The lines Shopify's admin shows under Total sales, verbatim.
   *  Discounts and returns arrive negative. */
  shopify_gross_sales?: number | null;
  shopify_discounts?: number | null;
  shopify_shipping?: number | null;
  shopify_return_fees?: number | null;
  shopify_taxes?: number | null;
  shopify_duties?: number | null;
  shopify_additional_fees?: number | null;
  ql_net_sales?: number | null;
  /** Shopify's own order count, filtered and unfiltered. */
  ql_orders?: number | null;
  ql_orders_all?: number | null;
  revenue_attributed?: number | null;
  /** Returns filed through Return Prime against the orders placed
   *  here: value (discount out, tax in), orders and units. Null where
   *  returns have not been loaded. Grows for weeks after the day. */
  rp_return_value?: number | null;
  rp_return_orders?: number | null;
  rp_return_qty?: number | null;
}

export interface HourlyTotals {
  day: string;
  hours: number;
  sessions: number;
  sessions_paid: number;
  sessions_direct: number;
  sessions_meta: number;
  sessions_google: number;
  revenue: number;
  orders: number;
  orders_paid: number;
  orders_direct: number;
  orders_excluded: number;
  revenue_excluded: number;
  pnl_sales: number;
  pnl_orders: number;
  pnl_qty: number;
  silver_coin_orders: number;
  pnl_cancelled_orders: number;
  pnl_cancelled_sales: number;
  pnl_cancelled_qty: number;
  pnl_refunds: number;
  pnl_cancelled_refunded: number;
  spend: number;
  meta_impressions: number;
  meta_spend: number;
  kwikchat_spend: number;
  google_spend: number;
  /** The oldest Google capture in the range — worst-case staleness. */
  google_spend_as_of: string | null;
  new_customers: number;
  new_customer_revenue: number;
  cost_per_session: number | null;
  cost_per_paid_session: number | null;
  pct_paid: number | null;
  pct_direct: number | null;
  revenue_per_session: number | null;
  revenue_per_meta_session: number | null;
  revenue_per_google_session: number | null;
  revenue_per_paid_session: number | null;
  /** Re-divided from the day's summed revenue and orders. */
  aov: number | null;
  conversion_rate: number | null;
  conversion_rate_paid: number | null;
  conversion_rate_direct: number | null;
  amer: number | null;
  ga4_arpu: number | null;
  /** Coins shipped, as distinct from the orders carrying them. */
  silver_coin_qty?: number | null;
  /** Exchange legs: orders no advertising bought. */
  pnl_exchange_orders?: number | null;
  /** The lines Shopify's admin shows under Total sales, verbatim.
   *  Discounts and returns arrive negative. */
  shopify_gross_sales?: number | null;
  shopify_discounts?: number | null;
  shopify_shipping?: number | null;
  shopify_return_fees?: number | null;
  shopify_taxes?: number | null;
  shopify_duties?: number | null;
  shopify_additional_fees?: number | null;
  ql_net_sales?: number | null;
  /** Shopify's own order count, filtered and unfiltered. */
  ql_orders?: number | null;
  ql_orders_all?: number | null;
  revenue_attributed?: number | null;
  shopify_total_sales?: number | null;
  shopify_returns?: number | null;
  /** Days folded into this window. */
  day_count?: number;
  first_day?: string | null;
  /** Returns filed through Return Prime against the orders placed
   *  here: value (discount out, tax in), orders and units. Null where
   *  returns have not been loaded. Grows for weeks after the day. */
  rp_return_value?: number | null;
  rp_return_orders?: number | null;
  rp_return_qty?: number | null;
}

export interface SourceSlice {
  source: string;
  sessions: number;
  /** Fraction of the day's sessions, 0..1. Summed server-side so the
   *  admin page and the standalone tracker cannot disagree. */
  share: number;
}

export interface HourlyTrackerResponse {
  rows: HourlyRow[];
  /** The day's sessions by utm_source, biggest first, tail folded into
   *  a single "other" entry. */
  sources: SourceSlice[];
  compare_rows: HourlyRow[];
  today: HourlyTotals | null;
  /** The baseline clamped to the hours today has reached — the only
   *  honest mid-day comparison. */
  compare: HourlyTotals | null;
  compare_full: HourlyTotals | null;
  latest_hour: number | null;
  fetched_at: string | null;
  /** The span the table actually holds. A day outside it has not been
   *  ingested, which is a different thing from a day that had no
   *  traffic — the page needs to be able to say which. */
  first_day: string | null;
  last_day: string | null;
}

export function fetchHourlyTracker(
  params: { day?: string; compare_to?: string;
            /** false asks for NO comparison. Absent means the default one. */
            compare?: boolean } = {},
): Promise<HourlyTrackerResponse> {
  const qs = new URLSearchParams();
  if (params.day) qs.set("day", params.day);
  if (params.compare_to) qs.set("compare_to", params.compare_to);
  if (params.compare === false) qs.set("compare", "false");
  const q = qs.toString();
  return request<HourlyTrackerResponse>(
    `/admin/analytics/hourly-tracker${q ? `?${q}` : ""}`,
  );
}

/* ------------------------------------------------------------------ *
 * Hourly landing-page tracker                                        *
 * ------------------------------------------------------------------ */

/** One landing page, totalled over the window.
 *
 *  meta_* are what Meta reports for the ads POINTING at this page;
 *  revenue/orders are what the store booked from people who LANDED on
 *  it. They answer different questions and will not agree. */
export interface LandingHourlyPage {
  landing_page_path: string;
  /** Traffic that LANDED here (ShopifyQL). A session is a visit, a
   *  visitor a person, so one shopper returning after lunch is two
   *  sessions and one visitor. */
  sessions: number;
  visitors: number;
  bounces: number;
  cart_additions: number;
  reached_checkout: number;
  /** Rates over sessions, so numerator and denominator are the same
   *  population. There is deliberately no conversion rate: `orders`
   *  below counts orders PLACED here, which for 94% of ad-driven
   *  orders is a different page from the one the session landed on. */
  bounce_rate: number | null;
  atc_rate: number | null;
  checkout_rate: number | null;
  /** Orders PLACED on this page, keyed on the order's own URL. */
  orders: number;
  revenue: number;
  new_customer_orders: number;
  new_customer_sales: number;
  repeat_customer_orders: number;
  repeat_customer_sales: number;
  meta_spend: number;
  meta_impressions: number;
  meta_conv_value: number;
  meta_purchases: number;
  ncp: number;
  meta_roas: number | null;
  shopify_roas: number | null;
}

export interface LandingHourlyHour {
  hour_of_day: number;
  sessions: number;
  bounces: number;
  cart_additions: number;
  orders: number;
  revenue: number;
  new_customer_sales: number;
  repeat_customer_sales: number;
  meta_spend: number;
  meta_conv_value: number;
  ncp: number;
}

/** Freshness, and how much spend reached a page.
 *
 *  Orders and sessions are now pulled live from Shopify every hour, so
 *  order_share can exceed 1: this table can be AHEAD of the hourly
 *  campaign tracker it is compared against, which runs on its own
 *  cadence. The share that still matters is spend_share -- an ad whose
 *  creative has no readable landing URL cannot be placed on any page. */
export interface LandingHourlyCoverage {
  all_orders: number;
  all_revenue: number;
  placed_orders: number;
  placed_revenue: number;
  order_share: number | null;
  revenue_share: number | null;
  /** Spend that reached a page row, over ALL Meta spend in these hours.
   *  Low when the creative tables have not yet seen the ads that spent --
   *  typically today's launches. Every page's meta_roas is only as
   *  complete as this. */
  placed_spend: number;
  all_spend: number;
  spend_share: number | null;
  /** Newest order the ingest has reached in this window. */
  data_through: string | null;
  /** Orders stop before the window does: a day still in progress whose
   *  later hours are missing, not empty. Every order-level table is
   *  rebuilt once a day by the 07:00 IST run. */
  /** The hourly pull has stopped; hours since data_through read zero
   *  because nothing fetched them, not because nothing happened. */
  stale: boolean;
}

export interface LandingHourlyResponse {
  pages: LandingHourlyPage[];
  hours: LandingHourlyHour[];
  totals: LandingHourlyPage | null;
  coverage: LandingHourlyCoverage | null;
  from_day: string;
  to_day: string;
  /** The window has no rows at all -- not collected yet, as opposed to
   *  collected and zero. */
  empty: boolean;
  refreshed_at: string | null;
}

export function fetchLandingHourly(
  params: { day?: string; from_day?: string; path?: string; limit?: number } = {},
): Promise<LandingHourlyResponse> {
  const qs = new URLSearchParams();
  if (params.day) qs.set("day", params.day);
  if (params.from_day) qs.set("from_day", params.from_day);
  if (params.path) qs.set("path", params.path);
  if (params.limit) qs.set("limit", String(params.limit));
  const q = qs.toString();
  return request<LandingHourlyResponse>(
    `/admin/analytics/landing-hourly${q ? `?${q}` : ""}`,
  );
}

/** One Meta ad, or (in `pages`) one landing page with its ads rolled up.
 *  Spend is by ad id; sessions and orders by the ad id in utm_content. */
export interface LandingAdRow {
  ad_id: string;
  ad_name: string | null;
  campaign_name: string | null;
  /** The Meta ad account the ad runs in. */
  account_name: string | null;
  /** The page the ad map names for the ad. Null when the ad is unmapped. */
  landing_page_path: string | null;
  spend: number;
  impressions: number;
  sessions: number;
  bounce_rate: number | null;
  atc_rate: number | null;
  /** Where most of the ad's sessions really landed, per Shopify. */
  seen_page: string | null;
  /** match | mismatch | unmapped | no_sessions */
  page_status: string | null;
  orders: number;
  revenue: number;
  new_sales: number;
  rep_sales: number;
  quantity: number;
  cvr: number | null;
  roas: number | null;
  /** Present on page rows only. */
  ad_count?: number;
}

export interface LandingAdsResponse {
  funnel: { store_sales: number; ad_sales: number; mapped_sales: number };
  pages: LandingAdRow[];
  ads: LandingAdRow[];
  totals: LandingAdRow;
  ad_count: number;
  from_day: string;
  to_day: string;
  empty: boolean;
}

/** "landing-creatives", not "landing-ads": ad blockers drop any request
 *  whose URL contains "-ads". */
export function fetchLandingAds(
  params: { day?: string; from_day?: string; limit?: number } = {},
): Promise<LandingAdsResponse> {
  const qs = new URLSearchParams();
  if (params.day) qs.set("day", params.day);
  if (params.from_day) qs.set("from_day", params.from_day);
  if (params.limit) qs.set("limit", String(params.limit));
  const q = qs.toString();
  return request<LandingAdsResponse>(
    `/admin/analytics/landing-creatives${q ? `?${q}` : ""}`,
  );
}

/* ------------------------------------------------------------------ *
 * Kwikchat spend import                                              *
 * ------------------------------------------------------------------ */

/** One workspace, and how far its real spend reaches. */
export interface KwikchatAccount {
  account: string;
  /** Newest day with measured spend. Null: never uploaded. */
  updated_to: string | null;
  first_day: string | null;
  days: number;
  total: number;
  last_upload: string | null;
}

export interface KwikchatStatus {
  accounts: KwikchatAccount[];
  /** The newest day EVERY workspace has reached. Past it the day total
   *  is short by whoever has not reported. */
  covered_to: string | null;
  partial_days: string[];
}

export interface KwikchatDayResult {
  day: string;
  spend: number;
  /** written | skipped */
  status: string;
  was: number | null;
}

export interface KwikchatUploadResult {
  account: string;
  files: string[];
  written: number;
  skipped: number;
  days: KwikchatDayResult[];
  updated_to: string | null;
  rebuilt_days: number;
  /** Written for this workspace but left alone in the day total. */
  held_days: string[];
  message: string;
}

/** Always from the server: the panel is only useful if it shows what
 *  the last upload actually left behind. */
export const fetchKwikchatStatus = () =>
  request<KwikchatStatus>("/admin/analytics/kwikchat/status", { cache: "reload" });

/** One workspace's daily-spend exports. Several files are summed per
 *  day by the server, which is why they go up together.
 *
 *  Not through `request`: that helper stamps a JSON content type on
 *  every call, and a multipart body has to let the browser write its
 *  own boundary into the header. */
export async function uploadKwikchatSpend(
  account: string, files: File[], overwrite: boolean,
): Promise<KwikchatUploadResult> {
  const body = new FormData();
  body.append("account", account);
  body.append("overwrite", overwrite ? "true" : "false");
  for (const f of files) body.append("files", f);
  const res = await fetch(`${API_BASE_URL}/admin/analytics/kwikchat/upload`,
                          { method: "POST", body, cache: "no-store" });
  const payload = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = payload?.detail ?? payload?.message;
    throw new ApiError(
      typeof detail === "string" ? detail : `Upload failed (${res.status}).`, res.status);
  }
  // Spend moved, so every analytics answer held in this tab is stale.
  clearAnalyticsCache();
  return payload as KwikchatUploadResult;
}

// ── CPIS v2: creatives each testing campaign needs (app/services/cpis_v2.py) ──
export interface CpisV2Campaign {
  label: string; campaign_id: string; campaign_name: string | null; account_name: string | null;
  daily_budget: number; weekly_budget: number; cpm: number | null; cost_per_creative: number | null;
  needed: number; live_now: number; under_test_new: number; under_test_old: number; judged: number;
  gap: number; status: string; note: string; meta_status: string | null; spend_7d: number; weeks: number[];
}
export interface CpisV2Sku {
  label: string; campaign_id: string; master_sku: string; product_name: string | null;
  slot: "hero" | "A" | "B"; stock_rate: number | null; stock_units: number; eligible: boolean;
  live_creatives: number; weeks: number[]; total: number;
}
export interface CpisV2Response {
  campaigns: CpisV2Campaign[]; skus: CpisV2Sku[]; week_starts: string[]; plan_month: string; plan_months: string[];
  cpm_from: string; cpm_to: string; live_from: string; live_to: string; stock_as_of: string | null;
}
export const fetchCpisV2 = (month?: string) =>
  request<CpisV2Response>(`/admin/analytics/cpis-v2${month ? `?month=${month}` : ""}`);

// ── Monthly Report: monthly KPIs against their targets ──
export interface MonthlyKpi {
  key: string; name: string; group: string; kind: "Input" | "Output"; unit: "x" | "inr" | "n" | "pct";
  target: number; higher_is_better: boolean; formula: string; values: (number | null)[];
}
export interface MonthlyReportResponse { months: string[]; open_month: string; kpis: MonthlyKpi[] }
export const fetchMonthlyReport = () => request<MonthlyReportResponse>("/admin/analytics/monthly-report");

// ── CPIS: a product's ads grouped by the landing page they send traffic to ──
export interface ProductLandingRow {
  page: string; ads: number; spend: number; impressions: number; outbound_clicks: number;
  /** null until Meta's landing page views are loaded for the period. */
  lpv: number | null; atc: number; checkouts: number; purchases: number; value: number; standing: string;
  /** 1 = lowest cost per purchase among pages with enough data; null when not ranked. */
  rank?: number | null;
  /** The ads behind the row, highest spend first. */
  ad_list?: { ad_id: string; ad_name: string | null; spend: number; purchases: number }[];
}
export interface ProductLandingResponse {
  master_sku: string; from_date: string; to_date: string;
  total: ProductLandingRow; pages: ProductLandingRow[]; exceptions: ProductLandingRow[];
  coverage: number | null;
  decision: { status: string; page: string | null; runner_up: string | null; cpa_lead: number | null; reason: string };
  rules: { min_lpv: number; min_purchases: number; min_coverage: number; min_cpa_lead: number; min_roas_share: number };
}
export function fetchCpisLandingPages(masterSku: string): Promise<ProductLandingResponse> {
  return request<ProductLandingResponse>(`/admin/analytics/cpis/${encodeURIComponent(masterSku)}/landing-pages`);
}

// ── CPIS: videos, graphics and briefs per product, from the content project ──
export interface ContentPipelineSku {
  campaigns: number; briefs: number; briefs_approved: number; briefs_waiting: number;
  videos: number; videos_planned: number; videos_shot: number; videos_edited: number;
  graphics: number; graphics_approved: number; live_in_ads: number;
}
export function fetchCpisContentPipeline(): Promise<Record<string, ContentPipelineSku>> {
  return request(`/admin/analytics/cpis-content-pipeline`);
}

// ── CPIS: the assets behind a product's Untested Video / Graphic count ──
export interface CpisUntestedAsset { id: string; nomenclature: string | null; kind: string | null; sub_kind: string | null; link: string | null; produced: string | null }
export function fetchCpisUntestedAssets(masterSku: string, media: "video" | "graphic"): Promise<CpisUntestedAsset[]> {
  return request(`/admin/analytics/cpis/${encodeURIComponent(masterSku)}/untested?media=${media}`);
}
