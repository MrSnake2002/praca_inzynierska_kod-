import type { BucketPoint, RawPoint } from "./api";

// raw: value, agregaty: + min/max
export interface ChartPoint {
  t: number;
  value?: number | null;
  band?: [number, number];
}

export function toChartPoints(points: (RawPoint | BucketPoint)[]): ChartPoint[] {
  return points.flatMap((p): ChartPoint[] => {
    const t = new Date(p.ts).getTime();
    if ("avg" in p) return [{ t, value: p.avg, band: [p.min, p.max] }];
    if (typeof p.value === "number") return [{ t, value: p.value }];
    if (typeof p.value === "boolean") return [{ t, value: p.value ? 1 : 0 }];
    return [];
  });
}

// długa przerwa: 5 x mediana odstępu, min. minMs
export function gapThreshold(points: ChartPoint[], minMs: number): number {
  const dts = points.slice(1).map((p, i) => p.t - points[i].t).filter((d) => d > 0).sort((a, b) => a - b);
  if (!dts.length) return minMs;
  return Math.max(minMs, 5 * dts[Math.floor(dts.length / 2)]);
}

// linia z null w przerwach + odcinki interpolacji
export function splitGaps(points: ChartPoint[], minGapMs: number) {
  const threshold = gapThreshold(points, minGapMs);
  const line: ChartPoint[] = [];
  const gaps: ChartPoint[] = [];
  let count = 0;
  points.forEach((p, i) => {
    const prev = points[i - 1];
    if (prev && p.t - prev.t > threshold && prev.value != null && p.value != null) {
      const mid = (prev.t + p.t) / 2;
      line.push({ t: mid, value: null });
      gaps.push({ t: prev.t, value: prev.value }, { t: p.t, value: p.value }, { t: p.t + 1, value: null });
      count += 1;
    }
    line.push(p);
  });
  return { line, gaps, count };
}

// paleta czujników, fuzja w kolorze akcentu
// zmienne CSS (jasny/ciemny)
const PALETTE = Array.from({ length: 8 }, (_, i) => `var(--s${i + 1})`);

export function seriesColor(device: string, index: number): string {
  return device.startsWith("fusion-") ? "var(--accent)" : PALETTE[index % PALETTE.length];
}

// dokładamy punkt „teraz”, żeby schodek sięgał krawędzi
export function holdLastState(points: ChartPoint[], now: number): ChartPoint[] {
  const last = points[points.length - 1];
  return last && last.t < now ? [...points, { t: now, value: last.value }] : points;
}

// unikalne id (zapisany układ może mieć duplikaty)
export function withUniqueIds<T extends { id: number }>(items: T[]): T[] {
  return items.map((item, i) => ({ ...item, id: i + 1 }));
}

// okrągłe chwile, ok. count etykiet
const STEPS_MIN = [1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880, 10080];

export function timeTicks(start: number, end: number, count = 6): number[] {
  if (!(end > start)) return [];
  const step = (STEPS_MIN.find((m) => (end - start) / (m * 60e3) <= count) ?? STEPS_MIN[STEPS_MIN.length - 1]) * 60e3;
  // czas lokalny, nie UTC
  const offset = new Date(start).getTimezoneOffset() * 60e3;
  const ticks: number[] = [];
  for (let t = Math.ceil((start - offset) / step) * step + offset; t <= end; t += step) ticks.push(t);
  return ticks;
}

// pomiar: najbliższy punkt <= maxDistMs; stan: ostatnia zmiana przed t
export function valueAt(points: ChartPoint[], t: number, maxDistMs: number, step = false): number | null {
  let lo = 0;
  let hi = points.length - 1;
  if (hi < 0) return null;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (points[mid].t <= t) lo = mid;
    else hi = mid - 1;
  }
  // lo: ostatni punkt z t <= chwila (albo 0, gdy wszystkie są później)
  if (step) return points[lo].t <= t ? (points[lo].value ?? null) : null;
  const candidates = [points[lo], points[lo + 1]].filter((p) => p && p.value != null && Math.abs(p.t - t) <= maxDistMs);
  if (!candidates.length) return null;
  return candidates.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a)).value ?? null;
}
