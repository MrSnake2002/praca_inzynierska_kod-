# Warstwa serwerowa

Warstwa serwerowa odbiera rekordy z brokera MQTT na Raspberry Pi, zapisuje je w bazie szeregów czasowych,
przetwarza (fuzja czujników, wykrywanie anomalii, predykcja, reguły sterowania) i udostępnia przez REST API
oraz aplikację webową. Wszystkie usługi działają w Docker Compose (`docker-compose.yml`).

| Usługa | Katalog | Rola |
| --- | --- | --- |
| `db` | obraz `timescale/timescaledb` | TimescaleDB (PostgreSQL 16): pomiary (hypertable `measurements`), agregat `measurements_1m`, wyniki analityki |
| `ingest` | `ingest/` | subskrypcja `iot/v1/#`, walidacja rekordów (JSON Schema), zapis do bazy; wysyłka poleceń i zapis potwierdzeń |
| `actuator-sim` | `ingest/` | symulator elementów wykonawczych (wentylator, alarm okna): odbiera polecenia z MQTT i je potwierdza |
| `analytics` | `analytics/` | co minutę: anomalie, fuzja, obecność, potrzeba wietrzenia, reguły sterowania; co 5 min prognozy |
| `api` | `api/` | REST API (FastAPI), port 8000, dokumentacja OpenAPI pod `/docs` |
| `web` | `web/` | aplikacja webowa (React + Vite + TypeScript) serwowana przez nginx, port 8080; `/api` przekazywane do `api` |
| `report` | `evaluation/` | raport pomiarowy (profil `narzedzia`, uruchamiany ręcznie) |
| `ocena` | `analytics/` | testy offline algorytmów na nagranych danych (profil `narzedzia`) |

Broker MQTT nie jest częścią Docker Compose: działa na Raspberry Pi, a adres i dane logowania podaje `.env`.

## Uruchomienie

Wymagania: Docker z Docker Compose, dostęp sieciowy do brokera Mosquitto na RPi.

```bash
cd server
cp .env.example .env
docker compose up -d --build
docker compose ps
docker compose logs -f ingest     # po starcie: „Połączono z brokerem” i „Połączono z bazą”
```

`.env`:

| Zmienna | Znaczenie |
| --- | --- |
| `POSTGRES_PASSWORD` | hasło bazy, ustalane przy pierwszym utworzeniu wolumenu |
| `MQTT_HOST`, `MQTT_PORT` | adres i port brokera na RPi |
| `MQTT_USER`, `MQTT_PASSWORD` | użytkownik brokera dla serwera |

Adresy po starcie:

- aplikacja webowa: <http://localhost:8080>,
- REST API: <http://localhost:8000>, dokumentacja <http://localhost:8000/docs>,
- baza: `localhost:5432`, baza i użytkownik `iot`.

Konfigurację, aktualizację, kopię zapasową i diagnostykę opisuje [`docs/serwer.md`](../docs/serwer.md).

## Odbiór danych (`ingest`)

`ingest` łączy się z brokerem w trwałej sesji MQTT 5 (`clean_start=False`, stały `client_id`, wygaśnięcie
sesji po 14 dniach). Potwierdzenie (PUBACK) wysyła dopiero po zapisie w bazie, więc awaria bazy nie gubi danych,
a gdy serwer jest wyłączony, broker na RPi przechowuje wiadomości QoS 1 i dostarcza je po ponownym połączeniu.

Walidacja sprawdza rekord ze schematem `schemas/measurement.schema.json` i zgodność tematu z treścią.
Rekordy niepoprawne trafiają do tabeli `rejected` z opisem błędu. Duplikaty, które QoS 1 może dostarczyć
ponownie, odrzuca unikalny indeks `(device_id, quantity, seq, ts)`. Wartość trafia do jednej z kolumn
`value_num`, `value_bool` albo `value_text` zależnie od typu. Każdy rekord ma trzy znaczniki czasu: `ts`
(pomiar), `ts_ingest` (utworzenie rekordu przez adapter) i `ts_db` (zapis w bazie).

## Analityka: fuzja czujników

Usługa `analytics` co minutę (`ANALYTICS_PERIOD_S`) zapisuje wyniki do `measurements` jako wirtualne
urządzenie `fusion-<lokalizacja>`, więc API i aplikacja pokazują je jak zwykły czujnik.

