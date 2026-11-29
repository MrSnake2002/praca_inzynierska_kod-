
// linia: A1,<seq>,<millis>,<co2_raw>,<rain_raw>,<rain_do> @115200

const uint8_t PIN_CO2 = A0;            // wyjście analogowe SEN0159
const uint8_t PIN_RAIN = A1;           // AO modułu YL-83
const uint8_t PIN_RAIN_DO = 2;         // DO modułu YL-83 
const uint8_t PIN_RAIN_PWR = 7;        // zasilanie YL-83
const int RAIN_PWR_SETTLE_MS = 50;     // czas na ustabilizowanie po włączeniu zasilania
const unsigned long PERIOD_MS = 5000;  // co ile wysyłać linię

const int SAMPLES = 15;                // liczba próbek do mediany 
const int SAMPLE_DELAY_MS = 20;        // 15 x 20 ms = 0,3 s na kanał

unsigned long seq = 0;
unsigned long lastSend = 0;

int readMedian(uint8_t pin) {
  int v[SAMPLES];
  analogRead(pin);                    
  for (int i = 0; i < SAMPLES; i++) { v[i] = analogRead(pin); delay(SAMPLE_DELAY_MS); }
  for (int i = 1; i < SAMPLES; i++) {  
    int k = v[i], j = i - 1;
    while (j >= 0 && v[j] > k) { v[j + 1] = v[j]; j--; }
    v[j + 1] = k;
  }
  return v[SAMPLES / 2];
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_RAIN_PWR, OUTPUT);
  digitalWrite(PIN_RAIN_PWR, LOW);
  pinMode(PIN_RAIN_DO, INPUT);
}

void loop() {
  unsigned long now = millis();
  if (now - lastSend < PERIOD_MS) return;
  lastSend = now;

  unsigned long t = millis();          // czas pomiaru 
  digitalWrite(PIN_RAIN_PWR, HIGH);
  delay(RAIN_PWR_SETTLE_MS);
  int rainRaw = readMedian(PIN_RAIN);
  int rainDo = digitalRead(PIN_RAIN_DO);
  digitalWrite(PIN_RAIN_PWR, LOW);
  int co2Raw = readMedian(PIN_CO2);

  Serial.print("A1,"); Serial.print(seq++);
  Serial.print(','); Serial.print(t);
  Serial.print(','); Serial.print(co2Raw);
  Serial.print(','); Serial.print(rainRaw);
  Serial.print(','); Serial.println(rainDo);
}
