import { describe, expect, it } from "vitest";
import { toChartPoints } from "./Chart";
import { gapThreshold, holdLastState, splitGaps, timeTicks, valueAt, withUniqueIds } from "./series";
import { forecastPoints } from "./Forecast";
import { describeFlag, formatAge, formatDuration, formatQuantityValue, formatValue, prettyPayload, rejectionKind, unitLabel } from "./format";

describe("formatValue", () => {
  it("formatuje liczby z jednostką UCUM", () => {
    expect(formatValue(22.66, "Cel")).toBe("22.7 °C");
    expect(formatValue(412, "[ppb]")).toBe("412 ppb");
  });
  it("formatuje wartości logiczne i brak wartości", () => {
    expect(formatValue(true, null)).toBe("tak");
    expect(formatValue(false, null)).toBe("nie");
    expect(formatValue(null, "Cel")).toBe("—");
  });
  it("nie pokazuje jednostki bezwymiarowej UCUM", () => {
    expect(formatValue(183, "1")).toBe("183");
    expect(formatValue(2.6881, "V")).toBe("2.6881 V");
    expect(formatValue(0.857, null)).toBe("0.86");
    expect(formatValue(9, "%")).toBe("9 %");
  });
  it("zostawia nieznane jednostki bez zmian", () => {
    expect(unitLabel("dB")).toBe("dB");
  });
});

describe("formatAge", () => {
  const now = Date.parse("2026-11-02T12:00:00Z");
  it("podaje wiek w sekundach, minutach, godzinach i dniach", () => {
    expect(formatAge("2026-11-02T11:59:30Z", now)).toBe("30 s temu");
    expect(formatAge("2026-11-02T11:55:00Z", now)).toBe("5 min temu");
    expect(formatAge("2026-11-02T09:00:00Z", now)).toBe("3 h temu");
    expect(formatAge("2026-10-30T12:00:00Z", now)).toBe("3 dni temu");
  });
});

describe("toChartPoints", () => {
  it("zamienia surowe punkty, logiczne na 0/1 i pomija tekst", () => {
    const pts = toChartPoints([
      { ts: "2026-11-02T12:00:00Z", value: 21.5, quality: "good", flags: [], uncertainty: 0.5 },
      { ts: "2026-11-02T12:01:00Z", value: true, quality: "good", flags: [], uncertainty: null },
      { ts: "2026-11-02T12:02:00Z", value: "x", quality: "good", flags: [], uncertainty: null },
    ]);
    expect(pts.map((p) => p.value)).toEqual([21.5, 1]);
  });
  it("dla agregatów dodaje pasmo min–max", () => {
    const [p] = toChartPoints([{ ts: "2026-11-02T12:00:00Z", avg: 21, min: 20, max: 22, n: 12 }]);
    expect(p.band).toEqual([20, 22]);
  });
});

describe("epizody i flagi", () => {
  it("formatuje czas trwania epizodu", () => {
    expect(formatDuration("2026-11-02T12:00:00Z", "2026-11-02T12:00:00Z")).toBe("1 odczyt");
    expect(formatDuration("2026-11-02T12:00:00Z", "2026-11-02T12:00:40Z")).toBe("40 s");
    expect(formatDuration("2026-11-02T12:00:00Z", "2026-11-02T12:03:10Z")).toBe("3 min");
  });
  it("opisuje flagi fuzji", () => {
    expect(describeFlag("rejected:am2302-gpio5")).toBe("odrzucono: am2302-gpio5");
    expect(describeFlag("anomaly:dht22-gpio17")).toBe("pominięto (anomalia): dht22-gpio17");
    expect(describeFlag("assumed_sigma:mmwave_zym100")).toBe("przyjęta niepewność: mmwave_zym100");
    expect(describeFlag("inconsistent")).toBe("czujniki niezgodne");
  });
});

describe("forecastPoints", () => {
  it("zaczyna od ostatniej wartości i dodaje punkty horyzontów", () => {
    const made = "2026-11-02T12:00:00Z";
    const pts = forecastPoints(
      [
        { made_at: made, target_ts: "2026-11-02T12:15:00Z", horizon_min: 15, method: "holt", value: 21, lower: 20.5, upper: 21.5 },
        { made_at: made, target_ts: "2026-11-02T12:15:00Z", horizon_min: 15, method: "naive", value: 20, lower: 19.5, upper: 20.5 },
      ],
      20,
    );
    expect(pts).toHaveLength(2);
    expect(pts[1]).toMatchObject({ f_holt: 21, f_naive: 20, f_band: [20.5, 21.5] });
  });
});

