import { useState } from "react";
import Adapters from "./Adapters";
import Anomalies from "./Anomalies";
import Chart, { type Selection } from "./Chart";
import Control from "./Control";
import Dashboard from "./Dashboard";
import Events from "./Events";
import Rejected from "./Rejected";

const TABS = [
  { key: "dashboard", label: "Pulpit" },
  { key: "chart", label: "Wykresy" },
  { key: "control", label: "Sterowanie" },
  { key: "events", label: "Zdarzenia" },
  { key: "anomalies", label: "Anomalie" },
  { key: "rejected", label: "Odrzucone" },
  { key: "adapters", label: "Adaptery" },
] as const;

type Tab = (typeof TABS)[number]["key"];

export default function App() {
  const [tab, setTab] = useState<Tab>("dashboard");
  const [selection, setSelection] = useState<Selection | null>(null);

  return (
    <div className="app">
      <header className="top">
        <h1>Platforma IoT</h1>
        <nav>
          {TABS.map((t) => (
            <button key={t.key} className={t.key === tab ? "active" : ""} onClick={() => setTab(t.key)}>
              {t.label}
            </button>
          ))}
        </nav>
      </header>
      <main>
        {tab === "dashboard" && (
          <Dashboard
            onSelect={(device, quantity) => {
              setSelection({ device, quantity });
              setTab("chart");
            }}
          />
        )}
        {tab === "chart" && <Chart selection={selection} />}
        {tab === "control" && <Control />}
        {tab === "events" && <Events />}
        {tab === "anomalies" && (
          <Anomalies
            onSelect={(device, quantity) => {
              setSelection({ device, quantity });
              setTab("chart");
            }}
          />
        )}
        {tab === "rejected" && <Rejected />}
        {tab === "adapters" && <Adapters />}
      </main>
    </div>
  );
}
