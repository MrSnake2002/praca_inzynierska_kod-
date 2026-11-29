# Serwer: wdrożenie i eksploatacja

Warstwa serwerowa działa na laptopie z Windows w Docker Desktop (Docker Compose, `server/docker-compose.yml`).
Usługi i algorytmy opisuje [`server/README.md`](../server/README.md); ten dokument opisuje konfigurację wdrożenia,
aktualizację, bazę danych, kopię zapasową i diagnostykę.

## Architektura wdrożenia

```text
 Raspberry Pi                                     Laptop (Docker Compose, katalog server/)
 ┌──────────────────────────┐                     ┌───────────────────────────────────────────────┐
 │ czujniki → iot-edge@*    │                     │ ingest ──────► db (TimescaleDB) ◄── analytics │
 │ Zigbee2MQTT              │  MQTT 1883 (QoS 1)  │   ▲  │ polecenia        ▲                      │
 │ Mosquitto (broker) ◄─────┼─────────────────────┼───┘  ▼                  │                      │
 │  kolejka dla serwera     │                     │ actuator-sim           api :8000 ◄── web :8080  │
 └──────────────────────────┘                     └───────────────────────────────────────────────┘
```

Broker Mosquitto działa na RPi (`192.168.0.181:1883`), a serwer łączy się z nim jako użytkownik `laptop`.
Gdy laptop jest wyłączony, broker przechowuje wiadomości w kolejce trwałej sesji (do 100 000, ok. 2 doby)
i oddaje je po ponownym połączeniu `ingest`.

## Usługi

| Usługa | Obraz / kod | Port | Rola |
| --- | --- | --- | --- |
| `db` | `timescale/timescaledb:2.17.2-pg16` | 5432 | PostgreSQL 16 + TimescaleDB, wolumen `db-data` |
| `ingest` | `server/ingest` | – | odbiór i zapis pomiarów, wysyłka poleceń sterowania |
| `actuator-sim` | `server/ingest` (`python -m ingest.actuator_sim`) | – | symulowany wentylator i alarm okna |
| `analytics` | `server/analytics` | – | anomalie, fuzja, reguły sterowania, prognozy |
| `api` | `server/api` (FastAPI) | 8000 | REST API, dokumentacja `/docs` |
| `web` | `server/web` (React + Vite, nginx) | 8080 | aplikacja webowa ([opis](aplikacja.md)) |
| `report`, `ocena` | `server/evaluation`, `server/analytics` | – | raport i testy offline, uruchamiane ręcznie (profil `narzedzia`) |

Usługi stałe mają `restart: unless-stopped`, więc startują same po restarcie Dockera lub laptopa.

## Uruchomienie (PowerShell)

```powershell
git clone https://github.com/MrSnake2002/IoT_RasberyArduino_pro.git
cd IoT_RasberyArduino_pro\server
copy .env.example .env
notepad .env
docker compose up -d --build
docker compose ps
docker compose logs -f ingest      # „Połączono z brokerem” i „Połączono z bazą”; Ctrl+C kończy podgląd
```

## Konfiguracja

Plik `server/.env` (poza repozytorium):

| Zmienna | Znaczenie |
| --- | --- |
| `POSTGRES_PASSWORD` | hasło bazy, ustalane przy pierwszym starcie (późniejsza zmiana wymaga zmiany w bazie) |
| `MQTT_HOST` | adres RPi: `192.168.0.181` (Wi-Fi) albo `192.168.0.180` (kabel) |
| `MQTT_PORT` | `1883` |
| `MQTT_USER` / `MQTT_PASSWORD` | użytkownik `laptop` na brokerze RPi i jego hasło |

Parametry usługi `analytics` (sekcja `environment` w `docker-compose.yml`):

| Zmienna | Domyślnie | Znaczenie |
| --- | --- | --- |
| `ANALYTICS_PERIOD_S` | `60` | okres cyklu analityki [s] |
| `FORECAST_EVERY_MIN` | `5` | okres prognoz [min] |
| `FUSION_EXCLUDE` | `battery,link_quality,target_distance,co2_voltage` | wielkości pomijane w fuzji |
| `PRESENCE_EVENT_WINDOW_MIN` | `2` | okno zdarzeń (drzwi, okno, światło) w fuzji obecności |
| `ANOMALY_FILTER_METHODS` | `range,spike,zscore,stuck,drift,consistency` | anomalie wykluczające odczyt z fuzji i prognoz; pusta = bez filtra |

Użytkownik `laptop` musi mieć w ACL brokera prawo odczytu `iot/v1/#` i `iot/ack/#` oraz publikacji
na `iot/cmd/#` i `iot/ack/#` (to drugie dla `actuator-sim`).

## Aktualizacja

```powershell
git pull
cd server
docker compose up -d --build       # przebudowuje zmienione usługi, dane w bazie zostają
docker compose ps
```

Nowe tabele analityka tworzy przy starcie (`CREATE TABLE IF NOT EXISTS`); skrypty z `server/db/init/`
wykonują się tylko przy pierwszym utworzeniu bazy. Po aktualizacji aplikacji webowej przeglądarka może
wymagać odświeżenia z pominięciem pamięci podręcznej (Ctrl+F5).

## Obsługa usług

Polecenia w katalogu `server/`:

```powershell
docker compose ps                          # stan usług
docker compose logs --tail 50 analytics    # ostatnie wpisy usługi
docker compose logs -f ingest              # logi na żywo
docker compose restart analytics           # restart jednej usługi
docker compose stop                        # zatrzymanie (dane zostają)
docker compose start
docker compose down                        # usunięcie kontenerów (wolumen db-data zostaje)
```

