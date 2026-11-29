import { api } from "./api";
import { formatAge, formatTime } from "./format";
import { usePolling } from "./usePolling";

export default function Adapters() {
  const { data, error } = usePolling(api.adapters, 10_000);
  return (
    <section>
      {error && <p className="error">{error}</p>}
      <p className="muted">Stan adapterów na RPi z wiadomości status (Last Will w MQTT).</p>
      <table className="list">
        <thead>
          <tr>
            <th>Adapter</th>
            <th>Lokalizacja</th>
            <th>Stan</th>
            <th>Od</th>
          </tr>
        </thead>
        <tbody>
          {(data ?? []).map((a) => (
            <tr key={`${a.location}|${a.adapter}`}>
              <td>{a.adapter}</td>
              <td>{a.location}</td>
              <td>
                <span className={`dot ${a.state === "online" ? "ok" : "bad"}`} /> {a.state}
              </td>
              <td title={formatTime(a.ts)}>{formatAge(a.ts)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
