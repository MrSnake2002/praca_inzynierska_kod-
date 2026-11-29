# Testy T1–T11

Weryfikacja systemu obejmuje 11 testów. Większość wyników jest liczona z bazy pomiarów przez raport
(`server/evaluation`) i testy offline algorytmów (`server/analytics/analytics/eval_*.py`), dlatego wymaga
ciągłej pracy systemu przez okres pomiarowy (domyślnie 14 dni) i dzienników z godzinami eksperymentów.
Pomiary zasobów RPi (T4) i zegarów (T6) wykonują narzędzia z `edge/tools/`.

| Test | Przebieg | Źródło wyniku |
| --- | --- | --- |
| T1 integracja źródeł | ciągła praca systemu | raport: `opoznienia.csv` (rekordy według źródła), `odrzucone.csv` |
| T2 nowy czujnik | dodanie czujnika do rejestru i restart usługi źródła | raport: `urzadzenia.csv` + dziennik scenariuszy |
| T3 opóźnienie | ciągła praca systemu | raport: `opoznienia.csv`, `opoznienia.png` |
| T4 obciążenie RPi | `tools/zasoby.py` w normalnej pracy i z generatorem 10/100/1000 wiadomości/s | pliki `t4_*.csv`, `t4_*.txt` |
| T5 awarie | 6 scenariuszy awarii z dziennikiem | raport: `przerwy.csv`, `dostarczenie.csv`, `status_adapterow.csv`, `anomalie.csv` + `journalctl` |
| T6 zegary | `tools/zegar.sh` na RPi, `w32tm` na serwerze | pliki tekstowe + raport: `zegary.csv`, `dryf_arduino.csv` |
| T7 fuzja temperatury | nagrane dane z wstrzykniętymi usterkami | `analytics.eval_fusion` |
| T8 fuzja obecności | dziennik obecności przez kilka dni | `analytics.eval_presence` |
| T9 anomalie | usterki wstrzykiwane programowo i 3 usterki fizyczne z dziennikiem | `analytics.eval_anomaly` + raport `anomalie.csv` |
| T10 predykcja | ciągła praca systemu | raport: `prognozy.csv`, `prognozy.png` |
| T11 sterowanie | symulacja na modelu pokoju + decyzje obu trybów na danych rzeczywistych | `analytics.control_sim` + raport `sterowanie*.csv` |

## Dzienniki

Dzienniki są plikami CSV (UTF-8) z czasem lokalnym z dokładnością do minuty.

`dziennik_scenariuszy.csv` (T2, T5, T9):

```text
test,scenariusz,od,do,uwagi
T2,dodanie rpi-cpu,2026-11-28 10:02,2026-11-28 10:02,restart iot-edge@file
T5,ingest zatrzymany 1 h,2026-11-28 12:00,2026-11-28 13:00,
T9,ogrzanie DHT22 dłonią,2026-11-28 18:10,2026-11-28 18:13,
```

`dziennik_obecnosci.csv` (T8): każdy pobyt w pokoju jako jeden wiersz od wejścia do wyjścia; wszystko poza
tymi przedziałami to pusty pokój. Okres testu musi być okresem, w którym dziennik był prowadzony bez przerw.

```text
od,do
2026-11-28 07:40,2026-11-28 08:15
2026-11-28 16:05,2026-11-28 23:30
```

## Procedury

### T2: dodanie nowego czujnika

Czujnik bez nowego sprzętu: temperatura procesora RPi (wpis `rpi-cpu` jest w rejestrze jako komentarz).

1. Odkomentowanie wpisu `rpi-cpu` w `edge/config/devices.yaml`.
2. Sprawdzenie wpisu: `python -m iot_edge.run file --dry-run`.
3. Restart `iot-edge@file` z zapisem godziny w dzienniku.
4. `git diff --stat` potwierdza, że zmienił się tylko rejestr (0 plików kodu).

Wynik: czas od restartu do pierwszego zapisu w bazie (`urzadzenia.csv`) i do pojawienia się w aplikacji.

### T4: obciążenie RPi

`tools/zasoby.py` co `--okres` sekund zapisuje dla każdej grupy procesów (domyślnie usługi `iot-edge`,
Mosquitto i Zigbee2MQTT; własne przez `--grupa nazwa=regex`): CPU [% jednego rdzenia] z przyrostu czasu
procesora (utime + stime), pamięć RSS [MB] i liczbę procesów, a dla całego systemu CPU [% wszystkich rdzeni],
zajętą pamięć, obciążenie (loadavg) i temperaturę procesora. Na końcu wypisuje średnią, 95. percentyl i maksimum.