`docker compose down -v` usuwa także wolumen `db-data`, czyli całą bazę pomiarów.

Sprawdzenie działania:

```powershell
irm http://localhost:8000/health                       # {"status": "ok"}
irm "http://localhost:8000/api/latest" | Select-Object -First 5
irm http://localhost:8000/api/adapters                 # online/offline adapterów na RPi
```

## Baza danych

```powershell
docker compose exec db psql -U iot -d iot
```

Dostęp z zewnętrznego klienta (np. DBeaver): `localhost:5432`, baza `iot`, użytkownik `iot`, hasło z `.env`.

| Tabela | Zawartość | Tworzona przez |
| --- | --- | --- |
| `measurements` | wszystkie pomiary (hypertable), także wyniki fuzji (`fusion-<lok>`, `srednia-<lok>`), stan elementów wykonawczych, zalecenia (`sterowanie-<lok>`) | `db/init/001_schema.sql` |
| `measurements_1m` | agregat ciągły: średnie minutowe (avg/min/max/n) | `001_schema.sql` |
| `rejected` | wiadomości odrzucone przez walidację, z opisem błędu | `001_schema.sql` |
| `adapter_status` | zmiany online/offline adapterów RPi | `001_schema.sql` |
| `anomalies` | epizody anomalii (początek, koniec, metoda, wynik, próg) | `002_anomalies.sql` / analytics |
| `fusion_state` | stan filtru Kalmana | analytics |
| `predictions` | prognozy (metoda, horyzont, przedział 95%, wartość rzeczywista) | analytics |
| `sensor_settings` | ustawienia czujników (udział w fuzji, wyłączone metody anomalii) | analytics / api |
| `commands` | polecenia sterowania i ich status (`pending`, `sent`, `acked`, `failed`, `shadow`, `expired`) | analytics / ingest / api |
| `control_rules` | włączenie i tryb reguł sterowania | analytics / ingest / api |

Przykładowe zapytania:

```sql
-- ostatnie pomiary
SELECT ts, device_id, quantity, value_num, value_bool, unit FROM measurements ORDER BY ts DESC LIMIT 20;

-- liczba pomiarów z każdego czujnika w ostatniej godzinie
SELECT device_id, quantity, count(*) FROM measurements
WHERE ts > now() - interval '1 hour' GROUP BY 1, 2 ORDER BY 1, 2;

-- wynik fuzji z flagami i wartościami wejściowymi
SELECT ts, value_num, uncertainty, quality_flags, raw FROM measurements
WHERE device_id = 'fusion-pokoj' AND quantity = 'temperature' ORDER BY ts DESC LIMIT 10;

-- ostatnie anomalie
SELECT ts, ts_end, device_id, quantity, method, score, threshold FROM anomalies ORDER BY ts DESC LIMIT 20;

-- historia poleceń
SELECT ts, actuator, action, source, rule, mode, status, reason FROM commands ORDER BY ts DESC LIMIT 20;

-- rozmiar bazy
SELECT pg_size_pretty(pg_database_size('iot'));
```

### Kopia zapasowa

Zrzut powstaje w kontenerze i jest kopiowany przez `docker compose cp`, bo przekierowanie `>` w PowerShell
uszkadza pliki binarne:

```powershell
docker compose exec db pg_dump -U iot -d iot -Fc -f /tmp/iot.dump
docker compose cp db:/tmp/iot.dump .\iot_$(Get-Date -Format yyyyMMdd).dump
```

Odtworzenie (po `docker compose up -d db`):

```powershell
docker compose cp .\iot_20261108.dump db:/tmp/iot.dump
docker compose exec db pg_restore -U iot -d iot --clean --if-exists /tmp/iot.dump
```

TimescaleDB zaleca wywołanie `SELECT timescaledb_pre_restore();` przed odtworzeniem
i `SELECT timescaledb_post_restore();` po nim.

## Diagnostyka

| Objaw | Przyczyna / sprawdzenie |
| --- | --- |
| Aplikacja: „Brak połączenia z API” | `docker compose ps` (czy `api` i `db` działają), `docker compose logs --tail 50 api` |
| Brak nowych danych | `docker compose logs --tail 50 ingest`: „Nie można połączyć się z brokerem” = RPi nieosiągalne albo zły `MQTT_HOST`; „Broker odrzucił połączenie” = błędne hasło |
| Dużo wpisów w zakładce Odrzucone | błąd w rekordach z RPi (np. niepoprawna jednostka w `devices.yaml`); treść i błąd widać po kliknięciu wiersza |
| Brak fuzji lub prognoz | `docker compose logs --tail 50 analytics`; prognoza wymaga ok. 30 min danych fuzji |
| Polecenia zostają `sent` bez potwierdzenia | `docker compose logs actuator-sim`; ACL brokera dla użytkownika `laptop` |
| Błąd portu 5432/8000/8080 przy starcie | port zajęty przez inny program (np. lokalny PostgreSQL); zmiana portu po lewej stronie w `ports:` |
| Brak danych po długim wyłączeniu laptopa | kolejka brokera ma limit 100 000 wiadomości (ok. 2 doby), starsze są tracone; raport: `przerwy.csv` |

Zegary laptopa i RPi muszą być synchronizowane (NTP), inaczej opóźnienia w raporcie są błędne:
`w32tm /query /status` na Windows, `timedatectl` na RPi.
