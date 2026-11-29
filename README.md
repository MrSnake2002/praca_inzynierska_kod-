# Platforma IoT: Raspberry Pi + Arduino

Platforma do gromadzenia, wizualizacji, przetwarzania i analizy danych z czujników IoT w pomieszczeniu.
Dane z czujników przewodowych (GPIO, 1-Wire, IIO, Arduino przez USB) i bezprzewodowych (Zigbee) są
sprowadzane do jednego rekordu kanonicznego, przesyłane przez MQTT, zapisywane w bazie szeregów czasowych
i przetwarzane: fuzja czujników, wykrywanie anomalii, prognozy krótkoterminowe i reguły sterowania.

## Architektura

```text
 Raspberry Pi (warstwa brzegowa)                   Serwer (Docker Compose)
 ┌───────────────────────────────┐                 ┌────────────────────────────────────────────────┐
 │ czujniki GPIO / IIO / 1-Wire  │                 │ ingest ──────► db (TimescaleDB) ◄── analytics  │
 │ Arduino (USB)  ──► iot-edge@* │                 │   ▲  │ polecenia        ▲                       │
 │ Zigbee2MQTT    ──►            │  MQTT (QoS 1)   │   │  ▼                  │                       │
 │ Mosquitto (broker) ◄──────────┼─────────────────┼───┘ actuator-sim      api :8000 ◄── web :8080  │
 │  kolejka trwałej sesji        │                 │                                                │
 └───────────────────────────────┘                 └────────────────────────────────────────────────┘
```

1. **Warstwa brzegowa** (`edge/`). Każdy czujnik jest opisany wpisem w rejestrze urządzeń
   (`edge/config/devices.yaml`). Uniwersalne źródła (`file`, `gpio`, `serial`, `mqtt`, `command`) czytają
   surowe dane, przeliczają je według rejestru na rekordy kanoniczne i publikują je do lokalnego brokera
   Mosquitto. Dodanie czujnika wymaga tylko nowego wpisu, bez zmian w kodzie.
2. **Transport**. Serwer łączy się z brokerem na RPi przez trwałą sesję MQTT 5 (QoS 1). Gdy serwer jest
   niedostępny, broker przechowuje wiadomości w kolejce i dosyła je po ponownym połączeniu.
3. **Warstwa serwerowa** (`server/`):
   - `ingest` waliduje rekordy (JSON Schema) i zapisuje je w TimescaleDB,
   - `analytics` co minutę wykrywa anomalie, liczy fuzję (filtr Kalmana, fuzja obecności, potrzeba
     wietrzenia), prognozy i reguły sterowania,
   - `api` udostępnia dane przez REST API, a `web` to aplikacja webowa,
   - `actuator-sim` symuluje elementy wykonawcze (wentylator, alarm okna).

Wspólny format danych opisuje `schemas/measurement.schema.json` (rekord wzorowany na SenML, RFC 8428).

## Struktura repozytorium

| Katalog | Zawartość |
| --- | --- |
| `edge/iot_edge/` | kod warstwy brzegowej: rejestr, źródła danych, rekord kanoniczny, klient MQTT |
| `edge/config/` | rejestr urządzeń, przykładowa konfiguracja, konfiguracja kolejki Mosquitto |
| `edge/arduino/` | szkic Arduino (CO₂ SEN0159, czujnik deszczu YL-83) |
| `edge/systemd/` | szablon usługi `iot-edge@<źródło>` |
| `edge/tools/` | narzędzia pomiarowe (zużycie zasobów RPi, synchronizacja zegara) |
| `server/ingest/` | usługa zapisu do bazy, wysyłka poleceń, symulator elementów wykonawczych |
| `server/analytics/` | fuzja, anomalie, prognozy, sterowanie, skrypty oceny offline (T7–T9, T11) |
| `server/api/` | REST API (FastAPI) |
| `server/web/` | aplikacja webowa (React + Vite + TypeScript) |
| `server/evaluation/` | raport pomiarowy (CSV, wykresy PNG, podsumowanie) |
| `server/db/init/` | schemat bazy |
| `schemas/` | JSON Schema rekordu kanonicznego |
| `docs/` | dokumentacja wdrożenia, aplikacji i testów |

