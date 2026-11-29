import { useEffect, useMemo, useRef, useState } from "react";
import {
  Area, CartesianGrid, ComposedChart, Line, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { api, type Device } from "./api";
import { formatTick, formatTime, label, RANGES, unitLabel, VENTILATION_STATES } from "./format";
import { AccuracyTable, forecastPoints, METHOD_COLORS, METHOD_LABELS } from "./Forecast";
import { gapThreshold, holdLastState, seriesColor, splitGaps, timeTicks, toChartPoints, valueAt, withUniqueIds } from "./series";
import { usePolling } from "./usePolling";

export { toChartPoints } from "./series";

// wybór z pulpitu albo listy anomalii
export interface Selection {
  device: string;
  quantity: string;
}

// wszystkie czujniki wielkości w pomieszczeniu + fuzja
interface Panel {
  id: number;
  location: string;
  quantity: string;
  hidden: string[]; // czujniki wyłączone kliknięciem w legendę
}

const STORAGE_KEY = "iot.chartPanels";
const BUCKET_MS: Record<string, number> = { raw: 0, "1m": 60e3, "5m": 300e3, "15m": 900e3, "1h": 3600e3, "1d": 86400e3 };

const nextId = (ps: Panel[]) => Math.max(0, ...ps.map((p) => p.id)) + 1;

function loadPanels(): Panel[] {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "[]");
    return Array.isArray(saved) ? withUniqueIds(saved) : [];
  } catch {
    return [];
  }
}

interface Group {
  location: string;
  quantity: string;
  unit: string | null;
  kind: string;
  devices: string[];
}

// (pomieszczenie, wielkość) -> czujniki
function groupsOf(devices: Device[]) {
  const groups = new Map<string, Group>();
  for (const d of devices)
    for (const q of d.quantities) {
      const key = `${d.location}|${q.quantity}`;
      const g = groups.get(key) ?? { location: d.location, quantity: q.quantity, unit: q.unit, kind: q.kind, devices: [] };
      g.devices.push(d.device_id);
      groups.set(key, g);
    }
  // fuzja pierwsza: stały kolor i miejsce w legendzie
  for (const g of groups.values()) g.devices.sort((a, b) => Number(b.startsWith("fusion-")) - Number(a.startsWith("fusion-")) || a.localeCompare(b));
  return groups;
}

export default function Chart({ selection }: { selection: Selection | null }) {
  const [rangeKey, setRangeKey] = useState("24h");
  const range = RANGES.find((r) => r.key === rangeKey)!;
  const devices = usePolling(api.devices, 60_000).data ?? [];
  const groups = useMemo(() => groupsOf(devices), [devices]);
  const [panels, setPanels] = useState<Panel[]>(loadPanels);

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(panels));
    } catch {
      /* brak localStorage */
    }
  }, [panels]);

  // na start temperatura
  useEffect(() => {
    if (panels.length || !groups.size) return;
    const first = [...groups.values()].find((g) => g.quantity === "temperature") ?? [...groups.values()][0];
    setPanels((ps) => (ps.length ? ps : [{ id: 1, location: first.location, quantity: first.quantity, hidden: [] }]));
  }, [groups, panels.length]);

  // wybór z pulpitu/anomalii: wykres na górę
  // każdy wybór tylko raz (lista odświeża się co minutę)
  const handled = useRef<Selection | null>(null);
  useEffect(() => {
    if (!selection || handled.current === selection || !devices.length) return;
    const device = devices.find((d) => d.device_id === selection.device);
    if (!device) return;
    handled.current = selection;
    setPanels((ps) => {
      const existing = ps.find((p) => p.location === device.location && p.quantity === selection.quantity);
      const panel = existing ?? { id: nextId(ps), location: device.location, quantity: selection.quantity, hidden: [] };
      return [{ ...panel, hidden: panel.hidden.filter((h) => h !== selection.device) }, ...ps.filter((p) => p !== existing)];
    });
    window.scrollTo({ top: 0 });
  }, [selection, devices]);

  const update = (id: number, change: Partial<Panel>) =>
    setPanels((ps) => ps.map((p) => (p.id === id ? { ...p, ...change } : p)));
  const options = [...groups.values()].sort((a, b) => a.location.localeCompare(b.location) || label(a.quantity).localeCompare(label(b.quantity)));

  return (
    <section>
      <div className="controls">
        <div className="segmented">
          {RANGES.map((r) => (
            <button key={r.key} className={r.key === rangeKey ? "active" : ""} onClick={() => setRangeKey(r.key)}>
              {r.label}
            </button>
          ))}
        </div>
        <button
          onClick={() => {
            const used = new Set(panels.map((p) => `${p.location}|${p.quantity}`));
            const next = options.find((o) => !used.has(`${o.location}|${o.quantity}`)) ?? options[0];
            if (next) setPanels((ps) => [...ps, { id: nextId(ps), location: next.location, quantity: next.quantity, hidden: [] }]);
          }}
        >
          + Dodaj wykres
        </button>
      </div>
      <p className="muted">
        Na jednym wykresie wszystkie czujniki danej wielkości w pomieszczeniu, z fuzją (gruba granatowa linia).
        Kliknięcie w legendę ukrywa lub pokazuje czujnik. Linia przerywana: interpolacja przez długą przerwę w danych.
      </p>
      <div className="charts-grid">
      {panels.map((p) => (
        <ChartPanel
          key={p.id}
          panel={p}
          group={groups.get(`${p.location}|${p.quantity}`)}
          options={options}
          range={range}
          onChange={(change) => update(p.id, change)}
          onRemove={panels.length > 1 ? () => setPanels((ps) => ps.filter((x) => x.id !== p.id)) : undefined}
        />
      ))}
      </div>
    </section>
  );
}

