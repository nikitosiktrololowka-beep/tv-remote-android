# TV Remote — Universal Android TV remote (PC + Android APK + ESP32 IR)

**Умный пульт для Android TV / Google TV**: управляй телевизором с браузера
на ПК или с телефона через APK, работающий полностью автономно (без ПК).
Дополнительно умеет управлять TV по ИК через встроенный пульт **M5StickC Plus2**
(ESP32) по Bluetooth.

The project is a bilingual (RU/EN) self-contained remote for Android TV / Google TV.

---

## Что внутри / What's inside

| Путь / Path | Что это / What it is |
|---|---|
| `tv_server.py` | Python-сервер + веб-интерфейс (порт 5000), поиск ТВ по mDNS/ADB, управление, трансляция кадра |
| `tv-control.apk` | Автономный APK-пульт для Android (свой ADB-клиент, без ПК), раздел ESP32 по Bluetooth |
| `tv-control-android/` | Исходники APK (Java + WebView + assets/index.html) |
| `m5stickc-fw/TVRemote_M5/` | Прошивка M5StickC Plus2: Bluetooth SPP → ИК (NEC), без экрана и зуммера |
| `platform-tools/` | ADB-бинарники для Windows (используются сервером) |

---

## Быстрый старт / Quick start

### 1. Сервер на ПК / PC server

```bash
# Windows
python tv_server.py

# Linux / macOS / Termux
TERMUX=1 python tv_server.py   # мобильный режим, порт 5001
```

Открой **http://localhost:5000** (или IP ПК:5000 с телефона).

- Сервер сам найдёт ТВ по mDNS (`_adb._tcp`, `_androidtvremote2._tcp`,
  `_googlecast._tcp` и др.), покажет реальные имена и адреса.
- Для управления по ADB на ТВ включи: *Настройки → Для разработчиков →
  USB-отладка* (+ *Сетевая отладка / ADB по Wi-Fi*).
- Раздел **Трансляция** показывает один кадр с экрана ТВ
  (кнопка «Показать кадр»), сохраняет в `screenshots/`.

Зависимости: Python 3.8+, `pip install zeroconf` (для mDNS-поиска).
Если `zeroconf` не установлен, сервер откатывается на скан порта 5555.

### 2. APK на телефон / APK on phone

1. Скопируй `tv-control.apk` на телефон и установи
   (разреши установку из неизвестных источников).
2. Запусти «TV Remote».
3. Вкладка **Устройства → Сканировать сеть** — найдутся только настоящие
   ТВ (mDNS + проверка ADB).
4. Выбери ТВ, подтверди на его экране окно «Разрешить отладку» (при первом разе).

APK работает **автономно**: свой ADB-клиент, прямое соединение с ТВ по Wi-Fi
(порт 5555), ПК не нужен.

### 3. M5StickC Plus2 (опционально, ИК-пульт)

Файл: `m5stickc-fw/TVRemote_M5/TVRemote_M5.ino` + README рядом.

```text
Телефон (APK) ──Bluetooth SPP──> M5StickC Plus2 ──ИК (NEC, GPIO 19)──> ТВ
```

- Прошивается в Arduino IDE: ядро **esp32 by Espressif** + библиотека
  **Arduino-IRremote**.
- Плата: `M5Stick-C` / `M5StickC`; после прошивки ESP32 виден как
  `TV-Remote-M5` (пароль сопряжения обычно `1234`).
- Экран и зуммер не используются; питание — от USB-порта ТВ.
- Полные шаги, список команд и подбор NEC-кодов под свою модель ТВ —
  в `m5stickc-fw/TVRemote_M5/README.md`.

---

## Команды пульта / Remote commands

| Команда / Command | Действие / Action |
|---|---|
| `power_on` / `power_off` | Вкл / Выкл (умное включение, не переключает обратно) |
| `power_toggle` | Переключить питание |
| `reboot` | Перезагрузка ТВ |
| `home`, `back`, `menu` | Домой / Назад / Меню |
| `up`, `down`, `left`, `right`, `ok` | Навигация |
| `volume_up` / `volume_down` / `mute` | Громкость / Без звука |
| `channel=5`, ... | Переключение канала (цифры) |
| `open=<package>` | Открыть приложение (напр. `com.google.android.youtube`) |
| `spam` | 15× кнопка питания (тест) |

Для ESP32 (Bluetooth) те же команды идут по SPP и переводятся в NEC-импульсы.

---

## Сборка APK из исходников / Building the APK

Исходники в `tv-control-android/`. Сборка без Android Studio (build-tools + JDK):

```bash
# 1. Java → classes
javac --release 8 -encoding UTF-8 \
  -classpath "%LOCALAPPDATA%\Android\Sdk\platforms\android-13\android.jar" \
  -d build-tmp\classes app\src\main\java\ru\tvcontrol\app\*.java

# 2. DEX
d8.bat --release --lib android.jar --output build-tmp build-tmp\classes\ru\tvcontrol\app\*.class

# 3. Ресурсы
aapt2 compile --dir app\src\main\res -o build-tmp\res.zip
aapt2 link -o build-tmp\base.apk -I android.jar --manifest app\src\main\AndroidManifest.xml build-tmp\res.zip

# 4. Вложить classes.dex и assets/index.html в base.apk (zip add)

# 5. Выравнивание + подпись
zipalign -p 4 build-tmp\base.apk tv-control.apk
apksigner sign --ks debug.keystore --ks-pass pass:android ...
```

Готовый APK лежит в корне: `tv-control.apk` (подписан debug-ключом, ставится
на Redmi 15C и любой Android 6+).

---

## Требования / Requirements

- **PC server**: Python 3.8+, `pip install zeroconf` (опционально), ADB
  (в `platform-tools/`), Wi-Fi одна сеть с ТВ.
- **APK**: Android 6.0+ (minSdk 23, targetSdk 33), Wi-Fi, Bluetooth (для ESP32).
- **M5StickC Plus2**: Arduino IDE, ядро `esp32`, библиотека `Arduino-IRremote`.

---

## Безопасность / Notes

- На ТВ должна быть включена отладка — это стандартный путь ADB.
- Чёрный кадр во время видео на Дом.ру-плеере — это защита HDCP;
  она не обходится (по закону и здравому смыслу), показывается честное
  предупреждение.

---

## Лицензия / License

MIT — см. [LICENSE](LICENSE). 2026, домашний проект для управления собственным ТВ.

## English / Description (EN)

**TV Remote** is a self-hosted Android TV remote:

- **PC web server** (`tv_server.py`) — finds your TV over mDNS/ADB, shows real
  TV names, sends key events, captures a single screen frame.
- **Standalone APK** (`tv-control.apk`) — works without a PC, has its own ADB
  client, finds TVs over mDNS + port-5555 check, optional Bluetooth control of
  an **M5StickC Plus2** that blinks IR NEC codes at the TV.
- **M5 stick firmware** in `m5stickc-fw/TVRemote_M5/` — screen-less, silent
  (no buzzer), powered from the TV USB, commands arrive over Bluetooth SPP.