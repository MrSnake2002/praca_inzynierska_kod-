import { api } from "./api";
import { ANOMALY_LABELS, formatDuration, formatTime, formatValue, label } from "./format";
import { usePolling } from "./usePolling";

export default function Anomalies({ onSelect }: { onSelect: (device: string, quantity: string) => void }) {
  const { data, error } = usePolling(
    () => api.anomalies(new Date(Date.now() - 7 * 24 * 3600_000).toISOString()),
    30_000,
  );
  return (
    <section>
      {error && <p className="error">{error}</p>}
      <p className="muted">
        Anomalie z ostatnich 7 dni, od najnowszych. Kolejne odczyty z tą samą anomalią tworzą jeden epizod; wartość
        i wynik dotyczą najgorszego odczytu. Wynik i próg zależą od metody (z-score: liczba odchyleń standardowych,
        skok: zmiana na minutę, brak danych: minuty ciszy).
      </p>
      {data && data.length === 0 && <p>Brak anomalii.</p>}
      {data && data.length > 0 && (
        <table className="list">
          <thead>
            <tr>
              <th>Czas</th>
              <th>Urządzenie</th>
              <th>Wielkość</th>
              <th>Trwanie</th>
              <th>Metoda</th>
              <th>Wartość</th>
              <th>Wynik / próg</th>
            </tr>
          </thead>
          <tbody>
            {data.map((a) => (
              <tr
                key={`${a.device_id}|${a.quantity}|${a.ts}|${a.method}`}
                className="clickable"
                onClick={() => onSelect(a.device_id, a.quantity)}
                title={a.detail ?? ""}
              >
                <td>{formatTime(a.ts)}</td>
                <td>{a.device_id}</td>
                <td>{label(a.quantity)}</td>
                <td>{a.method === "missing" ? "—" : formatDuration(a.ts, a.ts_end)}</td>
                <td>
                  <span className={`badge method-${a.method}`}>{ANOMALY_LABELS[a.method] ?? a.method}</span>
                </td>
                <td>{a.value === null ? "—" : formatValue(a.value, null)}</td>
                <td>
                  {a.score.toFixed(1)} / {a.threshold.toFixed(1)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
