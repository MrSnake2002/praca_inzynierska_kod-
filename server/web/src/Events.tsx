import { api } from "./api";
import { formatQuantityValue, formatTime, label } from "./format";
import { usePolling } from "./usePolling";

export default function Events() {
  const { data, error } = usePolling(
    () => api.events(new Date(Date.now() - 24 * 3600_000).toISOString()),
    10_000,
  );
  return (
    <section>
      {error && <p className="error">{error}</p>}
      <p className="muted">Zdarzenia i zmiany stanu z ostatnich 24 godzin, od najnowszych.</p>
      <table className="list">
        <thead>
          <tr>
            <th>Czas</th>
            <th>Urządzenie</th>
            <th>Wielkość</th>
            <th>Wartość</th>
          </tr>
        </thead>
        <tbody>
          {(data ?? []).map((e) => (
            <tr key={`${e.device_id}|${e.quantity}|${e.ts}`}>
              <td>{formatTime(e.ts)}</td>
              <td>{e.device_id}</td>
              <td>{label(e.quantity)}</td>
              <td>{e.kind === "event" ? "zdarzenie" : formatQuantityValue(e.quantity, e.value, null)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
