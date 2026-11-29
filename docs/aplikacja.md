# Aplikacja webowa

Aplikacja pokazuje dane z czujników, wyniki analityki (fuzja, anomalie, prognozy) i pozwala sterować
symulowanymi elementami wykonawczymi. Działa w przeglądarce, bez instalacji.

- Adres: <http://localhost:8080> na serwerze, z innego urządzenia w tej samej sieci `http://<adres-serwera>:8080`.
- Uruchamia się razem z serwerem (`docker compose up -d --build` w `server/`, patrz [serwer.md](serwer.md)).
- Nie wymaga logowania (system pracuje w sieci lokalnej, patrz ograniczenia w [`server/README.md`](../server/README.md#ograniczenia)).
- Dane odświeżają się cyklicznie: Sterowanie co 3 s, Pulpit, Odrzucone i Adaptery co 10 s, Wykresy, Zdarzenia
  i Anomalie co 30 s. Gdy karta przeglądarki jest ukryta, odpytywanie jest wstrzymane, a po powrocie dane
  są pobierane od razu.
- Technologia: React + Vite + TypeScript, wykresy Recharts, serwowana przez nginx (kontener `web`).
  nginx przekazuje `/api` do kontenera `api`, więc przeglądarka łączy się z jednym adresem.

## Widoki

### Pulpit

Karta dla każdego urządzenia z ostatnią wartością każdej wielkości.

- **Karty fuzji** (`fusion-<lokalizacja>`, wyróżnione, na początku) pokazują wynik połączenia czujników
  z niepewnością (±) i flagami, np. „odrzucono: dht22-gpio17”, „pominięto (anomalia): …”, „tylko jeden czujnik”,
  „czujniki niezgodne”, „filtr wystartował od nowa”. Zawierają też obecność, potrzebę wietrzenia i stan powietrza.
- **Jakość**: plakietka `suspect` / `bad` przy wartości (np. poza zakresem z rejestru); po najechaniu widać flagi.
- **Wiek pomiaru** w prawej kolumnie. Wiersz jest wyszarzony, gdy wartość jest nieaktualna: pomiary
  starsze niż 15 min, stany i zdarzenia starsze niż doba, bateria i jakość łącza starsze niż 6 h.
- **Kliknięcie wiersza** otwiera widok Wykresy z tą wielkością.
- **⚙ na karcie** otwiera ustawienia zapisywane w bazie (analityka stosuje je w następnym cyklu):
  - na karcie fuzji: które czujniki biorą udział w fuzji każdej wielkości,
  - na karcie urządzenia: udział w fuzji i metody wykrywania anomalii dla każdej wielkości. Wyłączona metoda
    nie zapisuje anomalii, więc też nie wyklucza odczytów z fuzji.
- Średnia ważona (`srednia-<lokalizacja>`, punkt odniesienia dla filtru Kalmana) jest widoczna tylko na wykresach.

### Wykresy

Wykres przedstawia jedną wielkość w jednym pomieszczeniu ze wszystkimi czujnikami, które ją mierzą, razem z fuzją.

- **Zakres** (wspólny dla wszystkich wykresów) i przedział agregacji: 1 h (surowe pomiary), 6 h (1 min),
  24 h (5 min), 7 dni (1 h), 30 dni (1 dzień).
- **+ Dodaj wykres** dodaje panel; lista nad panelem zmienia pomieszczenie i wielkość, ✕ usuwa panel.
  Panele układają się w dwie kolumny na szerokim ekranie i w jedną na wąskim. Układ jest zapamiętywany w przeglądarce.
- **Legenda**: kliknięcie ukrywa lub pokazuje czujnik. Fuzja to gruba linia w kolorze akcentu.
- **Linia przerywana**: interpolacja przez długą przerwę w danych (dłuższą niż 5 typowych odstępów czujnika).
- **Pasmo min–max**: gdy widoczny jest jeden czujnik, a dane są agregowane.
- **Pasy w kolorze czujnika**: czas trwania epizodów anomalii.
- **Stany** (drzwi, okno, obecność, deszcz) są rysowane schodkowo: stan trwa do następnej zmiany.
- **Prognoza**: na wykresie fuzji temperatury i wilgotności przerywane linie na końcu (metody naiwna, liniowa
  i Holta na 15, 30 i 60 min) z pasmem przedziału 95% metody Holta. Pod wykresem tabela trafności: liczba prognoz,
  MAE, RMSE, obciążenie i pokrycie przedziału 95% (po upływie pierwszego horyzontu).
- Wykres „Powietrze” (`ventilation_state`) pokazuje kody stanów 0–3 z nazwami na osi i w podpowiedzi:
  ok, wietrz, pilnie wietrz, wietrzenie trwa.

### Sterowanie

Wentylator i alarm okna są symulowane przez usługę `actuator-sim`, która zachowuje się jak prawdziwe urządzenie
(subskrybuje polecenia MQTT i odsyła potwierdzenie).

- **Urządzenia (symulacja)**: karta wentylatora i alarmu okna ze stanem (włączony / wyłączony / brak danych),
  ostatnim odebranym komunikatem (temat MQTT, treść, reguła, powód), potwierdzeniem i czasem odpowiedzi.
  Przyciski **Włącz / Wyłącz** wysyłają polecenie ręczne, po którym reguły tego elementu czekają 30 min.
  Przyciski są zablokowane do zapisania polecenia, więc podwójne kliknięcie daje jedno polecenie.
- **Reguły**: włączenie/wyłączenie reguły i tryb wentylacji:
  - wentylacja CO₂ (`co2_ventilation` → wentylator): włączenie przy CO₂ ≥ 1000 ppm (reaktywny) albo także przy
    prognozie przekroczenia w ciągu 15 min (predykcyjny, domyślny), gdy ktoś jest w pokoju, a okno jest zamknięte;
    wyłączenie poniżej 900 ppm, gdy nikogo nie ma albo okno jest otwarte,
  - deszcz przy otwartym oknie (`rain_window` → alarm okna).
  Drugi tryb wentylacji jest liczony „w cieniu”: decyzja jest zapisywana, ale nie wysyłana.
- **Zalecenia**: porady bez elementu wykonawczego, np. „pusty pokój od 15 min, wyłącz światło” albo
  „temperatura spadła o 2 °C od otwarcia okna, zamknij okno”.
- **Historia komunikatów**: ostatnie 100 poleceń z czasem, urządzeniem, poleceniem, źródłem (reguła / ręczne),
  powodem i statusem (czeka na wysłanie, wysłane, potwierdzone, odrzucone, cień, przeterminowane).
  Decyzje w cieniu są wyróżnione kursywą.

### Zdarzenia

Zmiany stanu i zdarzenia z ostatnich 24 godzin, od najnowszych: drzwi, okno, obecność, ruch, deszcz.

### Anomalie

Epizody anomalii z ostatnich 7 dni: urządzenie, wielkość, czas trwania, metoda, wartość z najgorszego odczytu
i wynik względem progu. Kliknięcie wiersza otwiera wykres z zaznaczonym epizodem.

| Metoda | Znaczenie |
| --- | --- |
| Poza zakresem (`range`) | wartość fizycznie niemożliwa (np. wilgotność > 100%) |
| Skok (`spike`) | zmiana szybsza niż możliwa w pomieszczeniu |
| `zscore` | wartość odstająca od mediany z ostatniej godziny |
| Zablokowany (`stuck`) | brak jakiejkolwiek zmiany przez 2 h (albo radar „obecny” przez całą dobę) |
| Brak danych (`missing`) | czujnik milczy dłużej niż zwykle |
| Dryf (`drift`) | czujnik powoli odjeżdża od fuzji (CUSUM) |
| Bateria (`battery`) | bateria Zigbee poniżej 20% |
| Łącze (`link`) | jakość łącza Zigbee poniżej 30 |
| Spójność (`consistency`) | czujniki sobie przeczą, np. PIR widzi ruch, a radar nikogo; CO₂ rośnie w pustym, zamkniętym pokoju |

Odczyty z epizodów (poza `missing`, `battery`, `link`) są pomijane w fuzji i prognozach. Progi i szczegóły:
[`server/README.md`](../server/README.md#analityka-wykrywanie-anomalii).

### Odrzucone

Ostatnie (do 200) wiadomości odrzucone przez `ingest` przy walidacji, od najnowszych. U góry podsumowanie według
rodzaju błędu: niepoprawny JSON, temat niezgodny z rekordem, rekord niezgodny ze schematem. Kliknięcie wiersza
pokazuje treść wiadomości. Wpisy w tym widoku zwykle wskazują na błąd we wpisie rejestru urządzeń na RPi.

### Adaptery

Stan online/offline usług źródeł na RPi (`file`, `gpio`, `serial`, `mqtt`) z wiadomości status MQTT.
`offline` przychodzi także jako Last Will, gdy proces zakończy się bez pożegnania (awaria, utrata sieci).
Diagnostyka: [rpi.md](rpi.md#diagnostyka).

## Interpretacja typowych sytuacji

- **Czujnik nie ma karty na pulpicie**: pulpit pokazuje urządzenia z pomiarami z ostatnich 24 h; przyczyny
  wskazują widoki Adaptery i Odrzucone.
- **Wartość jest wyszarzona**: pomiar jest nieaktualny; widok Anomalie pokazuje wtedy `missing`.
- **Flaga fuzji „odrzucono: …”**: czujnik w tym cyklu nie zgadzał się z pozostałymi (bramka χ²). Pojedyncze
  odrzucenia są normalne, stałe oznaczają przesunięty czujnik (zob. `drift`).
- **„Brak połączenia z API”**: kontener `api` lub `db` nie działa ([serwer.md](serwer.md#diagnostyka)).

## Kod aplikacji

Serwer deweloperski z przeładowaniem po zmianie (Node.js 20+, działające API na porcie 8000):

```bash
cd server/web
npm install
npm run dev      # http://localhost:5173
npm test         # vitest
npx tsc --noEmit # kontrola typów
```

| Plik (`server/web/src/`) | Zawartość |
| --- | --- |
| `App.tsx` | nawigacja między widokami |
| `Dashboard.tsx`, `SensorSettings.tsx` | Pulpit i ustawienia ⚙ |
| `Chart.tsx`, `series.ts`, `Forecast.tsx` | Wykresy, przetwarzanie szeregów, prognozy i tabela trafności |
| `Control.tsx` | Sterowanie |
| `Events.tsx`, `Anomalies.tsx`, `Rejected.tsx`, `Adapters.tsx` | pozostałe widoki |
| `api.ts` | wywołania REST API i typy danych |
| `format.ts` | nazwy wielkości, jednostki, formatowanie liczb i czasu, opisy flag |
| `usePolling.ts` | cykliczne odświeżanie danych z pauzą w ukrytej karcie |
