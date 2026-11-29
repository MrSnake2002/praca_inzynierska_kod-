import type { Bucket, Value } from "./api";

const UNITS: Record<string, string> = {
  Cel: "°C",
  "%": "%",
  "1": "", // UCUM: wielkość bezwymiarowa (np. jakość łącza Zigbee)
  "[ppb]": "ppb",
  lx: "lx",
  m: "m",
  V: "V",
  ppm: "ppm",
  min: "min",
};

export const QUANTITY_LABELS: Record<string, string> = {
  temperature: "Temperatura",
  humidity: "Wilgotność",
  tvoc: "TVOC",
  illuminance: "Natężenie światła",
  target_distance: "Odległość celu",
  presence: "Obecność",
  presence_probability: "Prawdopodobieństwo obecności",
  occupancy: "Ruch",
  contact_closed: "Okno zamknięte",
  door_closed: "Drzwi zamknięte",
  beam_break: "Przerwanie wiązki",
  air_quality: "Jakość powietrza",
  battery: "Bateria",
  link_quality: "Jakość łącza",
  co2: "CO₂",
  co2_voltage: "CO₂ (napięcie)",
  rain_level: "Poziom opadu",
  rain: "Deszcz",
  ventilation_need: "Potrzeba wietrzenia",
  ventilation_state: "Powietrze",
  co2_minutes_to_limit: "CO₂ 1000 ppm za",
  actuator_on: "Włączony",
  advice_lights: "Zalecenie: wyłącz światło",
  advice_cold_window: "Zalecenie: zamknij okno",
};

// sterowanie (analytics/control.py)
export const ACTUATOR_LABELS: Record<string, string> = { wentylator: "Wentylator", alarm_okna: "Alarm: zamknij okno (deszcz)" };
// opisy kart w Sterowaniu
export const ACTUATOR_DESCRIPTIONS: Record<string, string> = {
  wentylator:
    "Wietrzy pokój. Włącza się, gdy CO₂ przekroczy 1000 ppm (w trybie predykcyjnym już wtedy, gdy prognoza przewiduje to w ciągu 15 min), " +
    "ale tylko gdy ktoś jest w pokoju i okno jest zamknięte. Wyłącza się poniżej 900 ppm.",
  alarm_okna:
    "Sygnał (np. buzzer lub dioda), który ostrzega, że pada deszcz, a okno jest otwarte. Włącza się, gdy czujnik deszczu wykryje opady " +
    "i kontaktron pokazuje otwarte okno. Wyłącza się, gdy okno zostanie zamknięte albo przestanie padać.",
};
export const RULE_LABELS: Record<string, string> = {
  co2_ventilation: "Wentylacja wg CO₂",
  rain_window: "Alarm: pada, a okno otwarte",
  advice_lights: "Zalecenie: pusty pokój, wyłącz światło",
  advice_cold_window: "Zalecenie: wychłodzenie, zamknij okno",
};
export const MODE_LABELS: Record<string, string> = { reactive: "reaktywny", predictive: "predykcyjny" };
export const COMMAND_STATUS: Record<string, string> = {
  pending: "czeka na wysłanie",
  sent: "wysłane, brak potwierdzenia",
  acked: "potwierdzone",
  failed: "odrzucone",
  shadow: "cień (niewysłane)",
  expired: "przeterminowane (nie wysłano w 10 min)",
};

// kody z analytics/ventilation.py
export const VENTILATION_STATES: Record<number, string> = {
  0: "ok",
  1: "wietrz",
  2: "pilnie wietrz",
  3: "wietrzenie trwa",
};

// wielkości kodowane -> tekst
export function formatQuantityValue(quantity: string, value: Value, unit: string | null): string {
  if (quantity === "ventilation_state" && typeof value === "number") return VENTILATION_STATES[value] ?? String(value);
  return formatValue(value, unit);
}

export const label = (quantity: string) => QUANTITY_LABELS[quantity] ?? quantity;

export const unitLabel = (unit: string | null) => (unit ? (UNITS[unit] ?? unit) : "");

