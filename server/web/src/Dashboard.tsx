import { useState } from "react";
import { api, type Latest, type SensorSettings } from "./api";
import { describeFlag, formatAge, formatQuantityValue, label } from "./format";
import { DeviceSettings, FusionSettings, settingsKey, type SettingsMap } from "./SensorSettings";
import { usePolling } from "./usePolling";

// po ilu minutach wartość jest nieaktualna
// bateria i LQI raportują rzadko
const STALE_MIN = { measurement: 15, state: 24 * 60, event: 24 * 60 };
const SLOW_QUANTITIES = new Set(["battery", "link_quality"]);

function isStale(row: Latest, now: number) {
  const limit = SLOW_QUANTITIES.has(row.quantity) ? 6 * 60 : STALE_MIN[row.kind];
  return now - new Date(row.ts).getTime() > limit * 60_000;
}

export default function Dashboard({ onSelect }: { onSelect: (device: string, quantity: string) => void }) {
  const { data, error } = usePolling(api.latest, 10_000);
  const savedPoll = usePolling(api.settings, 30_000);
  const saved = savedPoll.data;
  const [local, setLocal] = useState<SettingsMap>(new Map());
  const [open, setOpen] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const now = Date.now();
  // lokalne zmiany tylko na czas zapisu, potem stan z bazy
  const settings: SettingsMap = new Map((saved ?? []).map((s) => [settingsKey(s.device_id, s.quantity), s]));
  for (const [k, v] of local) settings.set(k, v);
  const save = (s: SensorSettings) => {
    const key = settingsKey(s.device_id, s.quantity);
    setLocal((m) => new Map(m).set(key, s));
    api
      .saveSettings(s)
      .then(
        () => setSaveError(null),
        (e: Error) => setSaveError(e.message),
      )
      .finally(() => {
        savedPoll.refresh();
        // kopia lokalna znika po odświeżeniu (bez mignięcia)
        setTimeout(() => setLocal((m) => {
          const next = new Map(m);
          if (next.get(key) === s) next.delete(key);
          return next;
        }), 1500);
      });
  };
  const byDevice = new Map<string, Latest[]>();
  // średnia ważona tylko na wykresach
  const visible = (data ?? []).filter((r) => r.sensor_type !== "fusion_baseline");
  // fuzja na początku
  const rowsSorted = [...visible].sort(
    (a, b) => Number(b.sensor_type === "fusion") - Number(a.sensor_type === "fusion"),
  );
  for (const row of rowsSorted) byDevice.set(row.device_id, [...(byDevice.get(row.device_id) ?? []), row]);
  // od największej liczby wierszy, fuzja pierwsza, potem alfabetycznie
  const cards = [...byDevice.entries()].sort(
    ([da, a], [db, b]) =>
      b.length - a.length ||
      Number(b[0].sensor_type === "fusion") - Number(a[0].sensor_type === "fusion") ||
      da.localeCompare(db),
  );

  return (
    <section>
      {error && <p className="error">Brak połączenia z API: {error}</p>}
      {saveError && <p className="error">Nie zapisano ustawień: {saveError}</p>}
      {data && data.length === 0 && <p>Brak pomiarów z ostatnich 24 godzin.</p>}
      <div className="grid">
        {cards.map(([device, rows]) => (
          <article key={device} className={rows[0].sensor_type === "fusion" ? "card fusion" : "card"}>
            <header>
              <h3>{device}</h3>
              <span className="muted">
                {rows[0].sensor_type === "fusion" ? "fuzja czujników" : rows[0].sensor_type} · {rows[0].location}
                <button
                  className={open === device ? "gear active" : "gear"}
                  title={rows[0].sensor_type === "fusion" ? "Czujniki w fuzji" : "Fuzja i alarmy tego urządzenia"}
                  onClick={() => setOpen(open === device ? null : device)}
                >
                  ⚙
                </button>
              </span>
            </header>
            {open === device &&
              (rows[0].sensor_type === "fusion" ? (
                <FusionSettings fusionRows={rows} all={visible} map={settings} onSave={save} />
              ) : (
                <DeviceSettings rows={rows} map={settings} onSave={save} />
              ))}
            <table>
              <tbody>
                {rows.map((r) => (
                  <tr
                    key={r.quantity}
                    className={isStale(r, now) ? "stale" : undefined}
                    onClick={() => onSelect(r.device_id, r.quantity)}
                    title="Pokaż wykres"
                  >
                    <td>{label(r.quantity)}</td>
                    <td className="value">
                      {formatQuantityValue(r.quantity, r.value, r.unit)}
                      {r.quality.uncertainty !== null && r.sensor_type === "fusion" && (
                        <span className="muted"> ±{r.quality.uncertainty.toFixed(2)}</span>
                      )}
                      {r.quality.status !== "good" && (
                        <span className={`badge ${r.quality.status}`} title={r.quality.flags.join(", ")}>
                          {r.quality.status}
                        </span>
                      )}
                      {r.sensor_type === "fusion" && r.quality.flags.length > 0 && (
                        <div className="flags">{r.quality.flags.map(describeFlag).join(", ")}</div>
                      )}
                    </td>
                    <td className="muted">{formatAge(r.ts, now)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </article>
        ))}
      </div>
    </section>
  );
}
