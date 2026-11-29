# Warstwa brzegowa (Raspberry Pi)

Warstwa brzegowa zbiera dane z czujników podłączonych do Raspberry Pi, zamienia je na rekordy kanoniczne
(`schemas/measurement.schema.json`) i publikuje do lokalnego brokera Mosquitto. Wszystkie czujniki są
opisane w jednym pliku, **rejestrze urządzeń** `config/devices.yaml`. Wpis określa, skąd przychodzą dane
(źródło) i jak z surowych pól powstaje rekord: wielkość, jednostka, przeliczenie, niepewność, zakres
i flagi jakości. Kod źródeł jest uniwersalny, więc nowy czujnik obsługiwanego typu dodaje się samym wpisem.

## Moduły

| Moduł (`iot_edge/`) | Rola |
| --- | --- |
| `registry.py` | wczytanie i walidacja rejestru, wartości domyślne, szablony wpisów dla Zigbee2MQTT |
| `device.py` | zamiana surowych pól odczytu na rekordy kanoniczne (przeliczenie, zakres, flagi, `on_change`) |
| `expr.py` | bezpieczne wyrażenia z rejestru (bez dostępu do atrybutów, importów i funkcji Pythona) |
| `record.py` | rekord kanoniczny i tematy MQTT |
| `publisher.py` | klient MQTT: publikacja QoS 1, subskrypcje, status `online`/`offline` (Last Will) |
| `sources/` | źródła danych: `file`, `gpio`, `serial`, `mqtt`, `command` |
| `run.py` | uruchomienie jednego lub wszystkich typów źródeł |
| `loadgen.py` | generator syntetycznych rekordów do testu obciążenia (T4) |

## Źródła danych

| Źródło (`source.type`) | Skąd dane | Przykłady w rejestrze |
| --- | --- | --- |
| `file` | pliki tekstowe, np. sysfs jądra; `dir` (glob) + `files`, albo `path` | DS18B20 (1-Wire), DHT22 / AM2302 (IIO), temperatura CPU |
| `gpio` | wejście cyfrowe; `mode: state` (każda zmiana) albo `event` (tylko przejście) | kontaktron, bariera IR |
| `serial` | port szeregowy, linie CSV (`columns`) albo JSON; kilka urządzeń na porcie (`match`) | Arduino: SEN0159 (CO₂), YL-83 (deszcz) |
| `mqtt` | temat MQTT na brokerze RPi, JSON / liczba / tekst | Zigbee2MQTT: Aqara, SAMJIN, radar, PIR |
| `command` | polecenie systemowe co `period_s`; wyjście liczba / JSON / tekst / regex | `vcgencmd measure_temp` |

Szczegóły działania:

- **`file`**: gdy `dir` jest wzorcem glob, a `id` urządzenia zawiera `{dir}`, każdy pasujący katalog jest
  osobnym urządzeniem (np. wszystkie sondy 1-Wire). Bez `{dir}` używany jest pierwszy pasujący katalog,
  opcjonalnie wybrany przez `where` (plik: oczekiwana treść). Każdy plik z `files` staje się polem odczytu.
- **`gpio`**: przy `pull_up: true` wejście jest aktywne, gdy czujnik zwiera pin do masy. W trybie `state`
  publikowana jest każda zmiana i stan początkowy; dodatkowo co sekundę sprawdzany jest stan pinu (zgubione
  przerwanie, np. przy drganiach styków, jest poprawiane w ciągu ok. 2 s), a stan jest powtarzany co
  `heartbeat_s`. W trybie `event` publikowane jest tylko przejście w stan `trigger`.
- **`serial`**: na jednym porcie może pracować kilka urządzeń, a `match` wybiera linie dla danego urządzenia.
  Gdy podano `millis_field`, czas pomiaru jest odtwarzany z `millis()` mikrokontrolera: dla każdej linii
  liczona jest różnica czas odbioru − `millis()`, a najmniejsza z ostatnich 60 różnic (linia najmniej
  opóźniona przez USB i bufor) wyznacza przesunięcie zegara. Spadek `millis()` oznacza reset płytki
  i zeruje to okno. Otwarcie portu resetuje Arduino, więc dane z bufora sprzed resetu są odrzucane.