- **Wybór wielkości**: automatyczny. Fuzja obejmuje każdą wielkość liczbową (`kind: measurement`), którą
  w danej lokalizacji mierzą co najmniej dwa urządzenia z aktualnym odczytem. Temperatura i wilgotność są liczone
  zawsze, także z jednego czujnika (flaga `single_source`), bo korzysta z nich prognoza. Pomijane są parametry
  samych urządzeń: `FUSION_EXCLUDE` (domyślnie `battery,link_quality,target_distance,co2_voltage`). Łączone są
  tylko odczyty w tej samej (najczęstszej) jednostce. Nowy czujnik w rejestrze trafia do fuzji bez zmian w serwerze.
- **Czujniki bez niepewności**: gdy część czujników ma `uncertainty`, brakująca dostaje największą z pozostałych
  (flaga `assumed_sigma:<device_id>`). Gdy żaden nie ma, wynik to zwykła średnia, niepewność s/√n z rozrzutu,
  a przy ≥ 3 czujnikach odrzucany jest odstający o ponad 5·MAD od mediany (flaga `no_uncertainty`).
- **Filtr Kalmana z bramką χ²** (`analytics/kalman.py`): stan to prawdziwa wartość w pomieszczeniu, model procesu
  to błądzenie losowe z szumem q (temperatura 0,01 °C²/min, wilgotność 0,1 %²/min). Każdy odczyt każdego czujnika
  wchodzi po kolei według czasu pomiaru: predykcja P += q·Δt, korekta z wariancją r = σ_czujnika². Odczyt
  z ν²/S > 9 (3σ) jest odrzucany (flaga `rejected:<device_id>`); po 6 odrzuceniach z rzędu filtr startuje
  od nowa (`kalman_reset`), żeby nadążyć za gwałtowną, ale prawdziwą zmianą (np. otwarcie okna). Stan filtra
  jest przechowywany w tabeli `fusion_state`, więc przetrwa restart usługi.
- **Średnia ważona** (`analytics/fusion.py`, urządzenie `srednia-<lokalizacja>`, punkt odniesienia do porównania
  z filtrem Kalmana): średnia ważona odwrotnościami wariancji z czujników z odczytem nie starszym niż
  `FUSION_MAX_AGE_MIN` (10 min). Przy co najmniej trzech czujnikach odrzucany jest czujnik niezgodny
  z pozostałymi (|x_i − x̄_pozostałych| > 3·√(σ_i² + σ̄²)). Niezgodność liczona jest względem średniej bez badanego
  czujnika, żeby błędny czujnik o małej σ nie przyciągał wyniku. Przy dwóch niezgodnych czujnikach nie wiadomo,
  który jest błędny, więc oba zostają, a wynik dostaje flagę `inconsistent`. Niepewność wyniku: √(1/Σ 1/σ_i²).
- **Obecność** (`analytics/presence.py`): naiwny klasyfikator Bayesa w log-szansach,
  logit(P) = logit(P₀) + Σ ln LR_i. Dowody: radar mmWave `presence` (wykrywa też osobę nieruchomą), PIR
  `occupancy` (tylko ruch), zmiana stanu drzwi/okna w ostatnich `PRESENCE_EVENT_WINDOW_MIN` (2) minutach
  i skok natężenia światła (zmiana o ≥ 30 lx i ≥ 50% między odczytami odległymi o ≤ 10 min; brak skoku nie jest
  dowodem przeciw). Wynik: `presence_probability` [%] i `presence` (≥ 50%), w kolumnie `raw` wkład każdego
  czujnika (ln LR). Ilorazy wiarygodności są przyjęte z charakterystyki czujników
  (LR± = TPR/FPR, (1 − TPR)/(1 − FPR)); test T8 wyznacza je z danych.
- **Zamknięty pokój**: gdy drzwi (`door_closed`) są zamknięte dłużej niż 2 min, nikt nie może wejść ani wyjść.
  Jeśli po zamknięciu (z pominięciem pierwszych 2 min, gdy radar może jeszcze widzieć osobę wychodzącą) radar
  lub PIR kogoś wykrył, dochodzi dowód `sealed_occupied` (LR 30) i obecność się utrzymuje, nawet gdy czujniki
  chwilowo nic nie widzą. W przeciwnym razie `sealed_empty` (LR 0,05) tłumi pojedyncze fałszywe alarmy.
  Okno nie zamyka pokoju.
