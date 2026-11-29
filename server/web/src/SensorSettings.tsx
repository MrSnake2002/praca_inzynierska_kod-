import type { AnomalyMethod, Latest, SensorSettings } from "./api";
import { ANOMALY_LABELS, label } from "./format";

// ⚙: udział w fuzji i metody anomalii, działa od następnego cyklu

export const METHODS: AnomalyMethod[] = ["range", "spike", "zscore", "stuck", "missing", "drift", "consistency"];

// jak FUSION_EXCLUDE w analytics
const NOT_FUSED = new Set(["battery", "link_quality", "target_distance", "co2_voltage"]);
const PRESENCE_INPUTS = new Set(["presence", "occupancy", "door_closed", "contact_closed", "illuminance"]);
// wejścia „potrzeba wietrzenia”
const VENTILATION_INPUTS = new Set(["co2", "humidity", "tvoc", "contact_closed"]);
// wyniki pochodne bez własnych wejść
const DERIVED = new Set(["presence_probability", "ventilation_state", "co2_minutes_to_limit"]);
// jak SKIP_QUANTITIES w analytics
const NO_ANOMALY = new Set(["battery", "link_quality"]);

export const fusable = (r: Latest) =>
  (r.kind === "measurement" && typeof r.value === "number" && !NOT_FUSED.has(r.quantity)) ||
  PRESENCE_INPUTS.has(r.quantity) ||
  VENTILATION_INPUTS.has(r.quantity);

const inputsOf = (fused: string, quantity: string) =>
  fused === "presence" ? PRESENCE_INPUTS.has(quantity) : fused === "ventilation_need" ? VENTILATION_INPUTS.has(quantity) : quantity === fused;
export const checkable = (r: Latest) => r.kind === "measurement" && typeof r.value === "number" && !NO_ANOMALY.has(r.quantity);

export type SettingsMap = Map<string, SensorSettings>;
export const settingsKey = (device: string, quantity: string) => `${device}|${quantity}`;

export function settingsFor(map: SettingsMap, device: string, quantity: string): SensorSettings {
  return map.get(settingsKey(device, quantity)) ?? { device_id: device, quantity, in_fusion: true, anomaly_off: [] };
}

interface Props {
  map: SettingsMap;
  onSave: (s: SensorSettings) => void;
}

// jedno urządzenie: w fuzji + metody alarmów
export function DeviceSettings({ rows, map, onSave }: Props & { rows: Latest[] }) {
  const shown = rows.filter((r) => fusable(r) || checkable(r));
  if (!shown.length) return <p className="muted">To urządzenie nie ma ustawień fuzji ani alarmów.</p>;
  return (
    <div className="settings">
      {shown.map((r) => {
        const s = settingsFor(map, r.device_id, r.quantity);
        return (
          <div key={r.quantity} className="settings-row">
            <span className="settings-label">{label(r.quantity)}</span>
            {fusable(r) && (
              <label className="check">
                <input type="checkbox" checked={s.in_fusion} onChange={(e) => onSave({ ...s, in_fusion: e.target.checked })} />
                w fuzji
              </label>
            )}
            {checkable(r) && (
              <span className="chips" title="Metody wykrywania anomalii (kliknij, aby wyłączyć lub włączyć)">
                {METHODS.map((m) => {
                  const on = !s.anomaly_off.includes(m);
                  return (
                    <button
                      key={m}
                      className={on ? "chip on" : "chip"}
                      onClick={() =>
                        onSave({ ...s, anomaly_off: on ? [...s.anomaly_off, m] : s.anomaly_off.filter((x) => x !== m) })
                      }
                    >
                      {ANOMALY_LABELS[m]}
                    </button>
                  );
                })}
              </span>
            )}
          </div>
        );
      })}
    </div>
  );
}

// fuzja: czujniki wejściowe dla każdej wielkości
export function FusionSettings({ fusionRows, all, map, onSave }: Props & { fusionRows: Latest[]; all: Latest[] }) {
  const location = fusionRows[0]?.location;
  const groups: { title: string; inputs: Latest[] }[] = [];
  for (const f of fusionRows) {
    if (DERIVED.has(f.quantity)) continue;
    const inputs = all.filter(
      (r) =>
        r.location === location &&
        r.sensor_type !== "fusion" &&
        r.sensor_type !== "fusion_baseline" &&
        inputsOf(f.quantity, r.quantity),
    );
    if (inputs.length) groups.push({ title: label(f.quantity), inputs });
  }
  if (!groups.length) return <p className="muted">Brak czujników wejściowych.</p>;
  return (
    <div className="settings">
      {groups.map((g) => (
        <div key={g.title} className="settings-row">
          <span className="settings-label">{g.title}</span>
          <span className="chips">
            {g.inputs.map((r) => {
              const s = settingsFor(map, r.device_id, r.quantity);
              return (
                <label key={`${r.device_id}|${r.quantity}`} className="check">
                  <input type="checkbox" checked={s.in_fusion} onChange={(e) => onSave({ ...s, in_fusion: e.target.checked })} />
                  {r.device_id}
                  {(g.title === label("presence") || g.title === label("ventilation_need")) && <span className="muted"> ({label(r.quantity)})</span>}
                </label>
              );
            })}
          </span>
        </div>
      ))}
    </div>
  );
}
