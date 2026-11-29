// adresy względne, nginx przekazuje /api

export type Value = number | boolean | string | null;

export interface Quality {
  status: "good" | "suspect" | "bad";
  flags: string[];
  uncertainty: number | null;
}

export interface Latest {
  device_id: string;
  sensor_type: string;
  location: string;
  quantity: string;
  kind: "measurement" | "event" | "state";
  value: Value;
  unit: string | null;
  ts: string;
  quality: Quality;
}

export interface DeviceQuantity {
  quantity: string;
  kind: string;
  unit: string | null;
  last_ts: string;
}

export interface Device {
  device_id: string;
  sensor_type: string;
  location: string;
  quantities: DeviceQuantity[];
}

export interface RawPoint {
  ts: string;
  value: Value;
  quality: string;
  flags: string[];
  uncertainty: number | null;
}

export interface BucketPoint {
  ts: string;
  avg: number;
  min: number;
  max: number;
  n: number;
}

export type Bucket = "raw" | "1m" | "5m" | "15m" | "1h" | "1d";

export interface Series {
  device_id: string;
  quantity: string;
  bucket: Bucket;
  points: (RawPoint | BucketPoint)[];
}

export interface EventRow {
  ts: string;
  device_id: string;
  quantity: string;
  kind: string;
  value: Value;
}

export interface AdapterState {
  location: string;
  adapter: string;
  state: string;
  ts: string;
}

export interface AnomalyRow {
  ts: string;
  ts_end: string;
  detected_at: string;
  location: string;
  device_id: string;
  quantity: string;
  value: number | null;
  method: "range" | "spike" | "zscore" | "stuck" | "missing";
  score: number;
  threshold: number;
  detail: string | null;
}

export interface Prediction {
  made_at: string;
  target_ts: string;
  horizon_min: number;
  method: "naive" | "linear" | "holt";
  value: number;
  lower: number;
  upper: number;
}

export interface Accuracy {
  method: string;
  horizon_min: number;
  n: number;
  mae: number;
  rmse: number;
  bias: number;
  coverage: number;
}

export interface RejectedRow {
  received: string;
  topic: string;
  error: string;
  payload: string;
}

export type AnomalyMethod = "range" | "spike" | "zscore" | "stuck" | "missing" | "drift" | "consistency" | "battery" | "link";

export interface SensorSettings {
  device_id: string;
  quantity: string;
  in_fusion: boolean;
  anomaly_off: AnomalyMethod[];
}

export interface Command {
  id: number;
  ts: string;
  location: string;
  actuator: string;
  action: "on" | "off";
  source: "auto" | "manual";
  rule: string | null;
  mode: string | null;
  reason: string | null;
  status: "pending" | "sent" | "acked" | "failed" | "shadow" | "expired";
  sent_ts: string | null;
  ack_ts: string | null;
  ack_state: string | null;
  error: string | null;
}

export interface ActuatorState {
  location: string;
  actuator: string;
  rule: string;
  on: boolean | null;
  since: string | null;
  last_command: Command | null;
  manual_hold_until: string | null;
}

export interface ControlRule {
  rule: string;
  actuator: string | null;
  modes: string[];
  enabled: boolean;
  mode: string | null;
}

export interface Advice {
  location: string;
  rule: string;
  active: boolean;
  ts: string;
  reason: string | null;
}

export interface Control {
  actuators: ActuatorState[];
  rules: ControlRule[];
  advice: Advice[];
}

async function send<T>(method: string, path: string, body: unknown): Promise<T> {
  const res = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return res.json() as Promise<T>;
}

async function put<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return res.json() as Promise<T>;
}

async function get<T>(path: string, params: Record<string, string | undefined> = {}): Promise<T> {
  const query = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") query.set(k, v);
  const qs = query.toString();
  const res = await fetch(qs ? `${path}?${qs}` : path);
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return res.json() as Promise<T>;
}

export const api = {
  devices: () => get<Device[]>("/api/devices"),
  latest: () => get<Latest[]>("/api/latest"),
  series: (device_id: string, quantity: string, start: string, end: string, bucket: Bucket) =>
    get<Series>("/api/series", { device_id, quantity, start, end, bucket }),
  events: (start: string, device_id?: string) => get<EventRow[]>("/api/events", { start, device_id }),
  adapters: () => get<AdapterState[]>("/api/adapters"),
  predictions: (device_id: string, quantity: string) =>
    get<Prediction[]>("/api/predictions", { device_id, quantity }),
  accuracy: (device_id: string, quantity: string) =>
    get<Accuracy[]>("/api/predictions/accuracy", { device_id, quantity }),
  anomalies: (start: string, device_id?: string, quantity?: string, end?: string) =>
    get<AnomalyRow[]>("/api/anomalies", { start, end, device_id, quantity }),
  settings: () => get<SensorSettings[]>("/api/settings"),
  saveSettings: (s: SensorSettings) =>
    put<SensorSettings>(`/api/settings/${encodeURIComponent(s.device_id)}/${encodeURIComponent(s.quantity)}`, {
      in_fusion: s.in_fusion,
      anomaly_off: s.anomaly_off,
    }),
  control: () => get<Control>("/api/control"),
  commands: (limit = 100) => get<Command[]>("/api/commands", { limit: String(limit) }),
  sendCommand: (location: string, actuator: string, action: "on" | "off") =>
    send<Command>("POST", "/api/commands", { location, actuator, action }),
  saveRule: (rule: string, enabled: boolean, mode: string | null) =>
    send<ControlRule>("PUT", `/api/control/rules/${encodeURIComponent(rule)}`, { enabled, mode }),
  rejected: (limit = 200) => get<RejectedRow[]>("/api/rejected", { limit: String(limit) }),
};