- **Potrzeba wietrzenia** (fuzja kooperacyjna, `analytics/ventilation.py`): CO₂, wilgotność i TVOC zamieniane są
  na wskaźniki 0–1 liniowo między progami (CO₂ 800–1400 ppm, wilgotność 60–75%, TVOC 500–1500 ppb); wynik V
  to największy z nich (`ventilation_need` [%]). Stan `ventilation_state`: 0 ok, 1 wietrz, 2 pilnie (V ≥ 1),
  3 wietrzenie trwa (okno otwarte). Gdy nikogo nie ma, stan jest o poziom niżej (flaga `empty_room`).
  Histereza: poziom spada dopiero 0,1 poniżej progu. Przy otwartym oknie flagi `ventilation_ineffective`
  (otwarte ≥ 10 min, a CO₂ nie spada) i `can_close` (CO₂ < 800 ppm i wilgotność < 60%). Predykcja
  `co2_minutes_to_limit` [min]: regresja liniowa CO₂ z 15 min, gdy rośnie > 2 ppm/min, wynik ≤ 120 min.
  Progi odpowiadają 1000 ppm Pettenkofera i kategoriom EN 16798-1.

## Analityka: wykrywanie anomalii

Detektory punktowe (`analytics/anomaly.py`, uruchamiane w `anomaly_job.py`) sprawdzają co minutę nowe pomiary
liczbowe i zapisują anomalie do tabeli `anomalies`. Nowe pomiary są wybierane po czasie zapisu do bazy (`ts_db`),
więc sprawdzane są też dane dosłane z kolejki brokera po przerwie.

| Metoda | Kiedy | Wynik / próg |
| --- | --- | --- |
| `range` | wartość poza fizycznym zakresem (np. wilgotność poza 0–100%) | wartość / przekroczona granica |
| `spike` | zmiana szybsza niż możliwa w pomieszczeniu (temperatura 2 °C/min, wilgotność 10 %/min) | tempo zmian na minutę / limit |
| `zscore` | odporny z-score (mediana i MAD z ostatniej godziny) > 5; skala co najmniej niepewność czujnika, dla CO₂ odchylenie co najmniej 200 ppm; bez z-score dla odczytów analogowych z Arduino (`rain_level`, `co2_voltage`), bo szum ADC dawałby ciągłe alarmy | z / 5 |
| `stuck` | temperatura lub wilgotność bez żadnej zmiany przez 2 h (co najmniej 60 odczytów) | liczba odczytów / 60 |
| `missing` | brak danych dłużej niż max(15 min, 5 × typowy odstęp) od czujnika raportującego regularnie (≥ 20 pomiarów na dobę) | minuty ciszy / próg |

Kolejne odczyty z tą samą anomalią tworzą jeden **epizod**: wiersz z początkiem (`ts`), końcem (`ts_end`),
największym wynikiem i wartością z najgorszego odczytu. Skok jest liczony względem ostatniej wartości uznanej
za normalną, więc powrót w jej stronę (np. stygnięcie po ogrzaniu czujnika) nie jest nowym skokiem; wartość
odniesienia aktualizuje się po 6 normalnych odczytach z rzędu.

### Reguły złożone

`analytics/consistency.py` (uruchamiane w `consistency_job.py` co minutę, dryf co 10 min) analizuje kilka
odczytów lub kilka czujników naraz. Wyniki trafiają do tej samej tabeli jako epizody, które zaczynają się
od chwili wskazanej przez regułę (np. początek dryfu) i są przedłużane, dopóki reguła jest spełniona.

| Metoda | Kiedy | Wynik / próg |
| --- | --- | --- |
| `drift` | czujnik powoli odjeżdża od fuzji: CUSUM na różnicy czujnik − fuzja (średnie 10-minutowe z 24 h), względem zwykłego przesunięcia czujnika z poprzedniej doby | suma CUSUM w σ / 8 |
| `battery` | bateria urządzenia Zigbee poniżej 20% | % / 20 |
| `link` | jakość łącza Zigbee (`link_quality`) poniżej 30 | LQI / 30 |
| `consistency` | PIR wykrył ruch co najmniej 3 razy w 2 h, a radar w tym czasie nikogo | liczba wykryć PIR / 3 |
| `consistency` | CO₂ rośnie co najmniej 5 ppm/min, choć przez 30 min nikogo nie ma, a okna i drzwi są zamknięte (brak źródła CO₂) | ppm/min / 5 |
| `stuck` (obecność) | radar przez całą dobę bez przerwy „obecny” | liczba odczytów / 50 |

### Anomalie jako filtr przed fuzją