describe("rejectionKind", () => {
  it("rozpoznaje rodzaj błędu walidacji", () => {
    expect(rejectionKind("to nie jest JSON: Expecting value")).toBe("niepoprawny JSON");
    expect(rejectionKind("temat iot/v1/a/b/c nie pasuje do rekordu (iot/v1/a/b/d)")).toBe("temat niezgodny z rekordem");
    expect(rejectionKind("value: 'x' is not of type 'number'")).toBe("niezgodny ze schematem");
  });
});

describe("prettyPayload", () => {
  it("formatuje JSON, a inny tekst zostawia", () => {
    expect(prettyPayload('{"a":1}')).toBe('{\n  "a": 1\n}');
    expect(prettyPayload("zle")).toBe("zle");
  });
});

describe("przerwy w danych", () => {
  const pts = (ts: number[]) => ts.map((t) => ({ t: t * 1000, value: t }));
  it("próg to 5 typowych odstępów, nie mniej niż minimum", () => {
    expect(gapThreshold(pts([0, 10, 20, 30, 1000]), 0)).toBe(50_000);
    expect(gapThreshold(pts([0, 10, 20]), 120_000)).toBe(120_000);
  });
  it("urywa linię w długiej przerwie i dodaje odcinek interpolacji", () => {
    const { line, gaps, count } = splitGaps(pts([0, 10, 20, 30, 40, 1000, 1010]), 0);
    expect(count).toBe(1);
    expect(line.map((p) => p.value)).toEqual([0, 10, 20, 30, 40, null, 1000, 1010]);
    expect(gaps.map((p) => p.value)).toEqual([40, 1000, null]);
  });
  it("bez przerw nie dodaje nic", () => {
    const { line, gaps } = splitGaps(pts([0, 10, 20, 30]), 0);
    expect(line).toHaveLength(4);
    expect(gaps).toHaveLength(0);
  });
});

describe("oś i wykresy", () => {
  it("podziałka osi czasu jest równa i mieści się w zakresie", () => {
    const start = Date.UTC(2026, 10, 5, 12, 3);
    const ticks = timeTicks(start, start + 3600_000);
    expect(ticks.length).toBeGreaterThanOrEqual(4);
    expect(ticks.length).toBeLessThanOrEqual(6);
    expect(new Set(ticks.slice(1).map((t, i) => t - ticks[i])).size).toBe(1);
    expect(ticks[0]).toBeGreaterThanOrEqual(start);
  });
  it("stan trwa do teraz", () => {
    expect(holdLastState([{ t: 0, value: 1 }], 100)).toEqual([{ t: 0, value: 1 }, { t: 100, value: 1 }]);
  });
  it("zdublowane id wykresów dostają nowe", () => {
    expect(withUniqueIds([{ id: 5 }, { id: 5 }]).map((p) => p.id)).toEqual([1, 2]);
  });
});

describe("formatQuantityValue", () => {
  it("pokazuje stan wietrzenia słownie", () => {
    expect(formatQuantityValue("ventilation_state", 1, null)).toBe("wietrz");
    expect(formatQuantityValue("ventilation_state", 3, null)).toBe("wietrzenie trwa");
    expect(formatQuantityValue("co2_minutes_to_limit", 12.3, "min")).toBe("12.3 min");
  });
});

describe("valueAt", () => {
  const pts = [{ t: 0, value: 1 }, { t: 100, value: 2 }, { t: 200, value: null }, { t: 300, value: 4 }];
  it("bierze najbliższy punkt tej serii", () => {
    expect(valueAt(pts, 40, 60)).toBe(1);
    expect(valueAt(pts, 60, 60)).toBe(2);
    expect(valueAt(pts, 290, 60)).toBe(4);
  });
  it("nie zgaduje w przerwie i poza zasięgiem", () => {
    expect(valueAt(pts, 180, 60)).toBeNull();
    expect(valueAt(pts, 1000, 60)).toBeNull();
    expect(valueAt([], 0, 60)).toBeNull();
  });
  it("stan obowiązuje do następnej zmiany", () => {
    expect(valueAt(pts, 150, 0, true)).toBe(2);
    expect(valueAt(pts, -5, 0, true)).toBeNull();
  });
});