`iot_edge.loadgen` publikuje syntetyczne rekordy w zadanym tempie przez lokalny broker, tak jak prawdziwe
pomiary, ale w osobnej lokalizacji `test-obciazenie` i od adaptera `symulator`, więc raport pokazuje je osobno,
a analityka ich nie przetwarza.

Na RPi, w `~/iot/edge`, z wczytanym `edge.env` i aktywnym `.venv`:

```bash
python3 tools/zasoby.py --czas 1800 --plik t4_normalna.csv | tee t4_normalna.txt   # normalna praca, 30 min

for r in 10 100 1000; do                                                           # generator, po 5 min
  python3 tools/zasoby.py --czas 320 --plik t4_$r.csv > t4_$r.txt &
  sleep 10; date; python -m iot_edge.loadgen --rate $r --duration 300 | tee -a t4_$r.txt
  wait; sleep 60
done
```

Raport z okresów obciążenia (`--start`, `--end`) pokazuje opóźnienie (adapter `symulator` w `opoznienia.csv`)
i straty (`dostarczenie.csv`). Dane generatora usuwa się z bazy poleceniem
`DELETE FROM measurements WHERE location = 'test-obciazenie'`.

### T5: odporność na awarie

Każdy scenariusz jest zapisany w dzienniku scenariuszy; między scenariuszami 15 min przerwy.

| Scenariusz | Wykonanie | Oczekiwane zachowanie |
| --- | --- | --- |
| a) brak serwera 1 h (i dłużej, np. noc) | `docker compose stop ingest`, potem `start` (albo wyłączenie serwera) | dane dosłane z kolejki brokera, brak dziury w szeregach |
| b) restart brokera | `sudo systemctl restart mosquitto` na RPi | brak strat |
| c) utrata Wi-Fi RPi (10 min) | `sudo nohup bash -c 'nmcli radio wifi off; sleep 600; nmcli radio wifi on' &` | status adapterów, dosłanie danych po powrocie |
| d) wyjęcie koordynatora Zigbee (30 min) | odłączenie dongla USB | anomalia `missing` dla czujników Zigbee, powrót Zigbee2MQTT |
| e) odłączenie Arduino (5 min) | odłączenie kabla USB | automatyczny powrót `iot-edge@serial` |
| f) zabicie procesu źródła | `sudo systemctl kill -s KILL iot-edge@mqtt` | status `offline` (Last Will), restart po ok. 5 s |

Logi RPi z okresu testu: `journalctl -u 'iot-edge@*' -u mosquitto -u zigbee2mqtt --since "<data>" > t5_journal.txt`.

### T6: synchronizacja czasu

- RPi: `bash tools/zegar.sh > t6_zegar_rpi.txt` (stan synchronizacji NTP: `timedatectl`, `chronyc`).
- Serwer (Windows): `w32tm /query /status /verbose` i `w32tm /stripchart /computer:pool.ntp.org /samples:10 /dataonly`.

Pomiar w dwóch różnych dniach. Raport liczy różnicę zegarów RPi i serwera (ujemne `ts_db − ts_ingest`
oznacza zegar serwera opóźniony względem RPi) oraz dryf zegara Arduino: dla każdego okresu bez resetu płytki
nachylenie (czas odbioru na RPi − millis/1000) względem czasu odbioru to względna różnica częstotliwości
zegara płytki i zegara RPi w ppm.

### T9: usterki fizyczne

Oprócz usterek wstrzykiwanych programowo:

1. ogrzanie DHT22 dłonią przez 2–3 min (skok),
2. odłączenie przewodu danych AM2302 albo DHT22 na 30 min (brak danych),
3. wyjęcie baterii z czujnika Zigbee (SAMJIN lub Aqara) na 1 h.

### T11: sterowanie na danych rzeczywistych

