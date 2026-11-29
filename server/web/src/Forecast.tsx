import type { Accuracy, Prediction } from "./api";

export const METHOD_LABELS: Record<string, string> = {
  naive: "naiwna (bez zmian)",
  linear: "trend liniowy",
  holt: "Holt",
};

export const METHOD_COLORS: Record<string, string> = {
  naive: "var(--muted)",
  linear: "var(--warn)",
  holt: "var(--s4)",
};

// start w chwili prognozy, potem horyzonty; dla Holta pasmo
export function forecastPoints(preds: Prediction[], lastValue: number | undefined) {
  if (!preds.length || lastValue === undefined) return [];
  const made = new Date(preds[0].made_at).getTime();
  const byTarget = new Map<number, Record<string, unknown>>();
  byTarget.set(made, { t: made, f_naive: lastValue, f_linear: lastValue, f_holt: lastValue, f_band: [lastValue, lastValue] });
  for (const p of preds) {
    const t = new Date(p.target_ts).getTime();
    const point = byTarget.get(t) ?? { t };
    point[`f_${p.method}`] = p.value;
    if (p.method === "holt") point.f_band = [p.lower, p.upper];
    byTarget.set(t, point);
  }
  return [...byTarget.values()];
}

export function AccuracyTable({ rows }: { rows: Accuracy[] }) {
  if (!rows.length) {
    return <p className="muted">Ocena prognoz pojawi się po upływie pierwszego horyzontu (15 min).</p>;
  }
  return (
    <table className="list accuracy">
      <thead>
        <tr>
          <th>Horyzont</th>
          <th>Metoda</th>
          <th>Liczba prognoz</th>
          <th>MAE</th>
          <th>RMSE</th>
          <th>Obciążenie</th>
          <th>Pokrycie przedziału 95%</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={`${r.horizon_min}|${r.method}`}>
            <td>{r.horizon_min} min</td>
            <td>
              <span className="dot" style={{ background: METHOD_COLORS[r.method] }} /> {METHOD_LABELS[r.method] ?? r.method}
            </td>
            <td>{r.n}</td>
            <td>{r.mae.toFixed(3)}</td>
            <td>{r.rmse.toFixed(3)}</td>
            <td>{r.bias >= 0 ? "+" : ""}{r.bias.toFixed(3)}</td>
            <td>{Math.round(100 * r.coverage)}%</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
