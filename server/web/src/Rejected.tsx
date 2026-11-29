import { Fragment, useState } from "react";
import { api } from "./api";
import { formatTime, prettyPayload, rejectionKind } from "./format";
import { usePolling } from "./usePolling";

// odrzucone przez walidację, klik pokazuje treść
export default function Rejected() {
  const { data, error } = usePolling(() => api.rejected(200), 10_000);
  const [open, setOpen] = useState<string | null>(null);
  const rows = data ?? [];

  const counts = new Map<string, number>();
  for (const r of rows) counts.set(rejectionKind(r.error), (counts.get(rejectionKind(r.error)) ?? 0) + 1);

  return (
    <section>
      {error && <p className="error">{error}</p>}
      <p className="muted">
        Ostatnie wiadomości odrzucone przez walidację w ingeście (do 200), od najnowszych. Kliknij wiersz, żeby zobaczyć
        treść.
      </p>
      {data && rows.length === 0 && <p>Brak odrzuconych wiadomości.</p>}
      {counts.size > 0 && (
        <p className="summary">
          {[...counts].map(([kind, n]) => (
            <span key={kind} className="pill">
              {kind}: <strong>{n}</strong>
            </span>
          ))}
        </p>
      )}
      {rows.length > 0 && (
        <table className="list">
          <thead>
            <tr>
              <th>Odebrano</th>
              <th>Temat</th>
              <th>Rodzaj</th>
              <th>Błąd</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => {
              const key = `${r.received}|${r.topic}|${i}`;
              return (
                <Fragment key={key}>
                  <tr className="clickable" onClick={() => setOpen(open === key ? null : key)}>
                    <td>{formatTime(r.received)}</td>
                    <td className="mono">{r.topic}</td>
                    <td>{rejectionKind(r.error)}</td>
                    <td className="wrap">{r.error}</td>
                  </tr>
                  {open === key && (
                    <tr>
                      <td colSpan={4}>
                        <pre className="payload">{prettyPayload(r.payload)}</pre>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      )}
    </section>
  );
}
