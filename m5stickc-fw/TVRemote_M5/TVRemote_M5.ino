/*
 * TV Remote M5StickC Plus2 — бесэкранный ИК-пульт по Bluetooth SPP.
 *
 * M5StickC Plus2 питается от USB-порта ТВ, лежит рядом с ТВ,
 * встроенный ИК-диод (GPIO 19) направлен на приёмник ТВ.
 * Телефон (APK «TV Remote») подключается по Bluetooth и шлёт
 * текстовые команды: power_on, volume_up, channel=5, ok, home...
 * Прошивка превращает их в NEC-импульсы через Arduino-IRremote.
 *
 * Экран и зуммер НЕ используются (питание от USB ТВ, ничего не пищит,
 * ничего не светится — только ИК). Библиотека M5 не нужна.
 *
 * Зависимости (Arduino IDE):
 *   - ядро: esp32 by Espressif Systems (Board: M5Stick-C / M5StickC / ESP32 Dev, 240MHz)
 *   - BluetoothSerial — встроено в ядро ESP32
 *   - Arduino-IRremote от ArminJo (https://github.com/Arduino-IRremote/Arduino-IRremote)
 *
 * Коды NEC ниже — по умолчанию для Android TV/ТВ боксов (addr 0x03, как у многих
 * пультов). Если ТВ не реагирует — подбери адрес и коды для своей модели:
 * см. README и раздел NEC_TABLE.
 */

#include <BluetoothSerial.h>
#include <IRremote.hpp>

// ИК-передатчик M5StickC Plus2 — GPIO 19 (см. доки M5: IR NEC example).
#define IR_TX_PIN 19

BluetoothSerial SerialBT;

// Управление ответом по BT. Если телефон ждёт PING → "PONG".
static const char BT_NAME[] = "TV-Remote-M5";

// ---------------------------------------------------------------------------
// Таблица NEC-команд.
// Для большинства Android TV пультов: address 0x03, команды стандартного
// remote. Если пульт твоего ТВ другой — поменяй строки ниже (addr, cmd).
// Чтобы узнать свои коды: Arduino-IRremote пример ReceptionTester +
// любой ИК-пульт от ТВ (модуль ИК-приёмника на GPIO 2).
// ---------------------------------------------------------------------------
struct NecCmd { const char* name; uint32_t addr; uint32_t cmd; };
//                 имя (из телефона)          addr    cmd (NEC)
NecCmd NEC_TABLE[] = {
  { "power_on",     0x03, 0x0B },   // кнопка ВКЛ
  { "power_off",    0x03, 0x0B },   // большинство ТВ: та же кнопка (toggle)
  { "power_toggle", 0x03, 0x0B },
  { "home",         0x03, 0x3F },
  { "back",         0x03, 0x14 },
  { "menu",         0x03, 0x0D },
  { "up",           0x03, 0x12 },
  { "down",         0x03, 0x11 },
  { "left",         0x03, 0x60 },
  { "right",        0x03, 0x61 },
  { "ok",           0x03, 0x1C },
  { "volume_up",    0x03, 0x10 },
  { "volume_down",  0x03, 0x0E },
  { "mute",         0x03, 0x0F },
  { "source",       0x03, 0x54 },
  { "apps",         0x03, 0x15 },
  { "channel_up",   0x03, 0x40 },
  { "channel_down", 0x03, 0x41 },
};
const int NEC_COUNT = sizeof(NEC_TABLE) / sizeof(NecCmd);

void sendNec(uint32_t addr, uint32_t cmd) {
  // 1 повторение: короткие импульсы, чтобы ТВ среагировал мгновенно.
  IrSender.sendNEC(addr, cmd, 1);
  delay(40);
  IrSender.sendNEC(addr, cmd, 1);
}

bool necByName(const String& name, uint32_t* addr, uint32_t* cmd) {
  for (int i = 0; i < NEC_COUNT; i++) {
    if (name == NEC_TABLE[i].name) {
      *addr = NEC_TABLE[i].addr;
      *cmd  = NEC_TABLE[i].cmd;
      return true;
    }
  }
  return false;
}

// Разбор канала: "channel=5" → ЦИФРЫ 0-9 и PAUSE.
void sendChannel(int ch) {
  SerialBT.println("OK ch=" + String(ch));
  char buf[8];
  itoa(ch, buf, 10);
  for (char* p = buf; *p; p++) {
    uint32_t cmd = 0x00; // NEC цифры: 0=0x19, 1=0x01..9=0x09 (зависит от пульта)
    switch (*p) {
      case '0': cmd = 0x19; break;
      case '1': cmd = 0x01; break;
      case '2': cmd = 0x02; break;
      case '3': cmd = 0x03; break;
      case '4': cmd = 0x04; break;
      case '5': cmd = 0x05; break;
      case '6': cmd = 0x06; break;
      case '7': cmd = 0x07; break;
      case '8': cmd = 0x08; break;
      case '9': cmd = 0x09; break;
    }
    IrSender.sendNEC(0x03, cmd, 1);
    delay(120); // задержка между цифрами, как у пульта
  }
}

void handleLine(const String& line) {
  String s = line;
  s.trim();
  if (s.length() == 0) return;

  SerialBT.println("R:" + s);

  if (s == "PING") { SerialBT.println("PONG"); return; }
  if (s == "bt_status" || s == "status") { SerialBT.println("READY"); return; }

  // channel=5
  if (s.startsWith("channel=")) {
    String num = s.substring(8);
    num.trim();
    if (num.length() > 0 && num.toInt() >= 0 && num.toInt() <= 999) {
      sendChannel(num.toInt());
      return;
    }
  }

  uint32_t addr, cmd;
  if (necByName(s, &addr, &cmd)) {
    sendNec(addr, cmd);
    SerialBT.println("OK");
    return;
  }

  SerialBT.println("ERR unknown:" + s);
}

void setup() {
  // Никакого экрана и зуммера — M5.begin() НЕ вызывается.
  Serial.begin(115200);

  // ИК
  IrSender.begin(DISABLE_LED_FEEDBACK);
  IrSender.setSendPin(IR_TX_PIN);

  // Bluetooth SPP
  SerialBT.begin(BT_NAME);
}

void loop() {
  if (SerialBT.available()) {
    static String buf;
    while (SerialBT.available()) {
      char c = (char)SerialBT.read();
      if (c == '\n') { handleLine(buf); buf = ""; }
      else if (c != '\r') buf += c;
    }
  }
  delay(5);
}