W każdym cyklu analityka najpierw wykrywa anomalie, a dopiero potem liczy fuzję (`analytics/anomaly_filter.py`).
Odczyt, którego czas mieści się w epizodzie metod `range`, `spike`, `zscore`, `stuck`, `drift` lub `consistency`,
nie wchodzi do średniej ważonej, filtru Kalmana ani trendu CO₂. Wynik fuzji dostaje wtedy flagę
`anomaly:<device_id>`. Prognozy liczone są z wyniku fuzji, więc korzystają tylko z danych, które przeszły filtr.
Zestaw metod ustawia `ANOMALY_FILTER_METHODS`; pusta wartość wyłącza filtr. `missing`, `battery` i `link`
nie filtrują, bo dotyczą braku danych albo stanu urządzenia.

### Ustawienia czujników

Tabela `sensor_settings` (edytowana z aplikacji, `PUT /api/settings/{device_id}/{quantity}`) pozwala wyłączyć
czujnik z fuzji (`in_fusion: false`) i wybrane metody wykrywania anomalii (`anomaly_off`). Analityka stosuje je
w następnym cyklu. Wyłączona metoda nie zapisuje anomalii, więc też nie filtruje odczytów.

## Analityka: predykcja

Co 5 minut (`FORECAST_EVERY_MIN`) usługa prognozuje temperaturę i wilgotność z wyniku fuzji na 15, 30 i 60 minut,
z ostatnich 3 h danych uśrednionych do 1 minuty (luki do 5 min wypełniane ostatnią wartością). Metody
(`analytics/forecast.py`):

| Metoda | Opis | Przedział 95% |
| --- | --- | --- |
| `naive` | ostatnia wartość bez zmian (punkt odniesienia) | z odchylenia zmian o 1 krok, rosnącego jak √h |
| `linear` | prosta dopasowana metodą najmniejszych kwadratów do ostatnich 30 min | z błędu dopasowania i odległości od danych |
| `holt` | wygładzanie wykładnicze Holta (poziom + trend); α i β wybierane z siatki przez minimalizację błędu prognozy o 1 krok | z wariancji błędów o 1 krok dla horyzontu h |

Prognozy trafiają do tabeli `predictions`; po upływie horyzontu kolumna `actual` jest uzupełniana średnią z fuzji
w tej minucie. Na tej podstawie API liczy MAE, RMSE, obciążenie i pokrycie przedziału 95%.

## Sterowanie

Elementy wykonawcze (wentylator, alarm okna) są symulowane przez `actuator-sim`, który zachowuje się jak
adapter prawdziwego urządzenia: subskrybuje polecenia MQTT i odsyła potwierdzenia.

1. Analityka co minutę, po fuzji, wykonuje reguły (`analytics/control.py`) i zapisuje decyzje w tabeli
   `commands` ze statusem `pending`:
   - `co2_ventilation` → `wentylator`: włącz przy CO₂ ≥ 1000 ppm (tryb reaktywny) albo także przy prognozie
     przekroczenia w ciągu 15 min (tryb predykcyjny, domyślny), gdy ktoś jest w pokoju, a okno jest zamknięte;
     wyłącz poniżej 900 ppm (histereza), gdy nikogo nie ma albo okno jest otwarte. Minimum 5 min między
     przełączeniami. Drugi tryb liczony jest w cieniu (status `shadow`, niewysyłany), żeby porównać oba tryby
     na tych samych danych.
   - `rain_window` → `alarm_okna`: pada, a okno jest otwarte (minimum 1 min między przełączeniami).
   - zalecenia bez elementu wykonawczego, zapisywane jako stany urządzenia `sterowanie-<lokalizacja>`:
     pusty pokój od 15 min (wyłącz światło), spadek temperatury o 2 °C od otwarcia okna (zamknij okno).
     Zalecenia są zapisywane przy zmianie i co 30 min; „wyłącz światło” jest jednorazowe, dopóki ktoś nie wróci.
   - Polecenie powstaje tylko przy zmianie stanu; po poleceniu ręcznym reguły tego elementu czekają 30 min.
   - Stan bezpieczny: element jest wyłączany, gdy regułę odznaczono (o ile to reguła go włączyła), gdy brakuje
     danych z czujnika, na którym opiera się reguła, albo gdy ten czujnik ma bieżącą anomalię.
