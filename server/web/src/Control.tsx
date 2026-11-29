import { useState } from "react";
import { api, type ActuatorState, type Command, type ControlRule } from "./api";
import { ACTUATOR_DESCRIPTIONS, ACTUATOR_LABELS, COMMAND_STATUS, MODE_LABELS, RULE_LABELS, formatAge, formatTime } from "./format";
import { usePolling } from "./usePolling";

// zakładka Sterowanie: polecenia i potwierdzenia

const actuatorName = (a: string) => ACTUATOR_LABELS[a] ?? a;
const ruleName = (r: string | null) => (r ? (RULE_LABELS[r] ?? r) : "ręcznie");
const actionName = (a: string) => (a === "on" ? "WŁĄCZ" : "WYŁĄCZ");

function latency(c: Command): string | null {
  if (!c.ack_ts) return null;
  const ms = Date.parse(c.ack_ts) - Date.parse(c.sent_ts ?? c.ts);
  return ms < 1000 ? `${Math.max(0, ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

function statusDot(c: Command) {
  const cls = c.status === "acked" ? "ok" : c.status === "failed" || c.status === "expired" ? "bad" : "wait";
  return <span className={`dot ${cls}`} title={COMMAND_STATUS[c.status]} />;
}

function payloadOf(c: Command) {
  return JSON.stringify({ id: c.id, action: c.action });
}

function DeviceCard({ a, onCommand }: { a: ActuatorState; onCommand: (on: boolean) => Promise<unknown> }) {
  const c = a.last_command;
  // blokada do zapisu (podwójne kliknięcie)
  const [busy, setBusy] = useState(false);
  const send = (on: boolean) => {
    setBusy(true);
    onCommand(on).finally(() => setBusy(false));
  };
  return (
    <div className={`card device ${a.on ? "on" : ""}`}>
      <header>
        <h3>
          {actuatorName(a.actuator)} <span className="muted">· {a.location}</span>
        </h3>
        <span className={`state ${a.on === null ? "unknown" : a.on ? "on" : "off"}`}>
          {a.on === null ? "brak danych" : a.on ? "WŁĄCZONY" : "WYŁĄCZONY"}
        </span>
      </header>
      {ACTUATOR_DESCRIPTIONS[a.actuator] && <p className="muted desc">{ACTUATOR_DESCRIPTIONS[a.actuator]}</p>}
      {a.since && (
        <p className="muted" title={formatTime(a.since)}>
          stan od {formatAge(a.since)}
        </p>
      )}
      {c ? (
        <div className="message">
          <div className="muted">Ostatni odebrany komunikat · {formatTime(c.ts)}</div>
          <div className="mono">iot/cmd/v1/{c.location}/{c.actuator}</div>
          <div className="mono">{payloadOf(c)}</div>
          <div>
            <strong>{actionName(c.action)}</strong> · {ruleName(c.rule)}
            {c.mode && <span className="muted"> ({MODE_LABELS[c.mode] ?? c.mode})</span>}
          </div>
          {c.reason && <div className="muted">powód: {c.reason}</div>}
          <div>
            {statusDot(c)} {COMMAND_STATUS[c.status] ?? c.status}
            {latency(c) && <span className="muted"> · odpowiedź po {latency(c)}</span>}
            {c.error && <span className="error"> · {c.error}</span>}
          </div>
        </div>
      ) : (
        <p className="muted">Urządzenie nie dostało jeszcze żadnego polecenia.</p>
      )}
      {a.manual_hold_until && (
        <p className="muted">Sterowanie ręczne: reguły wstrzymane do {formatTime(a.manual_hold_until)}</p>
      )}
      <div className="buttons">
        <button disabled={busy} onClick={() => send(true)}>Włącz</button>
        <button disabled={busy} onClick={() => send(false)}>Wyłącz</button>
      </div>
    </div>
  );
}

function RuleRow({ r, onSave }: { r: ControlRule; onSave: (enabled: boolean, mode: string | null) => void }) {
  return (
    <div className="settings-row">
      <label className="check">
        <input type="checkbox" checked={r.enabled} onChange={(e) => onSave(e.target.checked, r.mode)} />
        {ruleName(r.rule)}
      </label>
      {r.modes.length > 0 && (
        <span className="segmented">
          {r.modes.map((m) => (
            <button key={m} className={m === r.mode ? "active" : ""} onClick={() => onSave(r.enabled, m)}>
              {MODE_LABELS[m] ?? m}
            </button>
          ))}
        </span>
      )}
    </div>
  );
}

export default function Control() {
  const [tick, setTick] = useState(0);
  const [failure, setFailure] = useState<string | null>(null);
  const control = usePolling(api.control, 5000, [tick]);
  const history = usePolling(() => api.commands(100), 5000, [tick]);
  const refresh = () => setTick((t) => t + 1);
  const run = (p: Promise<unknown>) =>
    p.then(() => (setFailure(null), refresh())).catch((e: Error) => setFailure(e.message));

  const advice = (control.data?.advice ?? []).filter((a) => a.active);
  const actuators = control.data?.actuators ?? [];

  return (
    <section className="control">
      {(control.error || history.error || failure) && <p className="error">{control.error || history.error || failure}</p>}
      <h2>Urządzenia (symulacja)</h2>
      <p className="muted">
        Elementy wykonawcze nie są podłączone. Symulator subskrybuje polecenia z MQTT tak jak prawdziwy adapter, „wykonuje” je
        i odsyła potwierdzenie.
      </p>
      {actuators.length ? (
        <div className="grid">
          {actuators.map((a) => (
            <DeviceCard
              key={`${a.location}|${a.actuator}`}
              a={a}
              onCommand={(on) => run(api.sendCommand(a.location, a.actuator, on ? "on" : "off"))}
            />
          ))}
        </div>
      ) : (
        <p className="muted">Brak pomieszczeń z fuzją: reguły nie mają jeszcze danych.</p>
      )}

      <div className="control-cols">
        <div className="card">
          <h3>Reguły</h3>
          <div className="settings">
            {(control.data?.rules ?? []).map((r) => (
              <RuleRow key={r.rule} r={r} onSave={(enabled, mode) => run(api.saveRule(r.rule, enabled, mode))} />
            ))}
          </div>
          <p className="muted">
            Drugi tryb wentylacji liczony jest w cieniu (zapisany, niewysyłany), żeby porównać oba na tych samych danych.
          </p>
        </div>
        <div className="card">
          <h3>Zalecenia</h3>
          {advice.length ? (
            <ul className="advice">
              {advice.map((a) => (
                <li key={`${a.location}|${a.rule}`}>
                  <strong>{a.location}</strong>: {a.reason ?? ruleName(a.rule)}{" "}
                  <span className="muted" title={formatTime(a.ts)}>
                    ({formatAge(a.ts)})
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">Brak zaleceń.</p>
          )}
        </div>
      </div>

      <h2>Historia komunikatów</h2>
      <table className="list">
        <thead>
          <tr>
            <th>Czas</th>
            <th>Urządzenie</th>
            <th>Polecenie</th>
            <th>Źródło</th>
            <th>Powód</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {(history.data ?? []).map((c) => (
            <tr key={c.id} className={c.status === "shadow" ? "shadow" : ""}>
              <td title={formatTime(c.ts)}>{formatAge(c.ts)}</td>
              <td>
                {actuatorName(c.actuator)} <span className="muted">· {c.location}</span>
              </td>
              <td>
                <strong>{actionName(c.action)}</strong>
              </td>
              <td>
                {c.source === "manual" ? "ręcznie" : ruleName(c.rule)}
                {c.mode && <span className="muted"> ({MODE_LABELS[c.mode] ?? c.mode})</span>}
              </td>
              <td className="wrap">{c.reason}</td>
              <td>
                {c.status !== "shadow" && statusDot(c)} {COMMAND_STATUS[c.status] ?? c.status}
                {latency(c) && <span className="muted"> · {latency(c)}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
