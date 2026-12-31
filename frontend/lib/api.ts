import axios from "axios";

export function extractError(err: any): string {
  const detail = err?.response?.data?.detail;
  if (!detail) return err?.message ?? "Error desconocido";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d: any) => `${d.loc?.slice(-1)[0]}: ${d.msg}`).join(" · ");
  return JSON.stringify(detail);
}
import Cookies from "js-cookie";
import type {
  Client,
  Country,
  DeployRule,
  DeployStatus,
  DeployWindowResponse,
  Promotion,
  Repository,
  Team,
  TodayStatusResponse,
  User,
} from "@/types";

// In the browser → hits Next.js rewrites → backend
// In SSR → direct (not needed here since all fetches are client-side)
const api = axios.create({ baseURL: "/api" });

api.interceptors.request.use((config) => {
  const token = Cookies.get("access_token");
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

api.interceptors.response.use(
  (r) => r,
  (err) => {
    if (err.response?.status === 401) {
      Cookies.remove("access_token");
      // En /login un 401 es "credenciales/cuenta rechazada": recargar borraría el mensaje de error.
      if (window.location.pathname !== "/login") {
        const next = window.location.pathname + window.location.search;
        window.location.href = `/login?next=${encodeURIComponent(next)}`;
      }
    }
    return Promise.reject(err);
  }
);

// Auth
export async function login(email: string, password: string): Promise<void> {
  const res = await api.post<{ access_token: string }>("/auth/login", { email, password });
  Cookies.set("access_token", res.data.access_token, { expires: 1 });
}

export async function loginWithGoogle(credential: string): Promise<void> {
  const res = await api.post<{ access_token: string }>("/auth/google", { credential });
  Cookies.set("access_token", res.data.access_token, { expires: 1 });
}

export async function getGoogleConfig(): Promise<{ client_id: string | null; domains: string[] }> {
  return (await api.get("/auth/google/config")).data;
}

export function logout() {
  Cookies.remove("access_token");
  window.location.href = "/login";
}

export async function getMe(): Promise<User> {
  return (await api.get<User>("/auth/me")).data;
}

// Countries
export async function getCountries(): Promise<Country[]> {
  return (await api.get<Country[]>("/countries/")).data;
}

export async function createCountry(data: { name: string; iso_code: string; timezone: string }): Promise<Country> {
  return (await api.post<Country>("/countries/", data)).data;
}

export async function updateCountry(id: number, data: Partial<{ name: string; timezone: string }>): Promise<Country> {
  return (await api.patch<Country>(`/countries/${id}`, data)).data;
}

export async function deleteCountry(id: number): Promise<void> {
  await api.delete(`/countries/${id}`);
}

// Clients
export async function getClients(countryId?: number): Promise<Client[]> {
  return (await api.get<Client[]>("/clients/", { params: countryId ? { country_id: countryId } : {} })).data;
}

export async function createClient(data: { name: string; country_id: number }): Promise<Client> {
  return (await api.post<Client>("/clients/", data)).data;
}

export async function updateClient(id: number, data: Partial<{ name: string; country_id: number; user_threshold: number | null; site_host: string | null; api_hosts: string[] }>): Promise<Client> {
  return (await api.patch<Client>(`/clients/${id}`, data)).data;
}

export async function deleteClient(id: number): Promise<void> {
  await api.delete(`/clients/${id}`);
}

export async function uploadClientLogo(clientId: number, file: File): Promise<Client> {
  const form = new FormData();
  form.append("file", file);
  return (await api.post<Client>(`/clients/${clientId}/logo`, form, {
    headers: { "Content-Type": "multipart/form-data" },
  })).data;
}

export async function deleteClientLogo(clientId: number): Promise<Client> {
  return (await api.delete<Client>(`/clients/${clientId}/logo`)).data;
}

// Deploy Rules
export async function getDeployRules(): Promise<DeployRule[]> {
  return (await api.get<DeployRule[]>("/deploy-rules/")).data;
}

export async function createDeployRule(data: {
  promo_type: string;
  min_criticality: number;
  deploy_status: string;
  window_start?: string;
  window_end?: string;
  description?: string;
}): Promise<DeployRule> {
  return (await api.post<DeployRule>("/deploy-rules/", data)).data;
}

export async function deleteDeployRule(id: number): Promise<void> {
  await api.delete(`/deploy-rules/${id}`);
}

// Promotions
export async function getPromotions(clientId: number, fromDate?: string, toDate?: string): Promise<Promotion[]> {
  return (await api.get<Promotion[]>("/promotions/", {
    params: { client_id: clientId, from_date: fromDate, to_date: toDate },
  })).data;
}

export async function createPromotion(data: {
  client_id: number;
  start_date: string;
  end_date: string;
  promo_type: string;
  criticality: number;
  description?: string;
}): Promise<Promotion> {
  return (await api.post<Promotion>("/promotions/", data)).data;
}

export async function deletePromotion(id: number): Promise<void> {
  await api.delete(`/promotions/${id}`);
}

// Deploy windows
export async function getDeployWindows(
  clientId: number,
  fromDate: string,
  toDate: string
): Promise<DeployWindowResponse> {
  return (await api.get<DeployWindowResponse>("/deploy-windows", {
    params: { client_id: clientId, from_date: fromDate, to_date: toDate },
  })).data;
}

export interface ClientStatus {
  client_id: number;
  client_name: string;
  country_name: string;
  country_iso: string;
  timezone: string;
  deploy_status: DeployStatus;
  can_deploy_now: boolean;
  window_start: string | null;
  window_end: string | null;
  active_promo_count: number;
  has_logo?: boolean;
  user_threshold: number | null;
  traffic_blocked: boolean;
  ga4_active_users: number | null;
  ga4_top_pages: { path: string; users: number }[];
  ga4_traffic_sources: Record<string, number>;
  ga4_device_breakdown: Record<string, number>;
  ga4_conversions: number;
  ga4_top_events: { event: string; count: number }[];
  ga4_new_vs_returning: Record<string, number>;
  ga4_top_locations?: { country_id: string; city: string; users: number }[];
  bot_suspicion?: BotSuspicion;
  cloudflare?: CloudflarePublicSummary | null;
}

export interface CloudflarePath { path: string; requests: number }

export interface CloudflareFirewall {
  events: number;
  by_action: Record<string, number>;
  /** Only IPs identified as bots; blocks on real people stay aggregated in by_action */
  top_ips: { ip: string; country: string; kind: CloudflareIpKind; label: string; action: string; rule: string; requests: number }[];
  blocked_search: { label: string; requests: number }[];
}

/** Bots grouped by label. Only IPs classified as bots reach here, never residential ones. */
export interface CloudflarePublicSummary {
  host: string;
  window_minutes: number;
  requests: number;
  bot_requests: number;
  bot_share: number;
  top_bots: {
    label: string;
    kind: CloudflareIpKind;
    requests: number;
    ips: number;
    paths?: CloudflarePath[];
    ip_list?: { ip: string; country: string; asn: string | null; requests: number; paths?: CloudflarePath[] }[];
  }[];
  health?: {
    status: { "2xx": number; "3xx": number; "4xx": number; "5xx": number };
    error_rate: number;
    cached_share: number;
    origin_ms: number | null;
  };
  /** Requests per minute, last hour, oldest first */
  series?: { t: string; requests: number }[];
  /** null when the zone's plan has no firewall analytics (Free) */
  firewall?: CloudflareFirewall | null;
}

export type CloudflareIpKind = "ai_crawler" | "search" | "preview" | "script" | "datacenter" | "bot";

export interface CloudflareIp {
  ip: string;
  country: string;
  asn: string | null;
  requests: number;
  kind: CloudflareIpKind;
  label: string;
}

export interface CloudflareTraffic {
  zone: string;
  host: string;
  window_minutes: number;
  requests: number;
  bot_requests: number;
  bot_share: number;
  has_asn: boolean;
  top_ips: CloudflareIp[];
}

export interface BotSuspicion {
  level: "none" | "possible" | "likely";
  score: number;
  reasons: string[];
}

export interface PublicStatus {
  generated_at: string;
  clients: ClientStatus[];
  ecosystem_total: number;
  ecosystem_peak_today: number;
  ecosystem_mobile_pct: number;
  ecosystem_desktop_pct: number;
  ecosystem_conversion_rate: number;
}

export async function getPublicStatus(): Promise<PublicStatus> {
  return (await api.get<PublicStatus>("/public/status")).data;
}

export interface PublicTeam {
  id: number;
  name: string;
  deploy_days: number[]; // 0=Mon … 6=Sun
}

export async function getPublicTeams(): Promise<PublicTeam[]> {
  return (await api.get<PublicTeam[]>("/public/teams")).data;
}

export interface PublicPromoInfo {
  description: string | null;
  promo_type: string;
  criticality: number;
}

export interface PublicCalDayClient {
  client_id: number;
  client_name: string;
  deploy_status: string;
  window_start: string | null;
  window_end: string | null;
  active_promo_count: number;
  active_promos: PublicPromoInfo[];
}

export interface PublicCalDay {
  date: string;
  merged_status: string;
  active_client_count: number;
  total_promo_count: number;
  clients: PublicCalDayClient[];
}

export interface PublicCalendar {
  year: number;
  month: number;
  days: PublicCalDay[];
}

export async function getPublicCalendar(year: number, month: number): Promise<PublicCalendar> {
  return (await api.get<PublicCalendar>("/public/calendar", { params: { year, month } })).data;
}

export async function getTodayStatus(clientId: number): Promise<TodayStatusResponse> {
  return (await api.get<TodayStatusResponse>("/deploy-status/today", {
    params: { client_id: clientId },
  })).data;
}

// ── Notifications ────────────────────────────────────────────────────────────

export interface NotificationConfig {
  id: number;
  webhook_url: string;
  time_1: string | null;
  time_2: string | null;
  time_3: string | null;
  is_active: boolean;
}

export async function getNotificationConfig(): Promise<NotificationConfig> {
  return (await api.get<NotificationConfig>("/notifications/config")).data;
}

export async function saveNotificationConfig(data: Omit<NotificationConfig, "id">): Promise<NotificationConfig> {
  return (await api.post<NotificationConfig>("/notifications/config", data)).data;
}

export async function sendNotificationNow(): Promise<{ sent: boolean; message: string }> {
  return (await api.post("/notifications/send-now")).data;
}

// ── GA4 ──────────────────────────────────────────────────────────────────────

export interface GA4RealtimeData {
  client_id: number;
  client_name: string;
  property_id: string;
  active_users: number;   // -1 = error
  page_views: number;
  traffic_sources: Record<string, number>;
  error: string | null;
}

export interface GA4CredentialsStatus {
  configured: boolean;
  client_email?: string;
}

export async function getGA4CredentialsStatus(): Promise<GA4CredentialsStatus> {
  return (await api.get<GA4CredentialsStatus>("/ga4/credentials/status")).data;
}

export async function saveGA4Credentials(credentials_json: string): Promise<void> {
  await api.post("/ga4/credentials", { credentials_json });
}

export async function deleteGA4Credentials(): Promise<void> {
  await api.delete("/ga4/credentials");
}

export async function getGA4Realtime(): Promise<GA4RealtimeData[]> {
  return (await api.get<GA4RealtimeData[]>("/ga4/realtime")).data;
}

export interface GA4AccessUser {
  email: string;
  role: string;
  property_roles: string[];
  account_roles: string[];
  restrictions: string[];
  source: "property" | "account" | "property+account";
}

export interface GA4Access {
  client_id: number;
  client_name: string;
  property_id: string | null;
  property_name: string | null;
  account: string | null;
  account_name: string | null;
  users: GA4AccessUser[];
  account_error: string | null;
  error: string | null;
}

export async function getGA4Access(clientId: number, refresh = false): Promise<GA4Access> {
  return (await api.get<GA4Access>(`/ga4/access/${clientId}`, { params: refresh ? { refresh: true } : {} })).data;
}

export async function getGA4AccessAll(refresh = false): Promise<GA4Access[]> {
  return (await api.get<GA4Access[]>("/ga4/access", { params: refresh ? { refresh: true } : {} })).data;
}

export async function updateClientGA4(id: number, ga4_property_id: string | null): Promise<Client> {
  return (await api.patch<Client>(`/clients/${id}`, { ga4_property_id })).data;
}

// ── Repositories ─────────────────────────────────────────────────────────────

export async function getRepositories(): Promise<Repository[]> {
  return (await api.get<Repository[]>("/repositories/")).data;
}

export async function createRepository(name: string): Promise<Repository> {
  return (await api.post<Repository>("/repositories/", { name })).data;
}

export async function deleteRepository(id: number): Promise<void> {
  await api.delete(`/repositories/${id}`);
}

export async function addClientToRepository(repoId: number, clientId: number): Promise<Repository> {
  return (await api.post<Repository>(`/repositories/${repoId}/clients`, { client_id: clientId })).data;
}

export async function removeClientFromRepository(repoId: number, clientId: number): Promise<Repository> {
  return (await api.delete<Repository>(`/repositories/${repoId}/clients/${clientId}`)).data;
}

// ── Teams ─────────────────────────────────────────────────────────────────────

export async function getTeams(): Promise<Team[]> {
  return (await api.get<Team[]>("/teams/")).data;
}

export async function createTeam(data: { name: string; deploy_days: number[] }): Promise<Team> {
  return (await api.post<Team>("/teams/", data)).data;
}

export async function updateTeam(id: number, data: { name?: string; deploy_days?: number[] }): Promise<Team> {
  return (await api.patch<Team>(`/teams/${id}`, data)).data;
}

export async function deleteTeam(id: number): Promise<void> {
  await api.delete(`/teams/${id}`);
}

export async function addTeamChannel(teamId: number, data: { webhook_url: string; label?: string }): Promise<Team> {
  return (await api.post<Team>(`/teams/${teamId}/channels`, data)).data;
}

export async function removeTeamChannel(teamId: number, channelId: number): Promise<Team> {
  return (await api.delete<Team>(`/teams/${teamId}/channels/${channelId}`)).data;
}

export async function addTeamSlot(
  teamId: number,
  data: { time?: string | null; message_ok?: string | null; message_blocked?: string | null }
): Promise<Team> {
  return (await api.post<Team>(`/teams/${teamId}/slots`, data)).data;
}

export async function updateTeamSlot(
  teamId: number,
  slotId: number,
  data: { time: string | null; message_ok: string | null; message_blocked: string | null }
): Promise<Team> {
  return (await api.patch<Team>(`/teams/${teamId}/slots/${slotId}`, data)).data;
}

export async function deleteTeamSlot(teamId: number, slotId: number): Promise<Team> {
  return (await api.delete<Team>(`/teams/${teamId}/slots/${slotId}`)).data;
}

export async function testTeamNotify(teamId: number, slotId: number): Promise<{ sent: boolean; channels: number }> {
  return (await api.post(`/teams/${teamId}/slots/${slotId}/test-notify`)).data;
}

// ── Cloudflare ────────────────────────────────────────────────────────────────

export interface CloudflareCredentialsStatus {
  configured: boolean;
  account_id?: string;
}

export interface CloudflareZone {
  id: string;
  name: string;
  plan: string;
}

export async function getCloudflareStatus(): Promise<CloudflareCredentialsStatus> {
  return (await api.get<CloudflareCredentialsStatus>("/cloudflare/credentials/status")).data;
}

export async function saveCloudflareCredentials(account_id: string, api_token: string): Promise<void> {
  await api.post("/cloudflare/credentials", { account_id, api_token });
}

export async function deleteCloudflareCredentials(): Promise<void> {
  await api.delete("/cloudflare/credentials");
}

export async function getCloudflareZones(): Promise<CloudflareZone[]> {
  return (await api.get<CloudflareZone[]>("/cloudflare/zones")).data;
}

export async function getCloudflareTraffic(clientId: number): Promise<CloudflareTraffic> {
  return (await api.get<CloudflareTraffic>(`/cloudflare/traffic/${clientId}`)).data;
}

// Endpoint security (admin only: includes real users' IPs, never on /public)
export type SecurityKind = "login" | "payments" | "api" | "public";
export interface WatchedEndpoint {
  key: string; url: string; label: string | null; host: string; path_prefix: string;
  kind?: SecurityKind; countries?: string[] | null;
}

export interface EndpointIp {
  ip: string;
  country: string;
  asn: string | null;
  requests: number;
  share: number;
  errors_4xx: number;
  error_share: number;
  status: Record<string, number>;
  methods: Record<string, number>;
  user_agent: string | null;
  user_agents: { user_agent: string; requests: number }[];
  kind: CloudflareIpKind | "browser";
  label: string;
  distinct_ids: number;
  peak_rpm: number;
  score: number;
  reasons: string[];
  suspicion: "none" | "possible" | "likely";
}

export interface EndpointSecurity {
  zone: string;
  plan: string | null;
  host: string;
  path_prefix: string;
  window_minutes: number;
  from: string;
  to: string;
  requests: number;
  rpm_avg: number;
  rpm_peak: number;
  bucket_minutes: number;
  unique_ips: number;
  unique_ips_capped: boolean;
  distinct_ids: number;
  distinct_ids_capped: boolean;
  status: { "2xx": number; "3xx": number; "4xx": number; "5xx": number };
  status_codes: Record<string, number>;
  error_4xx_share: number;
  error_5xx_share: number;
  likely_wrong_path: boolean;
  methods: Record<string, number>;
  countries: { country: string; requests: number }[];
  series: { t: string; requests: number }[];
  top_ips: EndpointIp[];
  user_agents: { user_agent: string; requests: number; ips: number; share: number; kind: CloudflareIpKind | "browser"; label: string }[];
  unique_user_agents: number;
  unique_user_agents_capped: boolean;
  detail_partial: boolean;
  detail_error: string | null;
  sample_interval: number | null;
  suspicious_ips: number;
  has_asn: boolean;
  waf_expression: string | null;
  firewall: {
    events: number;
    mitigated: number;
    by_action: Record<string, number>;
    top_rules: { rule: string; source: string; requests: number }[];
    top_ips: { ip: string; requests: number; actions: Record<string, number> }[];
  } | null;
  suggested_paths: { path: string; requests: number }[];
}

export async function getWatchedEndpoints(): Promise<WatchedEndpoint[]> {
  return (await api.get<WatchedEndpoint[]>("/cloudflare/watched")).data;
}

export async function addWatchedEndpoint(url: string, label?: string, kind?: SecurityKind): Promise<WatchedEndpoint[]> {
  return (await api.post<WatchedEndpoint[]>("/cloudflare/watched", { url, label, kind })).data;
}

export async function deleteWatchedEndpoint(key: string): Promise<WatchedEndpoint[]> {
  return (await api.delete<WatchedEndpoint[]>("/cloudflare/watched", { params: { key } })).data;
}

export async function getEndpointSecurity(url: string, minutes: number): Promise<EndpointSecurity> {
  return (await api.get<EndpointSecurity>("/cloudflare/endpoint-security", { params: { url, minutes } })).data;
}

// Security (/security) — admin only: incidents and scans list end users' IPs
export type Severity = "low" | "medium" | "high";
export interface SecurityAnomaly {
  kind: string; severity: Severity; title: string; detail: string;
  evidence: { ips?: { ip: string; country?: string; requests?: number; distinct_ids?: number; peak_rpm?: number; label?: string | null; user_agent?: string; paths?: string[]; distinct_paths?: number; mitigated?: number }[];
    mitigated?: boolean; cf_mitigated_share?: number; original_severity?: Severity; [k: string]: unknown };
  mitigated?: boolean;
}
export interface SecurityEndpoint extends WatchedEndpoint {
  custom_countries: boolean;
  countries: string[];
  checked_at?: string;
  error?: string | null;
  hours_error?: string | null;
  anomalies?: SecurityAnomaly[];
  live?: {
    requests: number; rpm: number; rpm_peak: number | null; unique_ips: number | null; suspicious_ips: number | null;
    status: Record<string, number> | null; error_4xx_share: number | null; error_5xx_share: number | null;
    scripted_share: number; outside_share: number;
    countries: { country: string; requests: number; expected: boolean }[];
    plan: string | null; zone: string | null; waf_expression: string | null; allowed_requests?: number;
    mitigated?: number | null; mitigated_share?: number | null; mitigated_actions?: Record<string, number> | null;
    mitigation_mode?: "action" | "origin" | null;
  };
  baseline?: { samples: number; rpm: number | null; countries_seen: string[]; scripted_share: number | null; error_4xx_share: number | null };
  open_incidents: number;
  worst: Severity | null;
  history: { hour: string; requests: number; outside: number }[];
}
export interface SecurityScan {
  host: string; requests: number; error?: string;
  ips: { ip: string; country: string; user_agent: string; requests: number; paths: string[]; distinct_paths: number; families?: string[] }[];
  families?: { id: string; label: string; about: string; requests: number; ips: number; paths: string[]; hints: string[] }[];
  block_rule?: string | null;
  anomaly: SecurityAnomaly | null;
  mitigated?: number | null; mitigated_share?: number | null;
}
export interface SecurityOverview {
  configured: boolean; enabled: boolean; running: boolean; checked_at: string | null; error: string | null;
  every_minutes: number; window_minutes: number; countries: string[]; notifications: boolean;
  endpoints: SecurityEndpoint[]; scanners: SecurityScan[]; open_incidents: number; ack_incidents: number;
  shielded_incidents?: number;
}
export interface SecurityIncident {
  id: number; endpoint_key: string; endpoint_label: string; kind: string; severity: Severity; title: string; detail: string;
  evidence: SecurityAnomaly["evidence"]; status: "open" | "ack" | "resolved"; hits: number;
  first_seen: string; last_seen: string; resolved_at: string | null; resolved_by: string | null;
}
export interface SecurityConfig {
  enabled: boolean; countries: string[]; webhook_url: string; min_severity: Severity; base_url: string;
  digest_enabled: boolean; digest_weekday: number; digest_time: string; uses_php: boolean;
  report_enabled: boolean; report_start: string; report_end: string; report_every: number; report_days: number[];
  report_tz: string; report_webhook: string;
}
export interface SecurityReportPreview {
  text: string; slots: string[]; now_local: string; last: { last_slot?: string; sent_at?: string; ok?: boolean } | null;
}
export async function getSecurityReportPreview(): Promise<SecurityReportPreview> {
  return (await api.get<SecurityReportPreview>("/security/report/preview")).data;
}
export async function testSecurityReport(): Promise<void> {
  await api.post("/security/report/test");
}
export interface PostureCheck { id: string; label: string; status: "ok" | "warn" | "fail" | "unknown"; detail: string; fix: string }
export interface ZonePosture {
  zone: string; zone_id: string; plan: string | null; score: number | null; checks: PostureCheck[]; hosts: Record<string, string[]>;
  suggested_rules: { kind: "geo" | "ratelimit"; title: string; where: string; expression: string; note?: string;
    rule: Record<string, unknown>; state: "applied" | "outdated" | null; current_threshold?: number | null }[];
  errors: Record<string, string>;
}

export async function getSecurityOverview(): Promise<SecurityOverview> {
  return (await api.get<SecurityOverview>("/security/overview")).data;
}
export async function runSecurityCheck(): Promise<void> {
  await api.post("/security/check");
}
export async function getSecurityIncidents(status: "active" | "resolved" | "all" = "active"): Promise<SecurityIncident[]> {
  return (await api.get<SecurityIncident[]>("/security/incidents", { params: { status } })).data;
}
export async function updateSecurityIncident(id: number, status: SecurityIncident["status"]): Promise<SecurityIncident> {
  return (await api.patch<SecurityIncident>(`/security/incidents/${id}`, { status })).data;
}
export async function getSecurityPosture(refresh = false): Promise<ZonePosture[]> {
  return (await api.get<ZonePosture[]>("/security/posture", { params: { refresh } })).data;
}
export async function getSecurityConfig(): Promise<SecurityConfig> {
  return (await api.get<SecurityConfig>("/security/config")).data;
}
export async function saveSecurityConfig(data: SecurityConfig): Promise<SecurityConfig> {
  return (await api.post<SecurityConfig>("/security/config", data)).data;
}
export async function testSecurityNotify(): Promise<void> {
  await api.post("/security/config/test");
}
export type AllowType = "ip" | "ua" | "kind";
export interface SecurityAllowRule {
  id: number; type: AllowType; value: string; endpoint_key: string | null; note: string | null;
  expires_at: string | null; created_by: string | null; created_at: string;
}
export interface SecurityOffender {
  ip: string; country: string; incidents: number; endpoints: string[]; kinds: string[]; worst: Severity; requests: number;
  first_seen: string; last_seen: string; user_agent: string; allowed: boolean; integrator: string | null;
}
export async function getSecurityAllow(): Promise<SecurityAllowRule[]> {
  return (await api.get<SecurityAllowRule[]>("/security/allow")).data;
}
export async function addSecurityAllow(data: { type: AllowType; value: string; endpoint_key?: string | null; note?: string; days?: number | null }): Promise<SecurityAllowRule> {
  return (await api.post<SecurityAllowRule>("/security/allow", data)).data;
}
export async function deleteSecurityAllow(id: number): Promise<void> {
  await api.delete(`/security/allow/${id}`);
}
export interface BlockedCountryRow {
  country: string; blocked: number; share: number; previous: number; change: number | null; new: boolean;
  peak_ips_hour: number; first_seen: string | null; series: { t: string; blocked: number }[];
}
export interface CountryHop {
  family: string; hops: number; countries: number; blocked: number;
  sequence: { country: string; blocked: number; from: string; to: string }[];
}
export interface BlockedCountries {
  days: number; since: string | null;
  ranking: { total: number; previous_total: number; countries: number; rows: BlockedCountryRow[]; series: { t: string; blocked: number }[] };
  new_countries: { country: string; blocked: number }[];
  risers: { country: string; blocked: number; usual_day: number; ratio: number }[];
  hops: CountryHop[];
  hosts: { host: string; blocked: number; mode: "action" | "origin" | null; error: string | null }[];
}
export interface FwCount { key: string; events: number; ips?: number }
export interface FwIp {
  ip: string; events: number; stopped: number; days_active: number; hours_active: number; first_seen: string; last_seen: string;
  recurrent: boolean; persistent: boolean; top_recurrent: boolean; country: string; asn_name: string; actions: Record<string, number>;
  sources: Record<string, number>; rules: string[]; hosts: string[]; integrator: string | null; allowed: boolean;
}
export interface FwBlock { expression: string | null; included: number; left_out: number; list: string }
export interface FirewallStats {
  days: number; since: string | null; synced_at: string | null; running: boolean; configured: boolean; host_options: string[];
  totals: { events: number; stopped: number; ips: number; recurrent: number; persistent: number; recurrent_events: number; integrators_hit: number;
    top_recurrent: number; top_recurrent_events: number; top_recurrent_min_hours: number };
  series: { t: string; events: number; stopped: number }[];
  by_action: { action: string; label: string; events: number; stopped: boolean }[];
  by_source: { source: string; label: string; events: number; ips: number }[];
  rules: { rule: string; source: string; events: number; stopped: number; ips: number }[];
  countries: FwCount[]; asns: FwCount[]; hosts: FwCount[]; paths: FwCount[]; uas: FwCount[];
  ips: FwIp[]; integrator_ips: FwIp[];
  block: FwBlock; block_top: FwBlock;
  zones: { id: string; name: string; mode?: "firewall" | "action" | "origin" | null; error?: string; cursor?: string; synced_at?: string; truncated?: boolean }[];
}
export interface FirewallEvent {
  at: string; ip: string; country: string; asn: number | null; asn_name: string | null; action: string; action_label: string;
  source: string; source_label: string; rule: string | null; rule_id: string | null; host: string; method: string; path: string;
  ua: string; count: number; stopped: boolean; origin: string; ray: string | null; integrator: string | null;
}
export interface FirewallFilters {
  ip?: string; action?: string; source?: string; host?: string; rule?: string; country?: string; q?: string; only_stopped?: boolean;
}
export async function getFirewallStats(days = 7, host = ""): Promise<FirewallStats> {
  return (await api.get<FirewallStats>("/security/firewall", { params: { days, host } })).data;
}
export async function getFirewallEvents(days: number, f: FirewallFilters, offset = 0, limit = 100): Promise<{ total: number; rows: FirewallEvent[] }> {
  return (await api.get("/security/firewall/events", { params: { days, ...f, offset, limit } })).data;
}
export async function syncFirewall(): Promise<void> {
  await api.post("/security/firewall/sync");
}

// /security → IPs: per-IP hourly verdicts (own scoring, services/security_ips.py)
export type IpVerdict = "ataque" | "sospechoso" | "normal" | "conocido";
export interface IpSignal { id: string; points: number; label: string; type: string | null }
interface IpBase {
  ip: string; country: string; requests: number; mitigated: number; ua: string; score: number; verdict: IpVerdict;
  severity: "" | "low" | "medium" | "high"; types: string[]; signals: IpSignal[]; stopped: boolean;
}
export interface IpHourRow extends IpBase { host: string; hour: string; e4xx: number; e5xx: number; peak_rpm: number; paths: string[] }
export interface IpRollup extends IpBase { hosts: string[]; hours: number; first_seen: string; last_seen: string }
export interface IpsState { running: boolean; synced_at: string | null; error: string | null;
  hosts: Record<string, { error?: string | null; synced_at?: string; ips?: number; mode?: string | null; truncated?: boolean }> }
export interface IpsResponse {
  hours: number; view: "ip" | "hour"; counts: Record<IpVerdict, number>; hosts: string[]; truncated: boolean; state: IpsState;
  ips?: IpRollup[]; rows?: IpHourRow[]; block?: FwBlock;
}
export async function getSecurityIps(p: { hours: number; host: string; verdict: string; q: string; view: "ip" | "hour" }): Promise<IpsResponse> {
  return (await api.get<IpsResponse>("/security/ips", { params: p })).data;
}
export async function syncSecurityIps(): Promise<void> {
  await api.post("/security/ips/sync");
}
export async function getBlockedCountries(days = 7): Promise<BlockedCountries> {
  return (await api.get<BlockedCountries>("/security/geo", { params: { days } })).data;
}
export async function getSecurityOffenders(days = 30): Promise<SecurityOffender[]> {
  return (await api.get<SecurityOffender[]>("/security/offenders", { params: { days } })).data;
}
export async function applyPostureRule(data: { zone_id: string; kind: "geo" | "ratelimit"; threshold?: number }): Promise<{ ok: boolean; zone: string; expression: string }> {
  return (await api.post("/security/posture/apply", data)).data;
}
export async function getSecurityDigestPreview(): Promise<string> {
  return (await api.get<{ text: string }>("/security/digest/preview")).data.text;
}
export async function testSecurityDigest(): Promise<void> {
  await api.post("/security/digest/test");
}
export type CheckStatus = "ok" | "warn" | "fail" | "unknown";
export interface ExposureCheck { id: string; label: string; status: CheckStatus; detail: string; fix?: string }
export interface DnsChange { change: "added" | "removed" | "unproxied" | "proxied"; type: string; name: string; content: string; proxied?: boolean }
export interface ExposureZone {
  zone: string; plan?: string | null; records?: number; dns_error?: string; email?: ExposureCheck[] | null;
  ct_new: { id: number; issuer: string; names: string[]; unknown: string[]; logged: string }[]; ct_error?: string | null;
}
export interface ExposureSite {
  host: string; api: boolean; probes: number; challenged?: boolean; headers_error?: string;
  cert: { status: CheckStatus; detail: string; days_left: number | null; issuer: string; not_after: string | null };
  headers?: ExposureCheck[]; exposed: { path: string; label: string }[];
}
export interface ExposureSpike {
  integrator: string; client: string; day: string; requests: number; usual: number; reasons: string[];
  new_paths?: { method: string; path: string; requests: number }[];
}
export interface SecurityExposure {
  configured: boolean; running: boolean; error?: string; checked_at?: string; full_at?: string;
  zones?: ExposureZone[]; sites?: ExposureSite[]; integrators?: ExposureSpike[];
  posture_regressions?: { at: string; zone: string; checks: { id: string; label: string; before: string; now: string; detail: string }[] }[];
  dns_log: { at: string; zone: string; changes: DnsChange[] }[];
}
export async function getSecurityExposure(): Promise<SecurityExposure> {
  return (await api.get<SecurityExposure>("/security/exposure")).data;
}
export async function runExposureCheck(): Promise<void> {
  await api.post("/security/exposure/check");
}
export async function updateSecurityWatched(data: { key: string; label: string | null; kind: SecurityKind; countries: string[] | null }): Promise<WatchedEndpoint[]> {
  return (await api.put<WatchedEndpoint[]>("/security/watched", data)).data;
}

// Executive (CMO view) — auth required
export interface ExecPair { cur: number; prev: number }
export interface ExecPairN { cur: number | null; prev: number | null }

export interface ExecDay { date: string; sessions: number; conversions: number; purchases: number; revenue: number }

export interface ExecKpis {
  conversion_key: "purchases" | "conversions";
  has_revenue: boolean;
  sessions: ExecPair;
  conversions: ExecPair;
  revenue: ExecPair | null;
  conversion_rate: ExecPairN;
  avg_order_value: ExecPairN | null;
  revenue_per_session: ExecPairN | null;
}

export interface ExecPromo {
  id: number;
  description: string | null;
  promo_type: "PROMO_ESPECIAL" | "PROMO_NORMAL";
  criticality: number;
  start_date: string;
  end_date: string;
}

export interface ExecLift { during: number; baseline: number; lift: number | null }

export interface ExecPromoResult extends ExecPromo {
  ongoing: boolean;
  days_measured: number;
  baseline_days: number;
  sessions: ExecLift;
  conversions: ExecLift;
  revenue: ExecLift;
}

export interface ExecBreakdownRow { sessions: number; conversions: number; purchases: number; revenue: number }

export interface ExecQuality {
  engagement_rate: number | null;
  seconds_per_session: number | null;
  score: number;
  level: "ok" | "possible" | "likely" | "insufficient";
  reasons: string[];
}

export interface ExecEngagedRow extends ExecBreakdownRow {
  engaged_sessions: number;
  engagement_seconds: number;
  quality?: ExecQuality;
}

export interface ExecSegment extends ExecEngagedRow {
  segment: string;
  share: number | null;
  conversion_rate: number | null;
  engagement_rate: number | null;
}

export interface ExecFunnel {
  steps: { event: string; label: string; count: number; from_prev: number | null }[];
  cart_abandonment: number | null;
  view_to_purchase: number | null;
}

export interface ExecItem { item: string; revenue: number; quantity: number; views: number }

export interface ExecRanking {
  promo_type: ExecPromo["promo_type"];
  count: number;
  avg_conversion_lift: number | null;
  avg_revenue_lift: number | null;
  win_rate: number | null;
}

type ExecTotals = { sessions: number; conversions: number; purchases: number; revenue: number };

export interface ExecMtd {
  month: string;
  days_elapsed: number;
  days_in_month: number;
  cur: ExecTotals;
  prev: ExecTotals;
  prev_full: ExecTotals;
  projection: ExecTotals;
}

export interface ExecCalendar {
  blocked_past: number;
  blocked_ahead: number;
  restricted_past: number;
  restricted_ahead: number;
  days_in_month: number;
}

type ExecMtdPeriods = { cur: number; prev: number; projection: number; prev_full: number };

export interface ExecClient {
  client_id: number;
  client_name: string;
  country_name: string;
  country_iso: string;
  has_logo: boolean;
  ga4_configured: boolean;
  currency: string | null;
  kpis: ExecKpis | null;
  series: ExecDay[];
  channels: (ExecEngagedRow & { channel: string })[];
  campaigns: (ExecEngagedRow & { campaign: string; source_medium: string })[];
  devices: ExecSegment[];
  new_vs_returning: ExecSegment[];
  funnel: ExecFunnel | null;
  items: ExecItem[];
  active_promos: ExecPromo[];
  promo_results: ExecPromoResult[];
  promo_history: ExecPromoResult[];
  promo_ranking: ExecRanking[];
  mtd: ExecMtd | null;
  calendar: ExecCalendar | null;
  cloudflare: { requests: number; bot_requests: number; bot_share: number | null; window_minutes: number } | null;
  stale: boolean;
  error: string | null;
  data_through?: string;
}

export type ExecRankedPromo = ExecPromoResult & { client_id: number; client_name: string };

export interface ExecEcoDay { date: string; sessions: number; purchases: number; revenue: Record<string, number> }

export interface ExecOverview {
  generated_at: string;
  window_days: number;
  ga4_configured: boolean;
  ecosystem: {
    clients_with_data: number;
    ecommerce_clients: number;
    sessions: ExecPair;
    purchases: ExecPair;
    purchase_rate: ExecPairN;
    revenue: (ExecPair & {
      currency: string;
      clients: number;
      avg_order_value: ExecPairN;
      revenue_per_session: ExecPairN;
    })[];
  };
  mtd: {
    month: string;
    days_elapsed: number;
    days_in_month: number;
    sessions: ExecMtdPeriods;
    purchases: ExecMtdPeriods;
    revenue: (ExecMtdPeriods & { currency: string })[];
  } | null;
  /** Ecosystem daily totals, current + previous month (62 days). Revenue per currency. */
  daily: ExecEcoDay[];
  history_days: number;
  promo_ranking: ExecRanking[];
  best_promos: ExecRankedPromo[];
  worst_promos: ExecRankedPromo[];
  alerts: { client_id: number; client_name: string; metric: string; label: string; change: number }[];
  suspicious_campaigns: (ExecEngagedRow & { client_id: number; client_name: string; campaign: string; source_medium: string })[];
  clients: ExecClient[];
  upcoming: (ExecPromo & { client_id: number; client_name: string })[];
}

export async function getExecutiveOverview(): Promise<ExecOverview> {
  return (await api.get<ExecOverview>("/executive/overview")).data;
}

// Cloudflare live analytics for /executive (same for every client, GA4 or not)
export interface CfCacheStatus { status: string; cached: boolean; requests: number; bytes: number }
export interface CfMinute { t: string; requests: number; cached: number; bytes: number; cached_bytes?: number }
export interface CfStatusMinute { t: string; "2xx": number; "3xx": number; "4xx": number; "5xx": number }
export interface CfBreakdownRow { key: string; requests: number; bytes: number; share: number }
export type CfBreakdownName =
  | "countries" | "devices" | "browsers" | "os" | "content" | "referers" | "hosts" | "methods" | "protocols" | "codes";
export interface CfPath {
  path: string; requests: number; cached: number; bytes: number; cached_share: number;
  errors_4xx?: number; errors_5xx?: number;
}
export interface CfAnalytics {
  zone: string;
  host: string;
  window_minutes: number;
  requests: number;
  requests_per_min: number;
  bytes: number;
  visits: number | null;
  stale?: boolean;
  cache: {
    hit_ratio: number; bytes_ratio: number; cached_requests: number; cached_bytes: number;
    origin_requests: number; by_status: CfCacheStatus[];
  };
  health: { status: Record<"2xx" | "3xx" | "4xx" | "5xx", number>; error_rate: number; cached_share: number; origin_ms: number | null };
  top_paths: CfPath[];
  series: CfMinute[];
  /** Absent when the zone's plan doesn't expose a dimension */
  breakdowns?: Partial<Record<CfBreakdownName, CfBreakdownRow[]>>;
  status_series?: CfStatusMinute[] | null;
}
export interface CfClientRow {
  client_id: number;
  client_name: string;
  country_name: string;
  site_host: string | null;
  has_ga4: boolean;
  status: "ok" | "no_host" | "no_zone" | "error";
  error: string | null;
  data: CfAnalytics | null;
}
export interface CfEcosystem {
  sites: number; requests: number; requests_per_min: number; bytes: number; visits: number | null;
  hit_ratio: number; bytes_ratio: number; origin_requests: number; error_rate: number;
  breakdowns?: Partial<Record<CfBreakdownName, CfBreakdownRow[]>>;
  series?: CfMinute[];
}
export interface ExecCloudflare {
  generated_at: string;
  window_minutes: number;
  series_minutes: number;
  configured: boolean;
  ecosystem: CfEcosystem | null;
  clients: CfClientRow[];
}

export async function getExecutiveCloudflare(): Promise<ExecCloudflare> {
  return (await api.get<ExecCloudflare>("/executive/cloudflare")).data;
}

/** Public copy for /landing: no auth, id-like path segments masked, no raw error text. */
export async function getPublicCloudflare(): Promise<ExecCloudflare> {
  return (await api.get<ExecCloudflare>("/public/cloudflare")).data;
}

// ── Integrators (third parties calling our APIs from known IPs) ─────────────

export interface IntegratorIP { id?: number; ip: string; label: string | null }
/** A request is the integrator's when its User-Agent contains `pattern` (case-sensitive). */
export interface IntegratorUA { id?: number; pattern: string; label: string | null }
export interface Integrator {
  id: number; name: string; notes: string | null; active: boolean; ips: IntegratorIP[];
  user_agents: IntegratorUA[];
  /** Path prefixes it consumes; only those count as its traffic. Empty = any path. */
  consumes: string[];
  clients: { id: number; name: string; site_host: string | null }[];
}
export interface IntegratorInput {
  name: string; notes: string | null; active: boolean; ips: { ip: string; label: string | null }[];
  user_agents: { pattern: string; label: string | null }[]; consumes: string[]; client_ids: number[];
}

export interface IntegratorPathRow {
  method: string; path: string; requests: number; bytes: number;
  errors_4xx: number; errors_5xx: number; status: Record<string, number>;
}
export interface IntegratorClientTraffic {
  client_id: number; client_name: string; site_host: string | null;
  /** Site + API hosts the monitor looks at. */
  hosts?: string[];
  /** Why this linked site couldn't be measured (no domain, no zone, Cloudflare error). */
  error?: string | null;
  requests: number; bytes: number; cached: number; errors_4xx: number; errors_5xx: number;
  ips: { ip: string; requests: number }[];
  paths: IntegratorPathRow[];
  series: { t: string; requests: number }[];
  last_seen: string | null;
}
export interface IntegratorTrafficRow {
  id: number; name: string; active: boolean;
  /** Path prefixes counted as its traffic (empty = any path). */
  consumes: string[];
  requests: number; requests_per_min: number; bytes: number;
  errors_4xx: number; errors_5xx: number; error_rate: number; last_seen: string | null;
  ips: { ip: string; label: string | null; requests: number }[];
  /** `shared_with`: other integrators with the same pattern; those requests count for each of them. */
  user_agents: { pattern: string; label: string | null; requests: number; shared_with: string[] }[];
  /** Requests also counted for another integrator with the same User-Agent. */
  shared_requests: number;
  /** IPs it was seen from that aren't registered (matched by User-Agent). */
  detected_ips: { ip: string; requests: number }[];
  /** Full User-Agent strings seen, busiest first. */
  ua_seen: { user_agent: string; requests: number }[];
  clients: IntegratorClientTraffic[];
}
export interface IntegratorTraffic {
  generated_at: string; minutes: number; configured: boolean; bucket_minutes?: number; stale?: boolean;
  integrators: IntegratorTrafficRow[];
  errors: { client_id: number; client_name: string; error: string }[];
}

export async function getIntegrators(): Promise<Integrator[]> {
  return (await api.get<Integrator[]>("/integrators/")).data;
}
export async function createIntegrator(body: IntegratorInput): Promise<Integrator> {
  return (await api.post<Integrator>("/integrators/", body)).data;
}
export async function updateIntegrator(id: number, body: IntegratorInput): Promise<Integrator> {
  return (await api.put<Integrator>(`/integrators/${id}`, body)).data;
}
export async function deleteIntegrator(id: number): Promise<void> {
  await api.delete(`/integrators/${id}`);
}
export async function getIntegratorTraffic(minutes: number, clientId?: number): Promise<IntegratorTraffic> {
  const params: Record<string, number> = { minutes };
  if (clientId != null) params.client_id = clientId;
  return (await api.get<IntegratorTraffic>("/integrators/traffic", { params })).data;
}
/** Who calls an integrator's consumed paths in a client's zone (any IP / UA / host). Auth only. */
export interface IntegratorCallers {
  integrator_id: number; client_id: number; minutes: number; paths: string[];
  site_host: string | null; zone: string; stale: boolean;
  /** Site + API hosts the monitor looks at; zones queried; per-host errors that didn't stop the rest. */
  monitored_hosts: string[]; zones: string[]; errors: string[];
  total: number; on_site: number; known: number;
  hosts: { host: string; requests: number; same_site: boolean }[];
  callers: { ip: string; user_agent: string; host: string; same_site: boolean; requests: number; integrators: string[] }[];
}
export async function getIntegratorCallers(integratorId: number, clientId: number, minutes: number): Promise<IntegratorCallers> {
  return (await api.get<IntegratorCallers>(`/integrators/${integratorId}/callers`, { params: { client_id: clientId, minutes } })).data;
}
export async function getPublicIntegratorTraffic(minutes: number, clientId: number): Promise<IntegratorTraffic> {
  return (await api.get<IntegratorTraffic>("/public/integrators", { params: { minutes, client_id: clientId } })).data;
}

// Month-to-date integrator statistics ("Enviar estadísticas del monitoreo"), built from stored days.
export interface MonthlyNumbers {
  requests: number; bytes: number; mb: number; cached: number; errors_4xx: number; errors_5xx: number;
  error_rate: number; avg_per_day: number; avg_per_min: number; avg_bytes_per_request: number;
  /** Days with stored data (today counts as measured but only by its elapsed fraction in averages). */
  days_measured: number;
  status_classes: Record<"2xx" | "3xx" | "4xx" | "5xx", number>;
}
export interface MonthlyRow extends MonthlyNumbers {
  status_codes: { code: string; requests: number }[];
  peak_day: { day: string; requests: number } | null;
  daily: { day: string; requests: number; bytes: number; measured: boolean }[];
  paths: { method: string; path: string; requests: number; bytes: number; errors_4xx: number; errors_5xx: number }[];
}
export interface IntegratorMonthly {
  scope: "client" | "integrator"; title: string;
  month: string; month_label: string; from: string; to: string; partial: boolean;
  generated_at: string; timezone: string; days_in_period: number; unmeasured_days: string[];
  client_errors: { client_id: number; client_name: string; days: number }[];
  configured: boolean; truncated: boolean;
  /** Missing days are being fetched from Cloudflare in the background: poll again. */
  syncing: boolean; pending_days: number;
  mail: { configured: boolean; to: string[] };
  totals: MonthlyRow;
  integrators: (MonthlyRow & { id: number; name: string; clients: (MonthlyNumbers & { client_id: number; client_name: string })[] })[];
}
/** One integrator: on one client (landing, public endpoint) or summed over all its clients (admin). */
export type MonthlyTarget = { integratorId: number; clientId?: number };
const monthlyUrl = (t: MonthlyTarget) =>
  t.clientId != null ? "/public/integrators/monthly" : `/integrators/${t.integratorId}/monthly`;
const monthlyParams = (t: MonthlyTarget) =>
  (t.clientId != null ? { client_id: t.clientId, integrator_id: t.integratorId } : {});
export async function getIntegratorMonthly(t: MonthlyTarget): Promise<IntegratorMonthly> {
  return (await api.get<IntegratorMonthly>(monthlyUrl(t), { params: monthlyParams(t) })).data;
}
/** E-mails the report to the server's fixed recipients (INTEGRATOR_REPORT_TO). */
export async function sendIntegratorMonthly(t: MonthlyTarget): Promise<{ sent: boolean; to: string[]; report: IntegratorMonthly }> {
  return (await api.post(`${monthlyUrl(t)}/send`, null, { params: monthlyParams(t) })).data;
}

/** Scheduled e-mail of every selected integrator's month-to-date report (admin). */
export interface IntegratorReportSchedule {
  enabled: boolean;
  /** "1".."28" or "last" (último día del mes). */
  days: string[];
  /** HH:MM UTC. */
  time: string;
  /** Empty = every active integrator linked to a client. */
  integrator_ids: number[];
  last_run?: { at: string; manual: boolean; sent: string[]; errors: string[] } | null;
  next_run?: string | null;
  running?: boolean;
  mail?: { configured: boolean; to: string[] };
  cloudflare?: boolean;
}
export async function getIntegratorReportSchedule(): Promise<IntegratorReportSchedule> {
  return (await api.get<IntegratorReportSchedule>("/integrators/report-schedule")).data;
}
export async function saveIntegratorReportSchedule(c: IntegratorReportSchedule): Promise<IntegratorReportSchedule> {
  const { enabled, days, time, integrator_ids } = c;
  return (await api.post<IntegratorReportSchedule>("/integrators/report-schedule", { enabled, days, time, integrator_ids })).data;
}
/** Starts sending now in the background; poll getIntegratorReportSchedule() until !running. */
export async function runIntegratorReportSchedule(): Promise<void> {
  await api.post("/integrators/report-schedule/run");
}

export interface ExecDigestConfig {
  enabled: boolean;
  webhook_url: string | null;
  weekday: number;
  time: string;
  base_url: string | null;
}

export async function getExecDigestConfig(): Promise<ExecDigestConfig> {
  return (await api.get<ExecDigestConfig>("/executive/digest/config")).data;
}

export async function saveExecDigestConfig(cfg: ExecDigestConfig): Promise<ExecDigestConfig> {
  return (await api.post<ExecDigestConfig>("/executive/digest/config", cfg)).data;
}

export async function testExecDigest(): Promise<void> {
  await api.post("/executive/digest/test");
}

export async function previewExecDigest(): Promise<string> {
  return (await api.get<{ text: string }>("/executive/digest/preview")).data.text;
}

// ─── API keys (admin) ────────────────────────────────────────────────────────

export type ApiKeyRole = "reader" | "comercial" | "admin" | "admin_readonly";
export interface ApiKeyItem {
  id: number; name: string; prefix: string; role: ApiKeyRole; created_by: string | null;
  created_at: string; expires_at: string | null; last_used_at: string | null; revoked_at: string | null;
  state: "active" | "revoked" | "expired";
}
export async function getApiKeys(): Promise<ApiKeyItem[]> {
  return (await api.get<ApiKeyItem[]>("/api-keys/")).data;
}
/** The plain `key` comes back only here, once. */
export async function createApiKey(body: { name: string; role: ApiKeyRole; expires_in_days: number | null }): Promise<ApiKeyItem & { key: string }> {
  return (await api.post("/api-keys/", body)).data;
}
export async function revokeApiKey(id: number): Promise<ApiKeyItem> {
  return (await api.post<ApiKeyItem>(`/api-keys/${id}/revoke`)).data;
}
export async function deleteApiKey(id: number): Promise<void> {
  await api.delete(`/api-keys/${id}`);
}

// ── Antipánico ────────────────────────────────────────────────────────────────
export interface PanicZone { zone: string; hosts: string[]; error: string | null; state: "active" | "outdated" | "disabled" | "missing" | null }
export interface PanicClient {
  id: number; name: string; hosts: string[]; active: boolean; live?: boolean;
  activated_at: string | null; activated_by: string | null; reason: string | null; message: string | null;
  zones: PanicZone[]; errors: string[]; target: string | null; blocker: string | null;
}
export interface PanicLogEntry {
  at: string; client_id: number; client: string; action: "activate" | "activate_failed" | "deactivate"; by: string; reason: string;
  hosts: string[]; errors: string[]; removed?: number;
}
export interface PanicOverview {
  config: { page_url: string; message: string; app_url: string; webhook: boolean; live_error?: string };
  configured: boolean; clients: PanicClient[]; log: PanicLogEntry[]; active: number;
}
export async function getPanic(live = true): Promise<PanicOverview> {
  return (await api.get<PanicOverview>("/panic", { params: { live } })).data;
}
export async function activatePanic(clientId: number, body: { confirm: string; reason: string; message: string }) {
  return (await api.post<{ ok: boolean; errors: string[]; target: string }>(`/panic/${clientId}/activate`, body)).data;
}
export async function deactivatePanic(clientId: number, reason: string) {
  return (await api.post<{ ok: boolean; removed: number }>(`/panic/${clientId}/deactivate`, { reason })).data;
}
export async function savePanicConfig(body: { page_url: string; message: string }) {
  return (await api.post("/panic/config", body)).data;
}

// /security → Redirects: old URLs sent somewhere harmless by a Cloudflare Single Redirect
export type RedirectState = "active" | "outdated" | "disabled" | "missing" | null;
export interface SecurityRedirect {
  id: number; host: string; path: string; match: "prefix" | "exact"; target: string; status_code: number;
  preserve_query: boolean; enabled: boolean; note: string; created_at: string; created_by: string;
  updated_at?: string; updated_by?: string; applied_at?: string; error?: string | null; zone?: string; syntax?: string;
  state?: RedirectState; live_error?: string | null; position?: number | null; zone_rules?: number;
  last_24h?: RedirectCounts & { ips: number };
  zone_states?: { zone: string; state: RedirectState; position: number | null; zone_rules: number }[];
}
export interface RedirectInput {
  source: string; match: "prefix" | "exact"; target: string; status_code: number; preserve_query: boolean; enabled: boolean; note: string;
}
export interface RedirectsOverview {
  configured: boolean; items: SecurityRedirect[]; hosts: string[]; live_error: string | null;
  config: { default_target: string; maintenance_page: string | null; nowhere: string };
  log: { at: string; action: string; by: string; id: number; source: string; target: string; error: string | null }[];
  sync?: { running: boolean; synced_at: string | null; error: string | null; items: Record<string, { error?: string | null; synced_at?: string }> };
}
export interface RedirectCounts { requests: number; redirected: number; origin: number; stopped: number }
export interface RedirectIp extends RedirectCounts {
  ip: string; country: string; hours: number; first_seen: string; last_seen: string; ua: string; uas: number; hosts?: string[];
}
export interface RedirectTraffic {
  days: number; since: string | null; running: boolean;
  totals: RedirectCounts & { ips: number }; series: (RedirectCounts & { t: string })[];
  countries: Record<string, number>; paths: Record<string, number>; statuses: Record<string, number>; hosts: Record<string, number>; ips: RedirectIp[];
  state: { error?: string | null; synced_at?: string; truncated?: boolean };
}
export async function getRedirects(live = true): Promise<RedirectsOverview> {
  return (await api.get<RedirectsOverview>("/security/redirects", { params: { live } })).data;
}
export async function createRedirect(body: RedirectInput): Promise<SecurityRedirect> {
  return (await api.post<SecurityRedirect>("/security/redirects", body)).data;
}
export async function updateRedirect(id: number, body: RedirectInput): Promise<SecurityRedirect> {
  return (await api.put<SecurityRedirect>(`/security/redirects/${id}`, body)).data;
}
export async function deleteRedirect(id: number): Promise<void> {
  await api.delete(`/security/redirects/${id}`);
}
export async function getRedirectTraffic(id: number, days = 1): Promise<RedirectTraffic> {
  return (await api.get<RedirectTraffic>(`/security/redirects/${id}/traffic`, { params: { days } })).data;
}
export async function syncRedirects(): Promise<void> {
  await api.post("/security/redirects/sync");
}
export async function saveRedirectsConfig(default_target: string) {
  return (await api.post("/security/redirects/config", { default_target })).data;
}