2. `ingest` co sekundę publikuje oczekujące polecenia na `iot/cmd/v1/<lokalizacja>/<element>` (QoS 1, retain,
   `{"id": 12, "action": "on"}`) i zmienia status na `sent`. Polecenie niewysłane w ciągu 10 min (`COMMAND_TTL`)
   dostaje status `expired`, bo po dłuższej przerwie mogłoby być nieaktualne.
3. `actuator-sim` (albo prawdziwy adapter) po 0,05–0,4 s odpowiada na `iot/ack/v1/<lokalizacja>/<element>`
   (`{"id": 12, "state": "on", "ok": true, "ts": ...}`).
4. `ingest` zapisuje potwierdzenie (`acked` / `failed`) i stan elementu jako pomiar `actuator_on`
   urządzenia `<element>`, więc stan widać też na wykresach.

### Porównanie trybów sterowania (T11)

Wpływu wentylatora na CO₂ nie da się zmierzyć bez urządzenia, więc `analytics/control_sim.py` porównuje tryby
na modelu pokoju (bilans masy CO₂, jedna strefa, pełne wymieszanie):

dC/dt = n·G/V·10⁶ − (Q_inf + Q_fan)/V · (C − C_out)

gdzie C to stężenie [ppm], n liczba osób, G emisja CO₂ osoby, V kubatura, Q_inf infiltracja, Q_fan wydajność
wentylatora. Co minutę czujnik zwraca C z szumem, a reguły i prognoza są te same co w usłudze. Oba tryby dostają
ten sam przebieg obecności i ten sam szum.

```bash
docker compose run --rm analytics python -m analytics.control_sim --runs 20
docker compose run --rm analytics python -m analytics.control_sim --volume 30 --fan 1   # inny pokój i wentylator
```

Wynik dla pokoju 50 m³, wentylatora 120 m³/h i dnia z 0–3 osobami (20 przebiegów z szumem czujnika 15 ppm):

| tryb | min ≥ 1000 ppm | szczyt ppm | śr. ppm (zajęty) | przełączeń | wentylator min |
| --- | --- | --- | --- | --- | --- |
| reaktywny | 14,5 | 1019 | 920 | 41,9 | 186 |
| predykcyjny | 2,5 | 1009 | 904 | 53,9 | 196 |

Tryb predykcyjny skraca czas powyżej 1000 ppm o ok. 80% kosztem ok. 5% dłuższej pracy wentylatora
i częstszych przełączeń.

## REST API

| Endpoint | Co zwraca |
| --- | --- |
| `GET /health` | `{"status": "ok"}`, gdy API ma połączenie z bazą |
| `GET /api/devices?window_h=168` | urządzenia i ich wielkości (jednostka, rodzaj, ostatni czas) |
| `GET /api/latest?location=&device_id=&window_h=24` | ostatnia wartość każdej wielkości, z jakością i niepewnością |
| `GET /api/series?device_id=&quantity=&start=&end=&bucket=raw` | szereg czasowy; `bucket` = `raw`, `1m`, `5m`, `15m`, `1h`, `1d` (avg/min/max/n) |
| `GET /api/events?device_id=&start=&end=` | zdarzenia i zmiany stanu, od najnowszych |
| `GET /api/adapters` | ostatni stan online/offline każdego adaptera |
| `GET /api/rejected?limit=50` | ostatnie wiadomości odrzucone przez walidację |
| `GET /api/anomalies?device_id=&quantity=&start=&end=` | epizody anomalii |
| `GET /api/predictions?device_id=&quantity=` | najnowsza prognoza każdej metody na 15, 30 i 60 min (z przedziałem 95%) |
| `GET /api/predictions/accuracy?device_id=&quantity=&days=7` | trafność prognoz: MAE, RMSE, obciążenie, pokrycie przedziału 95% |
| `GET /api/settings`, `PUT /api/settings/{device_id}/{quantity}` | ustawienia czujników (`{"in_fusion", "anomaly_off"}`) |
| `GET /api/control` | stan elementów wykonawczych, ustawienia reguł, bieżące zalecenia |
| `GET /api/commands?location=&shadow=true&limit=100` | historia poleceń, od najnowszych |
| `POST /api/commands` | polecenie ręczne `{"location", "actuator", "action": "on"/"off"}` |
| `PUT /api/control/rules/{reguła}` | `{"enabled", "mode"}`: włączenie reguły, tryb `reactive`/`predictive` |

`start` i `end` w formacie ISO 8601, domyślnie ostatnie 24 h. Dla wartości logicznych (np. `presence`)
agregat `avg` to udział czasu w stanie true. Agregacja jest liczona na żywo z tabeli surowej.