interface PanelProps {
  panel: Panel;
  group: Group | undefined;
  options: { location: string; quantity: string }[];
  range: (typeof RANGES)[number];
  onChange: (change: Partial<Panel>) => void;
  onRemove?: () => void;
}

function ChartPanel({ panel, group, options, range, onChange, onRemove }: PanelProps) {
  const devices = group?.devices ?? [];
  const isBool = group ? group.kind !== "measurement" : false;
  const key = `${panel.location}|${panel.quantity}`;
  // stan powietrza: kod 0–3 -> nazwy
  const isVentState = panel.quantity === "ventilation_state";

  const { data, error } = usePolling(
    () => {
      const end = new Date();
      const start = new Date(end.getTime() - range.hours * 3600_000);
      return Promise.all(
        devices.map((d) => api.series(d, panel.quantity, start.toISOString(), end.toISOString(), range.bucket)),
      );
    },
    30_000,
    [key, devices.join(","), range.key],
  );
  const anomalies = usePolling(
    () => api.anomalies(new Date(Date.now() - range.hours * 3600_000).toISOString(), undefined, panel.quantity),
    30_000,
    [key, range.key],
  ).data;

  // linia z przerwami + odcinki interpolacji
  const series = useMemo(
    () =>
      (data ?? []).map((s) => {
        // numeracja bez fuzji, pierwszy czujnik = pierwszy kolor
        const i = (data ?? []).filter((d) => !d.device_id.startsWith("fusion-")).indexOf(s);
        const color = seriesColor(s.device_id, i);
        // stany bez interpolacji, ostatni do „teraz”
        if (isBool) {
          const points = holdLastState(toChartPoints(s.points), Date.now());
          return { device: s.device_id, color, points, reach: 0, line: points, gaps: [], count: 0 };
        }
        const points = toChartPoints(s.points);
        const minGap = Math.max(2 * 60e3, 2.5 * BUCKET_MS[range.bucket]);
        return { device: s.device_id, color, points, reach: gapThreshold(points, minGap) / 2, ...splitGaps(points, minGap) };
      }),
    [data, range.bucket, isBool],
  );
  const visible = series.filter((s) => !panel.hidden.includes(s.device));
  const allPoints = visible.flatMap((s) => s.points);
  const t0 = allPoints.reduce((m, p) => Math.min(m, p.t), Infinity);
  const t1 = allPoints.reduce((m, p) => Math.max(m, p.t), -Infinity);
  const gapCount = visible.reduce((n, s) => n + s.count, 0);

  // pasmo min–max tylko przy jednej serii
  const single = visible.length === 1 && range.bucket !== "raw" ? visible[0] : null;

  // prognoza: fuzja temp./wilg., krótkie zakresy
  const fusion = devices.find((d) => d.startsWith("fusion-"));
  const forecastable = !!fusion && ["temperature", "humidity"].includes(panel.quantity);
  const fusionVisible = forecastable && !panel.hidden.includes(fusion!);
  const preds = usePolling(
    () => (forecastable ? api.predictions(fusion!, panel.quantity) : Promise.resolve([])),
    60_000,
    [key, forecastable],
  ).data;
  const accuracy = usePolling(
    () => (forecastable ? api.accuracy(fusion!, panel.quantity) : Promise.resolve([])),
    60_000,
    [key, forecastable],
  ).data;
  const fusionSeries = series.find((s) => s.device === fusion);
  const future =
    fusionVisible && range.hours <= 6
      ? forecastPoints(preds ?? [], fusionSeries?.points[fusionSeries.points.length - 1]?.value ?? undefined)
      : [];

  // oś: od teraz − zakres do teraz + horyzont prognozy
  const xEnd = Math.max(Date.now(), ...future.map((f) => f.t as number));
  const xStart = Date.now() - range.hours * 3600_000;

  // anomalie w kolorze czujnika
  const marks = (anomalies ?? [])
    .filter((a) => a.location === panel.location && visible.some((s) => s.device === a.device_id))
    .map((a) => ({
      x1: Math.max(new Date(a.ts).getTime(), t0),
      x2: Math.min(new Date(a.ts_end).getTime(), t1),
      color: visible.find((s) => s.device === a.device_id)!.color,
    }))
    .filter((m) => allPoints.length > 0 && m.x1 <= t1 && m.x2 >= t0);

  const toggle = (device: string) =>
    onChange({ hidden: panel.hidden.includes(device) ? panel.hidden.filter((h) => h !== device) : [...panel.hidden, device] });

  return (
    <div className="chart-panel">
      <div className="panel-head">
        <select
          value={key}
          onChange={(e) => {
            const [location, quantity] = e.target.value.split("|");
            onChange({ location, quantity, hidden: [] });
          }}
        >
          {!group && <option value={key}>{panel.location} · {label(panel.quantity)} (brak danych)</option>}
          {options.map((o) => (
            <option key={`${o.location}|${o.quantity}`} value={`${o.location}|${o.quantity}`}>
              {o.location} · {label(o.quantity)}
            </option>
          ))}
        </select>
        <span className="muted status" title={error ?? undefined}>
          {error && <span className="error">{error} · </span>}
          {range.bucket === "raw" ? "surowe pomiary" : `średnie ${range.bucket}`} · {allPoints.length} punktów
          {gapCount > 0 && ` · przerwy: ${gapCount}`}
          {marks.length > 0 && ` · anomalie: ${marks.length}`}
          {isBool && (range.bucket === "raw" ? " · stan: tak/nie" : " · udział czasu w stanie „tak”")}
        </span>
        {onRemove && (
          <button className="remove" onClick={onRemove} title="Usuń wykres">
            ✕
          </button>
        )}
      </div>
      <div className="legend">
        {series.map((s) => (
          <button
            key={s.device}
            className={panel.hidden.includes(s.device) ? "legend-item off" : "legend-item"}
            onClick={() => toggle(s.device)}
          >
            <span className="swatch" style={{ background: s.color, height: s.device.startsWith("fusion-") ? 4 : 2 }} />
            {s.device.startsWith("fusion-")
              ? `fuzja (${s.device})`
              : s.device.startsWith("srednia-")
                ? "średnia ważona (porównanie)"
                : s.device}
          </button>
        ))}
        {gapCount > 0 && (
          <span className="legend-item static">
            <span className="swatch dashed" /> interpolacja przerwy
          </span>
        )}
        {single && (
          <span className="legend-item static">
            <span className="swatch band" style={{ background: single.color }} /> min–max
          </span>
        )}
        {marks.length > 0 && (
          <span className="legend-item static">
            <span className="swatch band anomaly" /> anomalia (w kolorze czujnika)
          </span>
        )}
        {future.length > 0 &&
          (["naive", "linear", "holt"] as const).map((m) => (
            <span key={m} className="legend-item static">
              <span className="swatch dashed" style={{ borderColor: METHOD_COLORS[m] }} /> prognoza: {METHOD_LABELS[m]}
            </span>
          ))}
      </div>
      <div className="chart">
        <ResponsiveContainer width="100%" height={280}>
          <ComposedChart margin={{ top: 10, right: 20, bottom: 10, left: 10 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--grid)" />
            <XAxis
              dataKey="t"
              type="number"
              domain={[xStart, xEnd]}
              ticks={timeTicks(xStart, xEnd)}
              allowDataOverflow
              tickFormatter={(t: number) => formatTick(t, range.hours)}
              stroke="var(--muted)"
            />
            <YAxis
              domain={isBool ? [0, 1] : isVentState ? [0, 3] : ["auto", "auto"]}
              ticks={isVentState ? [0, 1, 2, 3] : isBool ? [0, 0.25, 0.5, 0.75, 1] : undefined}
              tickFormatter={
                isVentState
                  ? (v: number) => VENTILATION_STATES[v] ?? String(v)
                  : isBool
                    ? // raw: 0/1, agregaty: udział czasu w „tak”
                      (v: number) => (range.bucket === "raw" ? (v === 1 ? "tak" : v === 0 ? "nie" : "") : `${Math.round(v * 100)}%`)
                    : undefined
              }
              stroke="var(--muted)"
              unit={group?.unit ? ` ${unitLabel(group.unit)}` : ""}
              width={80}
            />
            <Tooltip
              content={({ active, label: t }) => {
                if (!active || typeof t !== "number") return null;
                // każda seria ma własne znaczniki czasu
                const rows = visible.map((s) => ({
                  name: s.device.startsWith("fusion-") ? "fuzja" : s.device,
                  color: s.color,
                  value: valueAt(s.points, t, s.reach, isBool),
                }));
                const f = future.length && t >= (future[0].t as number)
                  ? future.reduce((a, b) => (Math.abs((b.t as number) - t) < Math.abs((a.t as number) - t) ? b : a))
                  : null;
                if (f)
                  for (const m of ["naive", "linear", "holt"] as const)
                    rows.push({ name: `prognoza: ${METHOD_LABELS[m]}`, color: METHOD_COLORS[m], value: (f[`f_${m}`] as number) ?? null });
                const shown = rows.filter((r) => r.value !== null);
                if (!shown.length) return null;
                return (
                  <div className="chart-tip">
                    <div className="muted">{formatTime(new Date(t).toISOString())}</div>
                    {shown.map((r) => (
                      <div key={r.name} style={{ color: r.color }}>
                        {r.name}:{" "}
                        {isBool && range.bucket !== "raw"
                          ? `tak przez ${Math.round(r.value! * 100)}% czasu`
                          : isBool
                          ? r.value ? "tak" : "nie"
                          : isVentState && range.bucket === "raw"
                            ? (VENTILATION_STATES[r.value!] ?? r.value)
                            : r.value!.toFixed(2)}
                      </div>
                    ))}
                  </div>
                );
              }}
            />
            {/* anomalie przed seriami, żeby linie były na wierzchu */}
            {marks.map((m, i) =>
              m.x2 > m.x1 ? (
                <ReferenceArea key={`a${i}`} x1={m.x1} x2={m.x2} fill={m.color} fillOpacity={0.12} stroke="none" />
              ) : (
                <ReferenceLine key={`a${i}`} x={m.x1} stroke={m.color} strokeOpacity={0.35} strokeWidth={4} />
              ),
            )}
            {single && (
              <Area data={single.points} dataKey="band" name="min–max" stroke="none" fill={single.color}
                fillOpacity={0.15} connectNulls isAnimationActive={false} legendType="none" tooltipType="none" />
            )}
            {visible.map((s) => (
              <Line key={`gap-${s.device}`} data={s.gaps} dataKey="value" name={`${s.device} (interpolacja)`}
                stroke={s.color} strokeOpacity={0.6} strokeDasharray="4 4" strokeWidth={1.5} dot={false}
                connectNulls={false} type="linear" isAnimationActive={false} tooltipType="none" />
            ))}
            {visible.map((s) => (
              <Line key={s.device} data={s.line} dataKey="value" name={s.device.startsWith("fusion-") ? "fuzja" : s.device}
                stroke={s.color} strokeWidth={s.device.startsWith("fusion-") ? 3 : 1.5} dot={false}
                connectNulls={false} type={isBool ? "stepAfter" : "monotone"} isAnimationActive={false} />
            ))}
            {future.length > 0 && (
              <Area data={future} dataKey="f_band" name="Holt: przedział 95%" stroke="none" fill={METHOD_COLORS.holt}
                fillOpacity={0.12} connectNulls isAnimationActive={false} />
            )}
            {future.length > 0 &&
              (["naive", "linear", "holt"] as const).map((m) => (
                <Line key={m} data={future} dataKey={`f_${m}`} name={`prognoza: ${METHOD_LABELS[m]}`} stroke={METHOD_COLORS[m]}
                  strokeDasharray="6 4" strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />
              ))}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div className="panel-foot">
        {forecastable && (
          <details className="forecast">
            <summary>Prognoza fuzji i jej trafność</summary>
            <p className="muted">
              {range.hours <= 6
                ? "Linie przerywane po prawej: prognoza na 15, 30 i 60 min."
                : "Prognoza jest rysowana dla zakresów 1 h i 6 h."}{" "}
              Tabela: błędy prognoz z ostatnich 7 dni porównanych z rzeczywistą wartością fuzji.
            </p>
            <AccuracyTable rows={accuracy ?? []} />
          </details>
        )}
      </div>
    </div>
  );
}