- **`mqtt`**: w formacie `json` pola obiektu są polami odczytu (zagnieżdżone przez kropkę, np.
  `update.state`). `ts_field` wskazuje pole z czasem pomiaru (np. `last_seen` z Zigbee2MQTT). Zigbee2MQTT
  wysyła przy każdej wiadomości wszystkie pola, dlatego wpisy Zigbee używają `publish: on_change`.
- **`command`**: wyjście polecenia jako liczba (`value`), tekst (`value`), JSON albo wyrażenie regularne
  (nazwane grupy wzorca `pattern` są polami).

## Rejestr urządzeń

Wpis urządzenia:

| Klucz | Znaczenie |
| --- | --- |
| `id` | identyfikator (małe litery, cyfry, `-`, `_`); może zawierać `{dir}` |
| `sensor_type` | model czujnika |
| `location` | lokalizacja; domyślnie `LOCATION` z `edge.env` |
| `protocol` | opis protokołu zapisywany w rekordzie |
| `source` | źródło danych i jego parametry (`type`, `period_s` itd.) |
| `publish` | `always` albo `on_change` (publikacja przy zmianie większej niż `deadband` i co `heartbeat_s`) |
| `heartbeat_s` | przy `on_change`: co ile sekund publikować niezmienioną wartość |
| `enabled` | `false` wyłącza urządzenie bez usuwania wpisu |
| `channels` | lista kanałów (wielkości) urządzenia |

Kanał:

| Klucz | Znaczenie |
| --- | --- |
| `quantity` | nazwa wielkości (`temperature`, `humidity`, `co2`, ...) |
| `unit` | jednostka UCUM (`Cel`, `%`, `ppm`, `V`, `lx`, ...) albo `null` dla stanów |
| `kind` | `measurement` (domyślnie), `state` albo `event` |
| `field` | pole odczytu; w `expr` dostępne jako `x` |
| `expr` | wyrażenie przeliczające, np. `"x / 1000"`; widzi wszystkie pola odczytu |
| `uncertainty` | niepewność (odchylenie standardowe) w jednostce wielkości, używana w fuzji |
| `range` | `[min, max]`; wartość poza zakresem dostaje flagę `out_of_range` (status `suspect`) |
| `flags` | `nazwa_flagi: warunek`; spełniony warunek oznacza rekord jako `suspect` |
| `decimals` | zaokrąglenie wyniku |
| `deadband` | przy `publish: on_change` najmniejsza zmiana, która powoduje publikację |

Wyrażenia (`expr`, `flags`) dopuszczają liczby, napisy, pola odczytu, działania arytmetyczne i logiczne,
porównania, `a if warunek else b` oraz funkcje `abs min max round sqrt exp log log10 pow int float bool str`.

Przykład: czujnik BME280 na I²C ze sterownikiem jądra (`dtoverlay=i2c-sensor,bme280`):

```yaml
- id: bme280-i2c
  sensor_type: BME280
  protocol: i2c
  source:
    type: file
    dir: "/sys/bus/iio/devices/iio:device*"
    where: {name: bme280}
    files: {t: in_temp_input, p: in_pressure_input, h: in_humidityrelative_input}
    period_s: 30
  channels:
    - {quantity: temperature, unit: Cel, field: t, expr: "x / 1000", uncertainty: 1.0, range: [-40, 85]}
    - {quantity: pressure, unit: hPa, field: p, expr: "x * 10", decimals: 2}
    - {quantity: humidity, unit: "%", field: h, expr: "x / 1000", uncertainty: 3.0, range: [0, 100]}
```

Dla urządzeń Zigbee polecenie `python -m iot_edge.registry zigbee` czyta listę urządzeń
z `zigbee2mqtt/bridge/devices` i wypisuje gotowe wpisy YAML dla urządzeń, których nie ma w rejestrze.

## Tematy MQTT