Przy włączonej regule `co2_ventilation` analityka zapisuje decyzje obu trybów: jednego wykonywanego i drugiego
w cieniu (status `shadow`). Raport porównuje liczbę włączeń i czas pracy wentylatora według trybu.
Symulację na modelu pokoju opisuje [`server/README.md`](../server/README.md#porównanie-trybów-sterowania-t11).

## Testy offline algorytmów

Skrypty `eval_*` czytają pomiary z wybranego okresu, wstrzykują usterki w pamięci i liczą miary; nie zmieniają bazy.
Wyniki trafiają do plików CSV i na standardowe wyjście. Każdy skrypt ma opcję `--synthetic` (dane syntetyczne,
bez bazy) i wspólne opcje `--days`, `--start`, `--end`, `--location`, `--out`.

### T7: fuzja przy awarii czujnika (`eval_fusion`)

Brak termometru referencyjnego, więc metoda jest bezreferencyjna: do nagranych odczytów wstrzykiwana jest
usterka jednego czujnika (skok, dryf, zawieszenie) w oknach co `--spacing-h` godzin, a błąd każdej metody fuzji
liczony jest względem wyniku tej samej metody na tych samych danych bez usterki. Miara pokazuje, jak bardzo
awaria jednego czujnika przesuwa wynik (0 = metoda całkowicie odporna).

Porównywane metody (siatka minutowa, czujnik liczony, gdy jego ostatni odczyt ma najwyżej 10 min):

| Metoda | Opis |
| --- | --- |
| `srednia` | średnia arytmetyczna |
| `mediana` | mediana |
| `wazona` | średnia ważona 1/σ² bez odrzucania |
| `odrzucanie` | średnia ważona z odrzucaniem niezgodnych (`fusion.fuse`, test χ, k = 3) |
| `kalman` | filtr Kalmana z bramką χ² (`kalman.run`, ta sama implementacja co w usłudze) |

### T8: fuzja obecności (`eval_presence`)

Porównanie z dziennikiem obecności w oknach minutowych (minuta „zajęta”, gdy obecność w dzienniku trwa w niej
co najmniej 30 s). Czas w dzienniku jest lokalny (`--utc-offset`, domyślnie UTC+1) albo w ISO z przesunięciem.

| Wariant | Opis |
| --- | --- |
| `pir` | sam czujnik PIR (stan lub wykrycie w danej minucie) |
| `radar` | sam radar mmWave |
| `oba` | obecność, gdy wskazują oba czujniki |
| `dowolny` | obecność, gdy wskazuje którykolwiek |
| `bayes` | fuzja bayesowska z usługi analityki (zapisany wynik `fusion-<lokalizacja>/presence`) |
| `bayes_pir_radar_dane` | ta sama fuzja tylko z PIR i radaru, z ilorazami wiarygodności wyznaczonymi z dziennika |

Z tych samych danych liczone są czułość (TPR) i odsetek fałszywych alarmów (FPR) czujników oraz ilorazy
LR+ = TPR / FPR i LR− = (1 − TPR) / (1 − FPR), które mogą zastąpić wartości przyjęte w `presence.LIKELIHOOD`.

### T9: wykrywanie anomalii (`eval_anomaly`)

Dla każdego czujnika temperatury i wilgotności i każdego typu usterki (skok, dryf, zawieszenie, szum, przerwa)
usterka jest wstrzykiwana w oknach co `--spacing-h` godzin. Detektory z `anomaly.py` (range, spike, zscore, stuck),
wykrywanie ciszy (missing) i dryf względem fuzji (CUSUM z `consistency.py`) przechodzą przez szereg tak jak
w usłudze: punkt po punkcie, z historią 2 h i wartością bazową.

| Miara | Definicja |
| --- | --- |
| recall | ułamek usterek, w czasie których (lub do 10 min po) metoda zgłosiła nowy epizod |
| precyzja | ułamek epizodów alarmów pokrywających się z wstrzykniętą usterką; nieoznaczone usterki w nagraniu zaniżają precyzję |
| F1 | średnia harmoniczna recall i precyzji |
| czas wykrycia | mediana i maksimum od początku usterki [min] |
| fałszywe alarmy | alarmy na dobę i ułamek czasu w alarmie na danych bez usterek (osobny przebieg) |

Miary są liczone dla każdej metody osobno i dla dowolnej metody (usterka wykryta przez którąkolwiek).

## Obliczenie wyników

W katalogu `server/`; wyniki trafiają do `server/wyniki/` (dziennik obecności musi być w tym katalogu):

```bash
docker compose run --rm --build report --days 14
docker compose run --rm --build ocena analytics.eval_fusion --days 14 --quantity temperature --quantity humidity
docker compose run --rm ocena analytics.eval_anomaly --days 14
docker compose run --rm ocena analytics.eval_presence --log /out/dziennik_obecnosci.csv \
  --start 2026-11-28T07:00+01:00 --end 2026-12-03T07:00+01:00
docker compose run --rm analytics python -m analytics.control_sim --runs 20
```

Kopia bazy do obliczeń na innym komputerze: [serwer.md, Kopia zapasowa](serwer.md#kopia-zapasowa).