## Technologie

Python 3.11+ (paho-mqtt, pyserial, gpiozero, FastAPI, psycopg), Mosquitto, Zigbee2MQTT,
TimescaleDB (PostgreSQL 16), Docker Compose, React + TypeScript (Vite, Recharts), nginx, Arduino (C++).

## Uruchomienie

Wymagania: Raspberry Pi z Raspberry Pi OS (64-bit), na którym działa Mosquitto (i opcjonalnie Zigbee2MQTT),
oraz komputer z Dockerem i Docker Compose. Oba urządzenia w jednej sieci lokalnej, z synchronizacją czasu (NTP).

### 1. Raspberry Pi

```bash
sudo apt install -y git python3-venv python3-gpiozero python3-lgpio python3-yaml mosquitto mosquitto-clients
git clone https://github.com/MrSnake2002/IoT_RasberyArduino_pro.git ~/iot
cd ~/iot/edge
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
cp config/edge.env.example config/edge.env      # dane logowania do brokera, lokalizacja
chmod 600 config/edge.env
.venv/bin/python -m iot_edge.registry           # sprawdzenie rejestru urządzeń
```

Uruchomienie źródeł jako usług systemd (szablon zakłada katalog `/home/<użytkownik>/iot`; ścieżki i użytkownika
ustawia się w `edge/systemd/iot-edge@.service`):

```bash
sudo cp systemd/iot-edge@.service /etc/systemd/system/
sudo cp config/mosquitto-kolejka.conf /etc/mosquitto/conf.d/ && sudo systemctl restart mosquitto
sudo systemctl daemon-reload
sudo systemctl enable --now iot-edge@file iot-edge@gpio iot-edge@serial iot-edge@mqtt
```

Szczegóły: [edge/README.md](edge/README.md), [docs/rpi.md](docs/rpi.md).

### 2. Arduino

Szkic `edge/arduino/iot_a1/iot_a1.ino` wgrywa się z Arduino IDE (płytka Arduino Mega 2560), a płytkę
podłącza do RPi przez USB. Źródło `serial` znajduje ją pod `/dev/serial/by-id/*Arduino*`.

### 3. Serwer

```bash
git clone https://github.com/MrSnake2002/IoT_RasberyArduino_pro.git
cd IoT_RasberyArduino_pro/server
cp .env.example .env      # hasło bazy, adres RPi, dane logowania do brokera
docker compose up -d --build
docker compose logs -f ingest
```

Po starcie:

- aplikacja webowa: <http://localhost:8080>,
- REST API z dokumentacją: <http://localhost:8000/docs>,
- baza: `localhost:5432`, baza i użytkownik `iot`.

Szczegóły: [server/README.md](server/README.md), [docs/serwer.md](docs/serwer.md).

## Testy

```bash
cd edge && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest
cd server/<usługa> && pip install -r requirements-dev.txt && python -m pytest   # ingest, api, analytics, evaluation
cd server/web && npm install && npm test
```

Testy korzystające z bazy uruchamiają się po ustawieniu `TEST_DATABASE_URL` i czyszczą tabele,
więc wymagają osobnej bazy testowej.

## Dokumentacja

- [Warstwa brzegowa](edge/README.md): rejestr urządzeń, źródła danych, tematy MQTT, synchronizacja czasu
- [Warstwa serwerowa](server/README.md): usługi, algorytmy fuzji, anomalii, predykcji i sterowania, raport
- [Wdrożenie na Raspberry Pi](docs/rpi.md): podłączenie czujników, usługi, kalibracja CO₂, diagnostyka
- [Serwer w praktyce](docs/serwer.md): konfiguracja, aktualizacja, baza, kopia zapasowa, diagnostyka
- [Aplikacja webowa](docs/aplikacja.md): widoki i ich działanie
- [Testy T1–T11](docs/testy.md): procedury testów i narzędzia pomiarowe