| Temat | Treść |
| --- | --- |
| `iot/v1/<lokalizacja>/<device_id>/<wielkość>` | rekord kanoniczny (JSON), QoS 1 |
| `iot/v1/<lokalizacja>/<źródło>-adapter/status` | `online` / `offline` (retained, `offline` także jako Last Will) |
| `iot/meta/v1/<lokalizacja>/<device_id>` | opis urządzenia z rejestru: model, kanały, jednostki, niepewność, zakres (retained) |
| `iot/cmd/v1/<lokalizacja>/<element>` | polecenie dla elementu wykonawczego `{"id", "action": "on"/"off"}` |
| `iot/ack/v1/<lokalizacja>/<element>` | potwierdzenie wykonania polecenia |

Adapter ustawia status `suspect`, gdy sam wykrywa problem z odczytem (flagi); ostateczną ocenę jakości
wystawia walidacja na serwerze.

## Elementy wykonawcze

Wpis źródła `serial` może mieć `actuators` (nazwa: kod). Polecenie z `iot/cmd/v1/<lokalizacja>/<nazwa>`
jest wysyłane do mikrokontrolera jako linia `C,<id>,<kod>,<1|0>`, a odpowiedź `K,<id>,<kod>,<1|0>` trafia
na `iot/ack/v1/<lokalizacja>/<nazwa>`. Ostatni zadany stan jest wysyłany ponownie po otwarciu portu i po
resecie mikrokontrolera, który startuje z wyłączonymi wyjściami.

## Kolejka brokera

Serwer korzysta z trwałej sesji MQTT, więc gdy jest niedostępny, Mosquitto przechowuje wiadomości QoS 1.
Domyślny limit Mosquitto to 1000 wiadomości na klienta (ok. 30 minut danych). Plik
`config/mosquitto-kolejka.conf` zwiększa go do 100 000 (ok. 2 doby). Kolejka przetrwa restart RPi,
gdy w konfiguracji Mosquitto jest `persistence true`.

## Instalacja i uruchomienie

```bash
sudo apt install -y git python3-venv python3-gpiozero python3-lgpio python3-yaml mosquitto mosquitto-clients
git clone https://github.com/MrSnake2002/IoT_RasberyArduino_pro.git ~/iot
cd ~/iot/edge
python3 -m venv --system-site-packages .venv   # gpiozero/lgpio z pakietów systemowych
.venv/bin/pip install -r requirements.txt
cp config/edge.env.example config/edge.env
chmod 600 config/edge.env
```

`config/edge.env`:

| Zmienna | Znaczenie |
| --- | --- |
| `MQTT_HOST`, `MQTT_PORT` | broker (domyślnie `localhost:1883`) |
| `MQTT_USER`, `MQTT_PASSWORD` | użytkownik brokera dla źródeł |
| `LOCATION` | domyślna lokalizacja urządzeń |
| `DEVICES_FILE` | ścieżka rejestru; pusta = `config/devices.yaml` |

Sprawdzenie rejestru i podgląd rekordów bez wysyłania do brokera:

```bash
.venv/bin/python -m iot_edge.registry
set -a; . config/edge.env; set +a
.venv/bin/python -m iot_edge.run file --dry-run      # Ctrl+C kończy
```

Uruchomienie ręczne: `python -m iot_edge.run <źródło>` (jedno źródło) albo `python -m iot_edge.run all`
(wszystkie w jednym procesie).

Uruchomienie jako usługi systemd, po jednej na typ źródła (systemd restartuje usługę po awarii).
W pliku `systemd/iot-edge@.service` trzeba ustawić użytkownika i ścieżki do repozytorium:

```bash
sudo cp systemd/iot-edge@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now iot-edge@file iot-edge@gpio iot-edge@serial iot-edge@mqtt
journalctl -u iot-edge@serial -f
```

Zwiększenie kolejki brokera:

```bash
sudo cp config/mosquitto-kolejka.conf /etc/mosquitto/conf.d/
sudo systemctl restart mosquitto
```

Podgląd wiadomości na brokerze:

```bash
mosquitto_sub -h localhost -u <użytkownik> -P '<hasło>' -t 'iot/v1/#' -v
```

Źródło `serial` otwiera port na wyłączność, więc inne programy czytające ten port (np. monitor portu
Arduino IDE) muszą być zamknięte.

## Testy

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```
