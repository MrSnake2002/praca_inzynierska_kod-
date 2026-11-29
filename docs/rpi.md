# Raspberry Pi: wdrożenie warstwy brzegowej

Dokument opisuje konkretne wdrożenie warstwy brzegowej: sprzęt, podłączenie czujników, usługi, broker,
kalibrację czujnika CO₂ i diagnostykę. Kod i format rejestru urządzeń opisuje
[`edge/README.md`](../edge/README.md).

## Konfiguracja

| Element | Wartość |
| --- | --- |
| Sprzęt | Raspberry Pi 4 B (1 GB), Raspberry Pi OS Lite 64-bit, koordynator Zigbee Sonoff ZBDongle-P, Arduino Mega 2560 przez USB |
| Adres | `192.168.0.181` (Wi-Fi), `192.168.0.180` (kabel) |
| Repozytorium | `/home/michal/iot`, kod brzegowy w `edge/` |
| Środowisko Pythona | `edge/.venv` z `--system-site-packages` (gpiozero i lgpio z pakietów systemowych) |
| Rejestr urządzeń | `edge/config/devices.yaml` (w repozytorium) |
| Hasła i ustawienia | `edge/config/edge.env` (poza repozytorium, `chmod 600`) |
| Usługi źródeł | `iot-edge@file`, `iot-edge@gpio`, `iot-edge@serial`, `iot-edge@mqtt` (`iot-edge@command`, gdy rejestr zawiera źródło `command`) |
| Plik usługi | `/etc/systemd/system/iot-edge@.service` (kopia `edge/systemd/iot-edge@.service`) |
| Broker MQTT | Mosquitto, port 1883, użytkownicy `edge` (źródła), `z2m` (Zigbee2MQTT), `laptop` (serwer) |
| Kolejka brokera | `/etc/mosquitto/conf.d/mosquitto-kolejka.conf` |
| Zigbee | Zigbee2MQTT jako usługa systemd, tematy `zigbee2mqtt/<nazwa>` |
| Szkic Arduino | `edge/arduino/iot_a1/iot_a1.ino` |

## Podłączenie czujników

| Urządzenie (`id` w rejestrze) | Podłączenie | Źródło | Wielkości |
| --- | --- | --- | --- |
| `dht22-gpio17` (DHT22) | GPIO17, sterownik IIO (`dtoverlay=dht11,gpiopin=17`) | `file` | `temperature`, `humidity` co 10 s |
| `am2302-gpio5` (AM2302) | GPIO5, sterownik IIO (`dtoverlay=dht11,gpiopin=5`) | `file` | `temperature`, `humidity` co 10 s |
| `kontaktron-gpio27` (drzwi) | GPIO27 do GND, wewnętrzny pull-up | `gpio` | `door_closed` (stan, każda zmiana) |
| `sen0159-a1` (SEN0159 / MG-811) | Arduino A0, zasilanie grzałki 7–12 V z zewnątrz | `serial` | `co2_voltage` [V], `co2` [ppm] co 5 s |
| `yl83-a1` (YL-83, deszcz) | Arduino A1 (AO), D2 (DO), zasilanie z D7 na czas odczytu | `serial` | `rain_level` [%], `rain` (stan); zmiany + co 5 min |
| `powietrze_aqara` | Zigbee | `mqtt` | temperatura, wilgotność, TVOC, jakość powietrza, bateria, łącze |
| `okno_samjin` | Zigbee | `mqtt` | `contact_closed` (okno), temperatura, bateria, łącze |
| `mmwave_zym100` (radar) | Zigbee | `mqtt` | `presence`, `target_distance`, `illuminance`, łącze |
| `pir_sonoff` | Zigbee | `mqtt` | `occupancy`, bateria, łącze |
| `ds18b20-*` | GPIO4 (1-Wire) | `file` | wyłączony (`enabled: false`) |
| `bariera-gpio22` | GPIO22 | `gpio` | wyłączona (`enabled: false`) |