// napięcie dokładnie (kalibracja CO₂), całkowite bez ułamka, reszta wg wielkości
function decimals(value: number, unit: string | null): number {
  if (unit === "V") return 4;
  if (Number.isInteger(value)) return 0;
  const a = Math.abs(value);
  return a >= 100 ? 0 : a >= 10 ? 1 : 2;
}

export function formatValue(value: Value, unit: string | null): string {
  if (value === null) return "—";
  if (typeof value === "boolean") return value ? "tak" : "nie";
  if (typeof value === "number") {
    return `${value.toFixed(decimals(value, unit))} ${unitLabel(unit)}`.trim();
  }
  return value;
}

export function formatAge(ts: string, now: number = Date.now()): string {
  const s = Math.max(0, Math.round((now - new Date(ts).getTime()) / 1000));
  if (s < 60) return `${s} s temu`;
  if (s < 3600) return `${Math.floor(s / 60)} min temu`;
  if (s < 86400) return `${Math.floor(s / 3600)} h temu`;
  return `${Math.floor(s / 86400)} dni temu`;
}

// do doby sama godzina, dłużej data + godzina
export const formatTick = (t: number, hours: number) =>
  new Date(t).toLocaleString("pl-PL", hours <= 24 ? { hour: "2-digit", minute: "2-digit" } : { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });

export const formatTime = (ts: string) =>
  new Date(ts).toLocaleString("pl-PL", { hour: "2-digit", minute: "2-digit", second: "2-digit", day: "2-digit", month: "2-digit" });

// zakres -> przedział agregacji (setki punktów)
export const RANGES: { key: string; label: string; hours: number; bucket: Bucket }[] = [
  { key: "1h", label: "1 godzina", hours: 1, bucket: "raw" },
  { key: "6h", label: "6 godzin", hours: 6, bucket: "1m" },
  { key: "24h", label: "24 godziny", hours: 24, bucket: "5m" },
  { key: "7d", label: "7 dni", hours: 24 * 7, bucket: "1h" },
  { key: "30d", label: "30 dni", hours: 24 * 30, bucket: "1d" },
];

export const ANOMALY_LABELS: Record<string, string> = {
  range: "Poza zakresem",
  spike: "Skok",
  zscore: "Odchylenie (z-score)",
  stuck: "Zawieszony czujnik",
  missing: "Brak danych",
  drift: "Dryf względem fuzji",
  consistency: "Niespójność z innymi czujnikami",
  battery: "Słaba bateria",
  link: "Słabe łącze Zigbee",
};

// np. „40 s”, „3 min”
export function formatDuration(start: string, end: string): string {
  const s = Math.round((new Date(end).getTime() - new Date(start).getTime()) / 1000);
  if (s < 1) return "1 odczyt";
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1)} h`;
}

// flagi fuzji
export function describeFlag(flag: string): string {
  if (flag.startsWith("rejected:")) return `odrzucono: ${flag.slice(9)}`;
  if (flag.startsWith("anomaly:")) return `pominięto (anomalia): ${flag.slice(8)}`;
  if (flag === "inconsistent") return "czujniki niezgodne";
  if (flag === "single_source") return "tylko jeden czujnik";
  if (flag === "kalman_reset") return "filtr wystartował od nowa (gwałtowna zmiana)";
  if (flag === "no_uncertainty") return "bez niepewności czujników";
  if (flag === "ventilation_ineffective") return "okno otwarte ponad 10 min, a CO₂ nie spada";
  if (flag === "can_close") return "powietrze wymienione, można zamknąć okno";
  if (flag === "empty_room") return "nikogo nie ma, stan obniżony";
  if (flag.startsWith("assumed_sigma:")) return `przyjęta niepewność: ${flag.slice(14)}`;
  return flag;
}

// z komunikatu ingest/validate.py
export function rejectionKind(error: string): string {
  if (error.startsWith("to nie jest JSON")) return "niepoprawny JSON";
  if (error.startsWith("temat ")) return "temat niezgodny z rekordem";
  return "niezgodny ze schematem";
}

// JSON z wcięciami, reszta bez zmian
export function prettyPayload(payload: string): string {
  try {
    return JSON.stringify(JSON.parse(payload), null, 2);
  } catch {
    return payload;
  }
}