## Aplikacja webowa

Aplikacja (`web/`) pokazuje pulpit z ostatnimi wartościami, wykresy z fuzją, prognozami i epizodami anomalii,
panel sterowania, zdarzenia, anomalie, odrzucone wiadomości i stan adapterów. Opis widoków:
[`docs/aplikacja.md`](../docs/aplikacja.md).

## Raport pomiarowy i testy offline

Usługa `report` (`evaluation/`) liczy z bazy wyniki testów i zapisuje je w `server/wyniki/`: pliki CSV,
wykresy PNG i zestawienie `podsumowanie.md`.

```bash
docker compose run --rm --build report --days 14
docker compose run --rm report --start 2026-11-03T00:00+01:00 --end 2026-11-17T00:00+01:00
```

| Plik | Zawartość |
| --- | --- |
| `opoznienia.csv`, `opoznienia.png` | opóźnienie pomiar → baza według adaptera (percentyle i dystrybuanta), z podziałem na RPi i przesył |
| `dostarczenie.csv` | odebrane i zgubione wiadomości według numerów `seq`, restarty adapterów |
| `ciaglosc.csv` | typowy odstęp, najdłuższa przerwa i luki w każdym szeregu |
| `przerwy.csv` | przerwy w zapisie do bazy i ile danych broker dosłał później |
| `status_adapterow.csv`, `odrzucone.csv` | zmiany online/offline, błędy walidacji |
| `fuzja.csv`, `fuzja_odrzucenia.csv`, `czujnik_vs_fuzja.csv` | flagi fuzji, odrzucone czujniki, odchylenie czujników od fuzji |
| `anomalie.csv` | epizody anomalii według metody |
| `prognozy.csv`, `prognozy.png` | MAE, RMSE, obciążenie, pokrycie przedziału 95% i wskaźnik umiejętności SS według metody i horyzontu |
| `urzadzenia.csv` | pierwszy pomiar i pierwszy zapis w bazie każdego urządzenia (T2) |
| `zegary.csv`, `dryf_arduino.csv` | różnica zegarów RPi i serwera, dryf zegara Arduino w ppm (T6) |
| `sterowanie.csv`, `sterowanie_tryby.csv` | decyzje reguł (wykonane i w cieniu), liczba włączeń i czas pracy wentylatora według trybu (T11) |

Opóźnienie liczone jest z różnicy zegarów RPi (`ts`, `ts_ingest`) i serwera (`ts_db`), więc oba muszą
synchronizować czas przez NTP. Rekordy dosłane z kolejki po przerwie liczone są osobno, żeby nie zawyżały
opóźnienia „na żywo”.

Testy offline T7–T9 (`analytics/eval_*.py`) uruchamia usługa `ocena`; ich metody i miary opisuje
[`docs/testy.md`](../docs/testy.md).

## Ograniczenia

- **Brak uwierzytelniania API i aplikacji.** System jest przeznaczony do pracy w zamkniętej sieci lokalnej,
  a jego celem jest weryfikacja przepływu danych, fuzji i sterowania. REST API, w tym polecenia ręczne
  i zmiana ustawień, nie wymaga logowania, a CORS dopuszcza dowolne źródło. Połączenie broker–urządzenia jest
  zabezpieczone użytkownikami i hasłami MQTT. Wdrożenie poza siecią lokalną wymagałoby uwierzytelniania
  (np. token albo reverse proxy z HTTPS) i ograniczenia CORS.
- Aplikacja odpytuje API cyklicznie (co 3–30 s) zamiast korzystać z WebSocket.
- Buforem danych na czas niedostępności serwera jest kolejka trwałej sesji Mosquitto (bez osobnego bufora na RPi).
- Elementy wykonawcze są symulowane (`actuator-sim`).

## Testy

Każda usługa Pythona ma własne testy (`ingest`, `api`, `analytics`, `evaluation`):

```bash
cd ingest
pip install -r requirements-dev.txt
python -m pytest
```

Testy z prawdziwą bazą uruchamiają się po ustawieniu `TEST_DATABASE_URL`
(np. `postgresql://iot:<hasło>@localhost:5432/iot_test`) i czyszczą tabele, więc wymagają osobnej bazy testowej.

Aplikacja webowa:

```bash
cd web
npm install
npm test            # vitest
npx tsc --noEmit    # kontrola typów
npm run dev         # serwer deweloperski http://localhost:5173, /api przekazywane do localhost:8000
```