Elementy wykonawcze (wentylator, alarm okna) nie są podłączone; sterowanie jest symulowane po stronie serwera
(patrz [Sterowanie](#sterowanie)).

## Instalacja

```bash
sudo apt install -y git python3-venv python3-gpiozero python3-lgpio python3-yaml mosquitto mosquitto-clients
git clone https://github.com/MrSnake2002/IoT_RasberyArduino_pro.git ~/iot
cd ~/iot/edge
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
cp config/edge.env.example config/edge.env && chmod 600 config/edge.env   # hasło użytkownika MQTT edge
sudo cp systemd/iot-edge@.service /etc/systemd/system/
sudo cp config/mosquitto-kolejka.conf /etc/mosquitto/conf.d/
sudo systemctl daemon-reload
sudo systemctl restart mosquitto
sudo systemctl enable --now iot-edge@file iot-edge@gpio iot-edge@serial iot-edge@mqtt
```

Konfiguracja systemu poza repozytorium:

- `/boot/firmware/config.txt`: `dtoverlay=dht11,gpiopin=17`, `dtoverlay=dht11,gpiopin=5`
  (oraz `dtoverlay=w1-gpio` dla DS18B20),
- użytkownicy i hasła Mosquitto (`edge`, `z2m`, `laptop`) oraz ACL,
- Zigbee2MQTT z koordynatorem ZBDongle-P.

Plik usługi zakłada użytkownika `michal` i katalog `/home/michal/iot`.

## Aktualizacja

Zmiany kodu i rejestru trafiają na RPi przez `git pull`, po którym usługi źródeł są restartowane:

```bash
cd ~/iot && git pull && cd edge
.venv/bin/python -m iot_edge.registry                 # walidacja rejestru (błędy z numerem wpisu)
sudo systemctl restart iot-edge@file iot-edge@gpio iot-edge@serial iot-edge@mqtt
systemctl --no-pager status 'iot-edge@*'
```

Wystarczy restart usługi źródła, którego dotyczy zmiana. Po restarcie każde źródło publikuje `online`.
Dodatkowe kroki zależnie od zmienionego pliku:

| Zmiana | Wymagany krok |
| --- | --- |
| `edge/requirements.txt` | `.venv/bin/pip install -r requirements.txt` |
| `edge/systemd/iot-edge@.service` | `sudo cp systemd/iot-edge@.service /etc/systemd/system/ && sudo systemctl daemon-reload`, restart usług |
| `edge/config/mosquitto-kolejka.conf` | `sudo cp config/mosquitto-kolejka.conf /etc/mosquitto/conf.d/ && sudo systemctl restart mosquitto` |
| `edge/config/edge.env.example` (nowa zmienna) | dopisanie zmiennej do `config/edge.env` |
| `edge/arduino/...` | wgranie szkicu na Arduino |

`edge.env` jest poza repozytorium, więc `git pull` go nie zmienia.

## Kontrola działania

```bash
systemctl --no-pager status 'iot-edge@*' mosquitto zigbee2mqtt
journalctl -u iot-edge@serial -n 50 --no-pager      # ostatnie wpisy jednej usługi
journalctl -u 'iot-edge@*' -f                        # wszystkie źródła na żywo
```

Podgląd wiadomości na brokerze:

```bash
mosquitto_sub -h localhost -u edge -P '<hasło>' -t 'iot/v1/#' -v                 # pomiary
mosquitto_sub -h localhost -u edge -P '<hasło>' -t 'iot/v1/+/+/status' -v        # online/offline źródeł
mosquitto_sub -h localhost -u edge -P '<hasło>' -t 'iot/meta/v1/#' -v            # opisy urządzeń
mosquitto_sub -h localhost -u edge -P '<hasło>' -t 'zigbee2mqtt/#' -v            # surowe dane Zigbee
```

Podgląd rekordów jednego źródła bez wysyłania do brokera (usługa źródła musi być zatrzymana, bo port
szeregowy może otworzyć tylko jeden proces):

```bash
cd ~/iot/edge
sudo systemctl stop iot-edge@serial
set -a; . config/edge.env; set +a
.venv/bin/python -m iot_edge.run serial --dry-run
sudo systemctl start iot-edge@serial
```

Stan sprzętu:

```bash
vcgencmd get_throttled        # 0x0 = zasilanie w porządku
vcgencmd measure_temp
free -h; df -h /
timedatectl                   # „System clock synchronized: yes”
```

## Rejestr urządzeń

- **Wyłączenie czujnika**: `enabled: false` we wpisie i restart usługi źródła; dane w bazie zostają.
- **DS18B20**: sonda na GPIO4 z `dtoverlay=w1-gpio`; sondy na magistrali widać w `/sys/bus/w1/devices/`.
  Wpis `ds18b20-{dir}` tworzy osobne urządzenie dla każdej sondy.
- **Nowe urządzenie Zigbee**: po sparowaniu w Zigbee2MQTT polecenie
  `.venv/bin/python -m iot_edge.registry zigbee` (z wczytanym `edge.env`) wypisuje gotowy wpis YAML.
  Po dodaniu wpisu i restarcie `iot-edge@mqtt` serwer nie wymaga zmian: czujnik pojawia się na pulpicie
  i, jeśli mierzy wielkość mierzoną też przez inne czujniki, trafia do fuzji.

## Arduino

- Szkic `edge/arduino/iot_a1/iot_a1.ino`, płytka Arduino Mega 2560, 115200 bodów.
- Co 5 s wysyła linię `A1,<seq>,<millis>,<co2_raw>,<rain_raw>,<rain_do>` (wartości ADC 0–1023, mediana z 15 próbek).
- Czujnik deszczu jest zasilany z D7 tylko na czas odczytu.
- Port na RPi: `/dev/serial/by-id/*Arduino*` (nazwa niezależna od kolejności podłączenia USB).
- Wgrywanie szkicu wymaga zatrzymania `iot-edge@serial`, bo port może otworzyć tylko jeden proces.
- Podgląd surowych linii (przy zatrzymanym `iot-edge@serial`):
  `.venv/bin/python -m serial.tools.miniterm /dev/serial/by-id/*Arduino* 115200`.
- Otwarcie portu resetuje Arduino; `seq` zaczyna się wtedy od 0, a RPi wykrywa reset po spadku `millis()`.

### Kalibracja CO₂ (MG-811 / SEN0159)

Napięcie czujnika MG-811 maleje logarytmicznie ze wzrostem stężenia CO₂, a moduł SEN0159 wzmacnia je 8,5 razy.
Kanał `co2` wpisu `sen0159-a1` przelicza napięcie wzorem z biblioteki DFRobot:

```text
log10(ppm) = (V/8.5 − V400) / (dV / (log10(400) − 3)) + log10(400)
```

- `V400` – napięcie czujnika (po podzieleniu przez 8,5) przy 400 ppm (świeże powietrze),
- `dV` – spadek tego napięcia przy 1000 ppm (w bibliotece DFRobot 0,030 V).

Rejestr zawiera wartości `V400 = 0.3059`, `dV = 0.030`. Kanał `co2_voltage` jest zapisywany zawsze,
więc kalibrację można wykonać także na danych już zebranych. Procedura:

1. **Wygrzewanie**: czujnik zasilany (grzałka 7–12 V) co najmniej 24–48 h; po odłączeniu zasilania kilka godzin.
2. **Punkt 400 ppm**: 20–30 min na świeżym powietrzu (otwarte okno, bez ludzi w pobliżu). Średnie napięcie
   z tego okresu:

   ```sql
   SELECT round(avg(value_num)::numeric, 4) AS v, round((avg(value_num) / 8.5)::numeric, 4) AS v400, count(*)
   FROM measurements
   WHERE device_id = 'sen0159-a1' AND quantity = 'co2_voltage'
     AND ts BETWEEN '2026-11-08 12:00+01' AND '2026-11-08 12:30+01';
   ```

3. **Spadek dV**: z miernikiem referencyjnym przy ok. 1000 ppm, `dV = V400 − V_1000/8.5`. Bez miernika
   referencyjnego pozostaje wartość z karty katalogowej (0,030), co daje dokładność rzędu kilkuset ppm,
   przy wiarygodnym trendzie i przekroczeniach progów.
4. **Wpisanie**: w wyrażeniu kanału `co2` zmierzone `V400` zastępuje `0.3059`, a `dV` zastępuje `0.030`;
   potem walidacja rejestru i restart `iot-edge@serial`.
5. **Weryfikacja**: na świeżym powietrzu `co2` ok. 400–450 ppm. Wartości poniżej 400 ppm dostają flagę
   `out_of_range` (status `suspect`), co zwykle oznacza niewygrzany czujnik albo za niskie `V400`.

Napięcie czujnika dryfuje, więc punkt 400 ppm wymaga okresowego powtarzania.

## Sterowanie

Sterowanie jest symulowane: serwer publikuje polecenia na `iot/cmd/v1/pokoj/wentylator`
i `iot/cmd/v1/pokoj/alarm_okna`, a odpowiada na nie usługa `actuator-sim` na serwerze.

Kod źródła `serial` obsługuje prawdziwe wyjścia: wpis `sen0159-a1` ma `actuators: {wentylator: F, alarm_okna: B}`,
więc polecenie trafia do Arduino jako linia `C,<id>,<kod>,<1|0>`, a odpowiedź `K,<id>,<kod>,<1|0>` jest
potwierdzeniem. Obecny szkic tych linii nie obsługuje (D8/D9 nie są podłączone). Podłączenie przekaźnika
wymaga obsługi `C,...` w szkicu (ustawienie pinu i odesłanie `K,...`) oraz wyłączenia `actuator-sim`
na serwerze, żeby polecenie nie było potwierdzane dwukrotnie.

## Mosquitto

- Konfiguracja: `/etc/mosquitto/mosquitto.conf` i `/etc/mosquitto/conf.d/*.conf`; hasła w pliku `password_file`,
  uprawnienia w pliku `acl_file`.
- `persistence true` zapewnia, że kolejka dla serwera przetrwa restart RPi.
- `max_queued_messages 100000` (ok. 2 doby przerwy) ustawia `edge/config/mosquitto-kolejka.conf`.
- Zmiana hasła: `sudo mosquitto_passwd /etc/mosquitto/<plik_haseł> <użytkownik>`, restart Mosquitto
  i nowe hasło w `server/.env` (użytkownik `laptop`) albo `edge.env` (użytkownik `edge`).
- Użytkownik `laptop` czyta `iot/v1/#` i `iot/ack/#` oraz publikuje `iot/cmd/#` i `iot/ack/#`.
- Log: `journalctl -u mosquitto -n 50 --no-pager`.

## Diagnostyka

| Objaw | Przyczyna / sprawdzenie |
| --- | --- |
| Brak nowych danych z żadnego czujnika | dostępność RPi (`ping 192.168.0.181`), stan `mosquitto`; na serwerze `docker compose logs --tail 50 ingest` |
| Adapter `offline` w aplikacji | `systemctl status iot-edge@<źródło>`, `journalctl -u iot-edge@<źródło> -n 50` |
| Usługa restartuje się w pętli | `journalctl -u iot-edge@<źródło> -n 100`: zwykle błąd w `devices.yaml` (`python -m iot_edge.registry`) albo złe hasło w `edge.env` |
| Brak danych z Arduino | `ls /dev/serial/by-id/`, port zajęty przez inny proces (`sudo lsof /dev/ttyACM0`), kabel USB |
| Brak danych z DHT22/AM2302 | `ls /sys/bus/iio/devices/`, `cat /sys/bus/iio/devices/iio:device*/name` (`dht11@11`, `dht11@5`); pojedyncze błędy odczytu są normalne, źródło ponawia odczyt 3 razy |
| Brak danych z Zigbee | `systemctl status zigbee2mqtt`, `mosquitto_sub ... -t 'zigbee2mqtt/#'`; rozładowana bateria (anomalia `battery`) |
| Kontaktron nie reaguje | `pinctrl get 27`, połączenie GPIO27–GND |
| Niestabilne CO₂ | zasilanie grzałki 7–12 V, wspólna masa z Arduino, wygrzanie czujnika |
| Brak danych po przerwie serwera | `ingest` odbiera zaległe wiadomości z kolejki stopniowo; powyżej limitu kolejki najstarsze są tracone |
| Nieaktualny status `offline` po usuniętym adapterze | usunięcie wiadomości retained: `mosquitto_pub -u edge -P '<hasło>' -r -n -t 'iot/v1/pokoj/<nazwa>-adapter/status'` |

Usługi `iot-edge@*`, `mosquitto` i `zigbee2mqtt` startują automatycznie po restarcie RPi.
Wyłączenie zasilania bez `sudo poweroff` grozi uszkodzeniem karty SD.
