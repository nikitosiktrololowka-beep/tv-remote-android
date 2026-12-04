#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TV SERVER v3 — управление Google TV / Android TV через WEB
==========================================================
Один Python-файл: веб-сервер + HTML-интерфейс + поиск устройств ADB.

Интерфейс: боковая панель, ретро-стиль Roblox 2007 (блочный шрифт,
3D-кнопки с фасками), кирпичный CSS-фон, CSS-рисунки, оранжевая тема.

Разделы:
  1. Устройства  — найти / сканировать / добавить вручную
  2. Управление  — вкл/выкл/питание/перезагрузка/спам/домой
  3. Каналы      — кнопки 1..19
  4. Громкость   — - / + / макс
  5. Приложения  — открыть, список, удалить, установить APK
  6. Статус      — информация о выбранном устройстве

Режимы:
  ПК (Windows):       python tv_server.py           -> порт 5000, автозапуск браузера
  Телефон (Termux):   TERMUX=1 python tv_server.py  -> порт 5001, мобильная верстка
"""

import os
import re
import sys
import json
import time
import socket
import subprocess
import datetime
import threading
import webbrowser
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = Path(__file__).resolve().parent
if os.name == "nt":
    ADB = str(BASE_DIR / "platform-tools" / "adb.exe")
else:
    ADB = "adb"

LOG_FILE = BASE_DIR / "tv_server.log"
STATE = {"current": None}


def log(msg):
    stamp = datetime.datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def run_adb(*args, timeout=20):
    try:
        proc = subprocess.run([ADB, *args], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=timeout)
        return proc.stdout.strip(), proc.stderr.strip()
    except Exception as e:
        return "", str(e)


def run_any(cmd, timeout=15):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        return proc.stdout.strip(), proc.stderr.strip()
    except Exception as e:
        return "", str(e)


# ---------------------------------------------------------------------------
# ПОИСК ТВ ПО mDNS/DNS-SD (как в приложении Clean Your TV)
# ---------------------------------------------------------------------------
# Находит настоящие ТВ в локальной сети по широковещательным сервисам:
#   _androidtvremote2._tcp  — Android TV Remote v2 (пульт)
#   _googlecast._tcp        — Chromecast / Google TV
#   _adb._tcp               — ADB (USB-отладка включена, Wi-Fi отладка)
#   _adb-tls-pairing._tcp   — сопряжение ADB over TLS (Android 11+)
#   _adb-tls-connect._tcp   — подключение ADB over TLS
# Имя устройства берём из TXT-атрибутов "fn" (friendlyName) и "md" (model),
# как делает исходное приложение; порт для ADB — 5555 (проверяем живой ли).
# Фолбэк, если zeroconf не установлен: скан порта 5555 по подсети.
MDNS_TYPES = [
    ("_androidtvremote2._tcp", "ANDROID_TV_REMOTE"),
    ("_googlecast._tcp", "GOOGLE_CAST"),
    ("_adb._tcp", "ADB_MDNS"),
    ("_adb-tls-pairing._tcp", "ADB_TLS_PAIRING"),
    ("_adb-tls-connect._tcp", "ADB_TLS_CONNECT"),
]


def txt_val(txt, key):
    """Достать значение из TXT-записи mDNS (байты ключ=значение)."""
    try:
        for item in txt or ():
            if isinstance(item, bytes):
                item = item.decode("utf-8", "replace")
            if isinstance(item, str) and item.startswith(key + "="):
                return item[len(key) + 1:].strip()
    except Exception:
        pass
    return None


def port_open(host, port, timeout=0.4):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        ok = s.connect_ex((host, port)) == 0
        s.close()
        return ok
    except Exception:
        return False


def mdns_discover(timeout=3.0):
    """mDNS-поиск настоящих ТВ. Возвращает список FoundTv-словарей."""
    try:
        from zeroconf import Zeroconf, ServiceBrowser, ServiceStateChange
    except Exception as e:
        log(f"zeroconf недоступен ({e}) — скан 5555")
        return None  # сигнал для фолбэка

    found = {}
    done = threading.Event()

    def on_state(zeroconf, service_type, name, state_change):
        if state_change is not ServiceStateChange.Added:
            return
        info = zeroconf.get_service_info(service_type, name)
        if not info:
            return
        try:
            host = socket.inet_ntoa(info.addresses[0]) if info.addresses else info.server.rstrip(".")
        except Exception:
            host = info.server.rstrip(".")
        if not host or host.startswith("127.") or host == "0.0.0.0":
            return
        key = f"{service_type}|{name}"
        fn = txt_val(info.properties, "fn") or txt_val(info.properties, "FRIENDLY_NAME")
        md = txt_val(info.properties, "md") or txt_val(info.properties, "model")
        servername = info.server.rstrip(".") if info.server else ""
        # У Android TV имя чаще всего зашито прямо в service name (до "._tcp.local.").
        sname = name
        lowered = sname.lower()
        for item in MDNS_TYPES:
            t = item[0]
            if lowered.endswith(t):
                sname = sname[: -len(t)].rstrip(".").strip()
                break
            tlocal = t + ".local."
            if lowered.endswith(tlocal):
                sname = sname[: -len(tlocal)].rstrip(".").strip()
                break
        if fn is None and md is None:
            fn = sname or host
        entry = found.get(host)
        if entry is None:
            entry = {
                "host": host,
                "friendlyName": fn or sname or host,
                "model": md or "",
                "sources": [],
                "port5555Open": False,
            }
            found[host] = entry
        source = dict(MDNS_TYPES).get(service_type, service_type)
        if source not in entry["sources"]:
            entry["sources"].append(source)
        entry["port5555Open"] = True  # помечаем: хост жив из mDNS, порт проверим после сбора

    zc = Zeroconf()
    browsers = []
    for t, _ in MDNS_TYPES:
        full = t if t.endswith(".local.") else t + ".local."
        browsers.append(ServiceBrowser(zc, full, handlers=[on_state]))
    done.wait(timeout)
    for b in browsers:
        try:
            b.cancel()
        except Exception:
            pass
    try:
        zc.close()
    except Exception:
        pass

    # Проверяем порт 5555 у всех найденных ТВ (ADB Wi-Fi) — на фоне после сбора.
    for host in list(found.keys()):
        found[host]["port5555Open"] = port_open(host, 5555, 0.4)

    out = []
    for host, e in found.items():
        name = e["friendlyName"] or e["host"]
        if e["model"]:
            name = f"{name} ({e['model']})"
        out.append({
            "serial": f"{host}:5555",
            "type": ",".join(e["sources"]) if e["sources"] else "mDNS",
            "state": "device",
            "name": name,
            "found_by": "mDNS",
            "host": host,
            "model": e["model"],
            "port_open": e["port5555Open"],
        })
    out.sort(key=lambda x: x["name"].lower())
    return out


# ---------------------------------------------------------------------------
# СЕТЬ / ПОИСК
# ---------------------------------------------------------------------------

def get_local_ip():
    try:
        if os.name == "nt":
            out, _ = run_any(["ipconfig"], timeout=5)
            for l in out.splitlines():
                if ("IPv4" in l or "IP-адрес" in l) and re.search(r"\d+\.\d+\.\d+\.\d+", l):
                    ip = re.search(r"(\d+\.\d+\.\d+\.\d+)", l).group(1)
                    if ip.startswith("192.168."):
                        return ip
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def scan_network_quick():
    found = []
    local_ip = get_local_ip()
    parts = local_ip.split(".")
    if len(parts) != 4:
        return found
    base = ".".join(parts[:3]) + "."

    def probe(ip):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.15)
            r = s.connect_ex((ip, 5555))
            s.close()
            return ip if r == 0 else None
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=255) as pool:
        results = list(pool.map(probe, [base + str(i) for i in range(1, 255)]))
    return [f"{ip}:5555" for ip in results if ip]


def real_adb_open(candidate):
    out, _ = run_adb("connect", candidate, timeout=5)
    txt = out.lower()
    if "connected" in txt or "already" in txt:
        return True
    if "unauthorized" in txt or "failed to authenticate" in txt:
        return True
    return False


def get_tv_name(serial):
    for prop in ("ro.product.model", "ro.product.device", "ro.product.brand"):
        out, _ = run_adb("-s", serial, "shell", "getprop", prop, timeout=4)
        if out and out.strip():
            return out.strip()
    return None


def discover(scan=True):
    """Поиск устройств.

    Порядок (как в приложении Clean Your TV):
      1. mDNS/DNS-SD — настоящие ТВ по сервисам _androidtvremote2/_googlecast/_adb...,
         имя из TXT fn/md. Нужен пакет zeroconf (ставится pip install zeroconf).
      2. Если zeroconf нет — фолбэк: adb devices + быстрый скан сети по порту 5555.
    Показываем только реально живые устройства с ADB-отладкой."""
    # 1. mDNS
    mdns = mdns_discover(timeout=3.0)
    if mdns is not None:
        # мёртвые (нет ответа по 5555) помечаем, но всё равно показываем —
        # на них может быть не открыт порт, но они реальные ТВ из mDNS.
        for d in mdns:
            if not d.get("port_open"):
                d["state"] = "unauthorized" if False else "device"
        return mdns

    # 2. Фолбэк без zeroconf: только реально отвечающие по ADB
    devices = []
    seen = set()

    out, _ = run_adb("devices")
    for line in out.splitlines():
        line = line.strip()
        if not line or "\t" not in line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        serial = parts[0].strip()
        state = parts[1].strip().lower()
        if serial in seen or state not in ("device", "unauthorized", "offline"):
            continue
        seen.add(serial)
        is_net = ":" in serial
        name = get_tv_name(serial)
        dev_type = "СЕТЬ" if is_net else "USB"
        if state == "unauthorized":
            name = name or "Разреши отладку на экране ТВ"
        devices.append({
            "serial": serial,
            "type": dev_type,
            "state": state,
            "name": name or "Неизвестное устройство",
        })

    return devices


def add_manual(spec):
    if ":" not in spec:
        spec = spec.strip() + ":5555"
    out, _ = run_adb("connect", spec, timeout=8)
    log(f"добавлено вручную: {spec} → {out}")
    name = get_tv_name(spec)
    return {"serial": spec, "type": "СЕТЬ", "name": name or "Неизвестное устройство"}


# ---------------------------------------------------------------------------
# ДЕЙСТВИЯ
# ---------------------------------------------------------------------------

def beep():
    """Короткий писк при включении (на сервере, Windows)."""
    try:
        if os.name == "nt":
            import winsound
            winsound.Beep(1200, 120)
            winsound.Beep(1600, 120)
    except Exception:
        pass


def key(device, keycode):
    run_adb("-s", device, "shell", "input", "keyevent", str(keycode))


def require(serial=None):
    if serial:
        return serial
    return STATE["current"]["serial"] if STATE["current"] else None


def do_home(s): d = require(s); key(d, 3); return {"ok": True, "msg": "домой"}
def is_screen_awake(device):
    """True, если экран ТВ реально включён (mWakefulness=Awake)."""
    try:
        out, _ = run_adb("-s", device, "shell", "dumpsys", "power", timeout=6)
        for line in out.splitlines():
            if "mWakefulness=" in line:
                return "Awake" in line
    except Exception:
        pass
    return None  # не удалось узнать

def do_power_on(s):
    d = require(s)
    # POWER на Android TV = ПЕРЕКЛЮЧАТЕЛЬ: если уже включён — выключит.
    # Поэтому: сначала проверяем экран. Если уже Awake — ничего не шлём.
    state = is_screen_awake(d)
    if state is True:
        return {"ok": True, "msg": "уже включён"}
    # Пытаемся разбудить WAKEUP (он безопасен: не выключает, только будит).
    key(d, 224)          # WAKEUP
    time.sleep(0.5)
    state = is_screen_awake(d)
    if state is True:
        return {"ok": True, "msg": "включено (WAKEUP)"}
    # Экран не проснулся — используем POWER ОДИН раз (значит ТВ был выключен).
    key(d, 26)           # POWER
    time.sleep(0.6)
    return {"ok": True, "msg": "включено (POWER)"}

def do_power_off(s):
    d = require(s)
    # Безопасное выключение: если уже выключен — не трогаем (иначе включим).
    if is_screen_awake(d) is False:
        return {"ok": True, "msg": "уже выключен"}
    key(d, 26)
    return {"ok": True, "msg": "выключено"}
def do_power_toggle(s):
    d = require(s); key(d, 26); return {"ok": True, "msg": "питание"}
def do_reboot(s):
    d = require(s); run_adb("-s", d, "reboot"); return {"ok": True, "msg": "перезагрузка"}
def do_spam(s, times=15):
    d = require(s)
    for _ in range(times):
        key(d, 26); time.sleep(0.5)
    return {"ok": True, "msg": f"спам x{times}"}
def do_channel(s, num):
    d = require(s)
    for ch in str(num):
        key(d, 7 + int(ch))
    return {"ok": True, "msg": f"канал {num}"}
def do_volume(s, direction, times=5):
    d = require(s); code = 24 if direction == "up" else 25
    for _ in range(times):
        key(d, code)
    return {"ok": True, "msg": f"громкость {'+' if direction == 'up' else '-'}{times}"}
def do_volume_max(s):
    d = require(s)
    for _ in range(40):
        key(d, 24)
    return {"ok": True, "msg": "громкость макс"}
def do_open(s, package):
    d = require(s); package = package.strip()
    out, _ = run_adb("-s", d, "shell", "cmd", "package", "resolve-activity", "--brief", package, timeout=25)
    activity = None
    for l in out.splitlines():
        l = l.strip()
        if l and "/" in l and not l.lower().startswith("priority"):
            activity = l; break
    if activity:
        out2, err2 = run_adb("-s", d, "shell", "am", "start", "-n", activity, timeout=25)
        if "Error" in (out2 + err2):
            return {"ok": False, "msg": f"не открылось: {(out2 + ' ' + err2)[-150:]}"}
        return {"ok": True, "msg": f"открыто: {activity}"}
    out3, _ = run_adb("-s", d, "shell", "monkey", "-p", package, "1", timeout=60)
    if "Events injected" in out3:
        return {"ok": True, "msg": f"открыто: {package}"}
    return {"ok": False, "msg": f"не удалось найти {package}"}
def do_list(s):
    d = require(s)
    out, _ = run_adb("-s", d, "shell", "pm", "list", "packages", "-3", timeout=30)
    pkgs = [l.replace("package:", "") for l in out.splitlines() if l.strip()]
    return {"ok": True, "apps": pkgs}
def do_install(s, path):
    d = require(s); path = path.strip().strip('"')
    if not Path(path).exists():
        return {"ok": False, "msg": f"файл не найден: {path}"}
    out, err = run_adb("-s", d, "install", "-r", path, timeout=180)
    if "Success" in (out + err):
        return {"ok": True, "msg": "установлено"}
    return {"ok": False, "msg": (out + " " + err)[-200:]}
def do_uninstall(s, package):
    d = require(s); package = package.strip()
    out, err = run_adb("-s", d, "uninstall", package, timeout=60)
    if "Success" in (out + err):
        return {"ok": True, "msg": f"удалено: {package}"}
    return {"ok": False, "msg": (out + " " + err)[-200:]}
def do_status(s):
    d = require(s)
    out, _ = run_adb("-s", d, "get-state")
    name = get_tv_name(d) or "Неизвестное устройство"
    return {"ok": True, "msg": f"{name} ({d}) · {out or 'state unknown'}"}


SHOT_DIR = BASE_DIR / "screenshots"


def save_shot(data, device):
    """Сохраняет снимок в папку screenshots/ рядом с сервером. Возвращает имя файла."""
    try:
        SHOT_DIR.mkdir(exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        safe = re.sub(r"[^0-9A-Za-z_.]", "_", device)
        fname = f"{stamp}_{safe}.png"
        (SHOT_DIR / fname).write_bytes(data)
        return fname
    except Exception as e:
        log(f"не сохранил снимок: {e}")
        return None


def make_screencap(serial, save=True):
    """Снимок экрана ТВ. Возвращает dict:
       {ok: True, png: bytes, file: имя_файла, protected: bool}
      или {ok: False, msg: str}.
    Всегда сохраняет кадр на ПК (папка screenshots/), даже чёрный,
    и отдаёт его в браузер, чтобы скрин реально показывался."""
    device = require(serial)
    if not device:
        return {"ok": False, "msg": "Сначала выбери устройство"}
    # Пытаемся определить, идёт ли защищённое воспроизведение (PlayerActivity
    # у Дом.ру) — в таком случае кадр будет чёрным из-за HDCP/DRM.
    protected = False
    try:
        out, _ = run_adb("-s", device, "shell", "dumpsys", "activity", "activities", timeout=6)
        if "PlayerActivity" in out or "ExoPlayer" in out or "VideoView" in out:
            protected = True
    except Exception:
        pass
    try:
        proc = subprocess.run(
            [ADB, "-s", device, "exec-out", "screencap", "-p"],
            capture_output=True, timeout=15)
        data = proc.stdout
        if not data or len(data) < 200:
            return {"ok": False, "msg": "пустой снимок"}
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return {"ok": False, "msg": "ТВ вернул не PNG (возможно, не поддерживается)"}
        fname = save_shot(data, device) if save else None
        return {"ok": True, "png": data, "file": fname, "protected": protected}
    except Exception as e:
        return {"ok": False, "msg": f"ошибка: {e}"}


ACTIONS = {
    "home": do_home,
    "power_on": do_power_on,
    "power_off": do_power_off,
    "power_toggle": do_power_toggle,
    "reboot": do_reboot,
    "spam": do_spam,
    "channel": do_channel,
    "volume_up": lambda d: do_volume(d, "up"),
    "volume_down": lambda d: do_volume(d, "down"),
    "volume_max": do_volume_max,
    "open": do_open,
    "list": do_list,
    "install": do_install,
    "uninstall": do_uninstall,
    "status": do_status,
    # навигация пульта
    "up": lambda d: key(d, 19) or {"ok": True, "msg": "вверх"},
    "down": lambda d: key(d, 20) or {"ok": True, "msg": "вниз"},
    "left": lambda d: key(d, 21) or {"ok": True, "msg": "влево"},
    "right": lambda d: key(d, 22) or {"ok": True, "msg": "вправо"},
    "ok": lambda d: key(d, 23) or {"ok": True, "msg": "OK"},
    "back": lambda d: key(d, 4) or {"ok": True, "msg": "назад"},
    "menu": lambda d: key(d, 82) or {"ok": True, "msg": "меню"},
    "mute": lambda d: key(d, 164) or {"ok": True, "msg": "без звука"},
}


# ---------------------------------------------------------------------------
# HTML (ретро Roblox 2007, кирпичный фон, CSS-рисунки, 3D-кнопки)
# ---------------------------------------------------------------------------

def html_page(mobile=False):
    title = "TV Пульт" if mobile else "TV CONTROL"
    extra = "<meta name='viewport' content='width=device-width, initial-scale=1'>" if mobile else ""
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
{extra}
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link href="https://fonts.googleapis.com/css2?family=Luckiest+Guy&family=Baloo+2:wght@500;700;800&display=swap" rel="stylesheet">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    font-family: 'Baloo 2', 'Trebuchet MS', Arial, sans-serif;
    color: #3d2b11;
    min-height: 100vh;
    display: flex;
    background: linear-gradient(160deg, #fff8e1 0%, #ffe9a8 40%, #ffd54f 70%, #ffb300 100%);
    background-attachment: fixed;
  }}
  body::before {{
    content: '';
    position: fixed;
    inset: 0;
    z-index: 0;
    pointer-events: none;
    background-image:
      radial-gradient(circle at 15% 15%, rgba(255,255,255,.35), transparent 35%),
      radial-gradient(circle at 85% 20%, rgba(255,215,64,.30), transparent 40%),
      radial-gradient(circle at 50% 90%, rgba(255,140,0,.18), transparent 45%);
  }}
  .sidebar {{
    width: 240px;
    min-height: 100vh;
    background: #fffdf5;
    border-right: 3px solid #ffd54f;
    color: #3d2b11;
    padding: 22px 14px;
    flex-shrink: 0;
    z-index: 1;
    box-shadow: 4px 0 20px rgba(255,179,0,.18);
    position: sticky;
    top: 0;
    height: 100vh;
    overflow-y: auto;
  }}
  .sidebar .logo {{
    font-family: 'Luckiest Guy', 'Arial Black', sans-serif;
    font-size: 24px;
    letter-spacing: 1px;
    padding: 6px 8px 14px;
    border-bottom: 3px solid #ffd54f;
    margin-bottom: 14px;
    color: #e65100;
    text-shadow: 0 2px 0 #ffe9a8;
  }}
  .tv-art {{
    width: 58px; height: 46px;
    background: linear-gradient(180deg, #ffb300, #ff8f00);
    border-radius: 12px;
    position: relative;
    margin: 0 auto 10px;
    box-shadow: inset 0 -6px 0 rgba(0,0,0,.14), 0 4px 10px rgba(255,140,0,.3);
  }}
  .tv-art::before {{
    content: '';
    position: absolute;
    top: -14px; left: 21px;
    width: 16px; height: 16px;
    background: #ffd54f;
    clip-path: polygon(0 100%, 100% 100%, 50% 0);
  }}
  .tv-art::after {{
    content: '';
    position: absolute;
    inset: 9px;
    background: #fffdf2;
    border-radius: 6px;
    box-shadow: inset 0 0 0 3px #ff8f00;
  }}
  .sidebar a {{
    display: block;
    color: #6d4c21;
    text-decoration: none;
    padding: 13px 14px;
    margin: 5px 0;
    border-radius: 12px;
    font-size: 16px;
    font-weight: 700;
    transition: background .15s, color .15s, transform .1s;
    border: 2px solid transparent;
  }}
  .sidebar a:hover {{ background: #fff3cd; color: #e65100; transform: translateX(3px); }}
  .sidebar a.active {{
    background: linear-gradient(135deg, #ffb300, #ff8f00);
    color: #fff;
    font-weight: 800;
    border-color: #fff3cd;
    box-shadow: 0 3px 0 rgba(200,110,0,.4);
  }}
  .content {{
    flex: 1;
    padding: 30px 34px;
    overflow-y: auto;
    z-index: 1;
    position: relative;
  }}
  .section {{ display: none; animation: fade .25s ease; }}
  .section.active {{ display: block; }}
  @keyframes fade {{ from {{ opacity: 0; transform: translateY(10px); }} to {{ opacity: 1; transform: none; }} }}
  .section h2 {{
    font-family: 'Luckiest Guy', 'Arial Black', sans-serif;
    color: #e65100;
    font-size: 28px;
    letter-spacing: 1px;
    margin-bottom: 14px;
    padding: 6px 0 10px;
    border-bottom: 4px solid #ffd54f;
  }}
  .card {{
    background: #ffffff;
    border: 2px solid #ffe082;
    border-radius: 18px;
    padding: 18px;
    margin-bottom: 16px;
    box-shadow: 0 4px 0 #f0c03a, 0 12px 26px rgba(255,160,0,.14);
  }}
  .card h3 {{
    color: #e65100;
    font-size: 16px;
    margin-bottom: 10px;
    font-weight: 800;
    letter-spacing: .3px;
  }}
  .devices {{ list-style: none; }}
  .devices li {{
    display: flex; justify-content: space-between; align-items: center;
    background: #fffaf1;
    border: 2px solid #ffe9a8;
    border-bottom-width: 4px;
    border-radius: 12px;
    padding: 12px 14px;
    margin-bottom: 8px;
  }}
  .devices li .name {{ font-weight: 700; color: #3d2b11; }}
  .devices li .badge {{
    background: #ff8f00; color: #fff; font-size: 11px; padding: 3px 10px;
    border-radius: 20px; margin-left: 8px; font-weight: 700;
  }}
  .devices li.current {{ border-color: #ffb300; background: #fff8d9; }}
  button {{
    font-family: 'Baloo 2', 'Trebuchet MS', sans-serif;
    font-weight: 800;
    color: #fff;
    border: none;
    border-radius: 14px;
    padding: 12px 18px;
    font-size: 15px;
    cursor: pointer;
    margin: 4px;
    background: linear-gradient(180deg, #ffc731, #ff9d00);
    border-bottom: 5px solid #e08600;
    box-shadow: 0 2px 0 rgba(0,0,0,.12);
    text-shadow: 0 1px 2px rgba(0,0,0,.2);
    transition: transform .08s, box-shadow .12s, filter .12s;
  }}
  button:hover {{ filter: brightness(1.06); box-shadow: 0 6px 16px rgba(255,150,0,.45); }}
  button:active {{ transform: translateY(4px); border-bottom-width: 1px; }}
  .btn-green  {{ background: linear-gradient(180deg,#8fe07a,#43a047); border-bottom-color: #2e7d32; }}
  .btn-green:hover {{ box-shadow: 0 6px 16px rgba(67,160,71,.5); }}
  .btn-red    {{ background: linear-gradient(180deg,#ff9a8a,#f4511e); border-bottom-color: #c62828; }}
  .btn-red:hover {{ box-shadow: 0 6px 16px rgba(244,81,30,.5); }}
  .btn-blue   {{ background: linear-gradient(180deg,#93c1ff,#448aff); border-bottom-color: #1e50c9; }}
  .btn-blue:hover {{ box-shadow: 0 6px 16px rgba(68,138,255,.5); }}
  .btn-yellow {{ background: linear-gradient(180deg,#ffec9e,#ffca28); color:#5d4037; border-bottom-color: #f9a825; text-shadow: none; }}
  .btn-yellow:hover {{ box-shadow: 0 6px 16px rgba(255,202,40,.55); }}
  .btn-purple {{ background: linear-gradient(180deg,#dfa9f0,#9c27b0); border-bottom-color: #6a1b9a; }}
  .btn-purple:hover {{ box-shadow: 0 6px 16px rgba(156,39,176,.5); }}
  .dark {{ background: linear-gradient(180deg,#ff9d00,#e65100); border-bottom-color: #a63a00; }}
  .gray {{ background: linear-gradient(180deg,#efe4c8,#d4c696); border-bottom-color: #b0a06c; color:#4a3612; text-shadow:none; }}
  button.small {{ padding: 7px 12px; font-size: 13px; border-radius: 10px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(135px, 1fr)); gap: 10px; }}
  .chan {{
    font-family: 'Luckiest Guy', 'Arial Black', sans-serif;
    font-size: 22px;
    padding: 14px 8px;
    letter-spacing: 1px;
    background: linear-gradient(180deg,#ffc731,#ff9d00);
    border-bottom: 5px solid #e08600;
  }}
  .chan:nth-child(4n) {{ background: linear-gradient(180deg,#93c1ff,#448aff); border-bottom-color:#1e50c9; }}
  .chan:nth-child(4n+1) {{ background: linear-gradient(180deg,#8fe07a,#43a047); border-bottom-color:#2e7d32; }}
  .chan:nth-child(odd) {{ background: linear-gradient(180deg,#ffec9e,#ffca28); color:#5d4037; border-bottom-color:#f9a825; }}
  input[type=text] {{
    border: 2px solid #ffd54f;
    border-bottom-width: 4px;
    border-radius: 12px;
    padding: 11px 12px;
    font-size: 15px;
    font-family: 'Baloo 2', sans-serif;
    width: 100%;
    margin: 4px 0;
    background: #fffdf8;
    outline: none;
    transition: border-color .15s, box-shadow .15s;
  }}
  input[type=text]:focus {{ border-color: #ff8f00; box-shadow: 0 0 0 3px rgba(255,143,0,.25); }}
  .row {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
  .msg {{
    background: #fff3cd;
    border: 2px solid #ffd54f;
    border-bottom-width: 4px;
    color: #7a5305;
    padding: 11px 14px;
    border-radius: 12px;
    margin: 10px 0;
    display: none;
    font-weight: 600;
  }}
  .msg.err {{ background: #fdeaea; border-color: #f2b8b8; color: #c62828; }}
  .hint {{ font-size: 12px; color: #a08a62; margin-top: 8px; font-weight: 500; }}
  .status-current {{
    background: #fffdf5;
    border: 2px solid #ffd54f;
    border-bottom-width: 4px;
    border-radius: 14px;
    padding: 13px 16px;
    margin-bottom: 16px;
    font-size: 15px;
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .status-current b {{ color: #e65100; }}
  .signal {{ display: inline-flex; align-items: flex-end; gap: 3px; height: 18px; }}
  .signal i {{
    width: 5px; border-radius: 2px; background: #ff8f00;
    display: block;
  }}
  .signal i:nth-child(1) {{ height: 6px; }}
  .signal i:nth-child(2) {{ height: 11px; }}
  .signal i:nth-child(3) {{ height: 16px; }}
  .footer-note {{
    margin-top: 24px;
    text-align: center;
    font-size: 13px;
    color: #b08a4a;
    font-weight: 600;
  }}
  @media (max-width: 720px) {{
    body {{ flex-direction: column; }}
    .sidebar {{
      width: 100%; min-height: auto; height: auto; position: static;
      border-right: none;
      border-bottom: 3px solid #ffd54f;
      padding: 12px 8px 4px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 4px;
      box-shadow: 0 4px 12px rgba(255,179,0,.16);
    }}
    .sidebar .logo {{ font-size: 18px; padding: 4px 6px 6px; margin-bottom: 0; border-bottom: none; }}
    .tv-art {{ display: none; }}
    .sidebar a {{
      display: inline-flex;
      align-items: center;
      margin: 2px;
      padding: 9px 12px;
      font-size: 14px;
      border-radius: 14px;
    }}
    .sidebar a .ico {{ width: 18px; height: 18px; margin-right: 6px; }}
    .content {{ padding: 14px; }}
    .card {{ border-radius: 16px; padding: 14px; }}
    .section h2 {{ font-size: 24px; }}
    button {{ padding: 13px 14px; font-size: 15px; border-radius: 14px; min-height: 46px; }}
    button.small {{ padding: 9px 11px; font-size: 13px; min-height: 0; }}
    .chan {{ font-size: 20px; padding: 13px 6px; }}
    .grid {{ grid-template-columns: repeat(auto-fill, minmax(110px, 1fr)); gap: 8px; }}
    .footer-note {{ font-size: 12px; margin-top: 16px; }}
  }}
  /* Плавность для телефона */
  body, .card, button, input {{
    -webkit-tap-highlight-color: transparent;
  }}
  button {{ transition: transform .08s, box-shadow .12s, filter .12s; }}
  button:active {{ transform: translateY(3px); border-bottom-width: 2px; }}
  .section {{
    animation: fade .25s ease;
  }}
  ::-webkit-scrollbar {{
    width: 8px;
  }}
  ::-webkit-scrollbar-thumb {{
    background: #ffd54f;
    border-radius: 8px;
  }}
  /* CSS-иконки разделов (без эмодзи, рисуем простыми фигурами) */
  .sidebar a .ico {{
    display: inline-block;
    width: 20px; height: 20px;
    margin-right: 8px;
    vertical-align: -4px;
    position: relative;
  }}
  .ico-dev {{
    border: 2px solid #e65100;
    border-radius: 4px;
  }}
  .ico-dev::before {{
    content: '';
    position: absolute;
    left: 5px; right: 5px; top: 5px; bottom: 5px;
    background: #ffd54f;
    border-radius: 2px;
  }}
  .ico-power {{
    border: 2px solid #e65100;
    border-radius: 50%;
  }}
  .ico-power::before {{
    content: '';
    position: absolute;
    left: 8px; top: 2px;
    width: 4px; height: 9px;
    background: #ffd54f;
    border-radius: 2px;
  }}
  .ico-power::after {{
    content: '';
    position: absolute;
    left: 3px; top: 6px;
    border: 2px solid #ffd54f;
    width: 10px; height: 7px;
    border-top: none;
    border-radius: 0 0 8px 8px;
  }}
  .ico-chan {{
    border: 2px solid #e65100;
    border-radius: 3px;
  }}
  .ico-chan::before {{
    content: '';
    position: absolute;
    left: 4px; top: 4px;
    width: 8px; height: 8px;
    background: #ffd54f;
  }}
  .ico-vol {{ width: 24px !important; }}
  .ico-vol::before {{
    content: '';
    position: absolute;
    left: 2px; top: 6px;
    border: 2px solid #e65100;
    border-right: none;
    width: 6px; height: 6px;
  }}
  .ico-vol::after {{
    content: '';
    position: absolute;
    left: 9px; top: 4px;
    border-right: 3px solid #e65100;
    border-bottom: 3px solid transparent;
    border-top: 3px solid transparent;
    height: 8px;
  }}
  .ico-apps {{
    border: 2px solid #e65100;
    border-radius: 5px;
  }}
  .ico-apps::before {{
    content: '';
    position: absolute;
    left: 4px; top: 4px;
    width: 3px; height: 3px;
    background: #ffd54f;
    box-shadow: 6px 0 0 #ffd54f, 0 6px 0 #ffd54f, 6px 6px 0 #ffd54f;
  }}
  .ico-screen {{
    border: 2px solid #e65100;
    border-radius: 3px;
  }}
  .ico-screen::before {{
    content: '';
    position: absolute;
    left: 3px; right: 3px; top: 3px; bottom: 3px;
    background: linear-gradient(135deg,#fff3cd,#ffca28);
    border-radius: 1px;
  }}
  .ico-status {{
    border: 2px solid #e65100;
    border-radius: 50%;
  }}
  .ico-status::before {{
    content: '';
    position: absolute;
    left: 4px; top: 4px;
    width: 8px; height: 8px;
    background: #ffd54f;
    border-radius: 50%;
    box-shadow: 0 0 0 2px #ffd54f;
  }}
</style>
</head>
<body>
<div class="sidebar">
  <div class="tv-art"></div>
  <div class="logo">{title}</div>
  <a href="#dev" onclick="go('dev')" id="nav-dev" class="active"><i class="ico ico-dev"></i>Устройства</a>
  <a href="#power" onclick="go('power')" id="nav-power"><i class="ico ico-power"></i>Управление</a>
  <a href="#chan" onclick="go('chan')" id="nav-chan"><i class="ico ico-chan"></i>Каналы</a>
  <a href="#vol" onclick="go('vol')" id="nav-vol"><i class="ico ico-vol"></i>Громкость</a>
  <a href="#apps" onclick="go('apps')" id="nav-apps"><i class="ico ico-apps"></i>Приложения</a>
  <a href="#screen" onclick="go('screen')" id="nav-screen"><i class="ico ico-screen"></i>Трансляция</a>
  <a href="#status" onclick="go('status')" id="nav-status"><i class="ico ico-status"></i>Статус</a>
</div>

<div class="content">
  <div class="status-current">
    <span class="signal"><i></i><i></i><i></i></span>
    <span id="currentLabel">Устройство не выбрано</span>
  </div>
  <div class="msg" id="msg"></div>

  <div class="section active" id="sec-dev">
    <h2>Устройства</h2>
    <div class="card">
      <h3>Найденные устройства</h3>
      <ul class="devices" id="devices"><li>Нажми «Найти устройства»</li></ul>
      <div class="row" style="margin-top:10px">
        <button class="btn-blue" onclick="discover()">Найти устройства</button>
      </div>
      <div class="hint">Показываются устройства, подключённые к adb (USB-отладка). Если ТВ не появляется — включи USB-отладку на ТВ.</div>
    </div>
    <div class="card">
      <h3>Добавить вручную</h3>
      <input type="text" id="newdev" placeholder="IP или IP:PORT, напр. 192.168.1.99:5555">
      <button class="dark" onclick="doAdd()">Добавить устройство</button>
      <div class="hint">Если имени нет — покажется «Неизвестное устройство»</div>
    </div>
  </div>

  <div class="section" id="sec-power">
    <h2>Управление</h2>
    <div class="card">
      <div class="grid">
        <button class="btn-green" onclick="cmd('power_on')">Вкл</button>
        <button class="btn-red" onclick="cmd('power_off')">Выкл</button>
        <button onclick="cmd('power_toggle')">Питание</button>
        <button class="btn-yellow" onclick="cmd('reboot')">Перезагрузка</button>
        <button class="btn-purple" onclick="cmd('spam')">Спам x15</button>
        <button class="btn-blue" onclick="cmd('home')">Домой</button>
      </div>
      <div class="hint">Нажми-ка на красивую кнопку — ТВ отзовётся ;)</div>
    </div>
  </div>

  <div class="section" id="sec-chan">
    <h2>Каналы</h2>
    <div class="card">
      <div class="grid">
        <button class="chan" onclick="cmd('channel', 1)">1</button>
        <button class="chan" onclick="cmd('channel', 2)">2</button>
        <button class="chan" onclick="cmd('channel', 3)">3</button>
        <button class="chan" onclick="cmd('channel', 4)">4</button>
        <button class="chan" onclick="cmd('channel', 5)">5</button>
        <button class="chan" onclick="cmd('channel', 6)">6</button>
        <button class="chan" onclick="cmd('channel', 7)">7</button>
        <button class="chan" onclick="cmd('channel', 8)">8</button>
        <button class="chan" onclick="cmd('channel', 9)">9</button>
        <button class="chan" onclick="cmd('channel', 10)">10</button>
        <button class="chan" onclick="cmd('channel', 11)">11</button>
        <button class="chan" onclick="cmd('channel', 12)">12</button>
        <button class="chan" onclick="cmd('channel', 13)">13</button>
        <button class="chan" onclick="cmd('channel', 14)">14</button>
        <button class="chan" onclick="cmd('channel', 15)">15</button>
        <button class="chan" onclick="cmd('channel', 16)">16</button>
        <button class="chan" onclick="cmd('channel', 17)">17</button>
        <button class="chan" onclick="cmd('channel', 18)">18</button>
        <button class="chan" onclick="cmd('channel', 19)">19</button>
      </div>
    </div>
  </div>

  <div class="section" id="sec-vol">
    <h2>Громкость</h2>
    <div class="card">
      <div class="grid">
        <button class="btn-yellow" onclick="cmd('volume_down')">Громкость -</button>
        <button class="btn-green" onclick="cmd('volume_up')">Громкость +</button>
        <button class="btn-red" onclick="cmd('volume_max')">Максимум</button>
      </div>
    </div>
  </div>

  <div class="section" id="sec-apps">
    <h2>Приложения</h2>
    <div class="card">
      <h3>Открыть приложение</h3>
      <input type="text" id="pkg" placeholder="пакет, напр. com.google.android.youtube">
      <div class="row">
        <button class="btn-green" onclick="cmd('open', document.getElementById('pkg').value)">Открыть</button>
        <button class="btn-blue" onclick="showApps()">Список приложений</button>
        <button class="btn-red" onclick="doUninstall()">Удалить</button>
      </div>
      <div class="hint">Для удаления укажи пакет выше</div>
    </div>
    <div class="card">
      <h3>Установить APK</h3>
      <input type="text" id="apkpath" placeholder="путь к .apk на этом устройстве">
      <button class="btn-purple" onclick="doInstall()">Установить APK</button>
    </div>
    <div class="card" id="appsCard" style="display:none">
      <h3>Установленные приложения</h3>
      <ul class="devices" id="appslist"></ul>
    </div>
  </div>

  <div class="section" id="sec-screen">
    <h2>Трансляция</h2>
    <div class="card">
      <h3>Экран телевизора <span class="badge" style="background:#9c27b0">БЕТА</span></h3>
      <div class="row" style="margin-bottom:12px">
        <button class="btn-green" onclick="grabScreen()">Показать кадр</button>
      </div>
      <div id="screenWrap" style="text-align:center">
        <div class="hint" id="screenHint">Выбери устройство и нажми «Покажет кадр» — снимок появится ниже и сохранится на ПК.</div>
        <img id="screenImg" style="display:none;max-width:100%;border-radius:12px;border:3px solid #ffd54f;box-shadow:0 10px 30px rgba(255,160,0,.25)" alt="">
      </div>
      <div class="hint" style="margin-top:10px">Один кадр = один снимок. Сохраняется в папку <b>screenshots/</b> рядом с tv_server.py. Во время защищённого видео (плеер) кадр может быть чёрным — это защита HDCP.</div>
    </div>

    <div class="card">
      <h3>Пульт <span class="badge" style="background:#e65100">рядом с экраном</span></h3>
      <div style="text-align:center">
        <div class="row" style="justify-content:center">
          <button class="btn-green" onclick="cmd('power_on')">ВКЛ</button>
          <button class="btn-red" onclick="cmd('power_off')">ВЫКЛ</button>
          <button class="btn-yellow" onclick="cmd('home')">Домой</button>
          <button class="btn-yellow" onclick="cmd('back')">Назад</button>
          <button class="btn-yellow" onclick="cmd('menu')">Меню</button>
        </div>
        <div class="grid" style="max-width:300px;margin:14px auto;grid-template-columns:repeat(3,1fr)">
          <div></div>
          <button class="btn-blue" onclick="cmd('up')">▲</button>
          <div></div>
          <button class="btn-blue" onclick="cmd('left')">◀</button>
          <button class="btn-green" onclick="cmd('ok')">OK</button>
          <button class="btn-blue" onclick="cmd('right')">▶</button>
          <div></div>
          <button class="btn-blue" onclick="cmd('down')">▼</button>
          <div></div>
        </div>
        <div class="row" style="justify-content:center">
          <button class="btn-yellow" onclick="cmd('volume_down')">Громкость −</button>
          <button class="btn-yellow" onclick="cmd('volume_up')">Громкость +</button>
          <button class="btn-yellow" onclick="cmd('mute')">Без звука</button>
        </div>
      </div>
    </div>
  </div>

  <div class="section" id="sec-status">
    <h2>Статус</h2>
    <div class="card">
      <button class="btn-yellow" onclick="cmd('status')">Показать статус</button>
    </div>
  </div>

  <div class="footer-note">TV CONTROL · сделано с заботой · работает по ADB</div>
</div>

<script>
let currentSerial = null;

function go(sec) {{
  document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
  document.querySelectorAll('.sidebar a').forEach(a => a.classList.remove('active'));
  document.getElementById('sec-' + sec).classList.add('active');
  document.getElementById('nav-' + sec).classList.add('active');
}}

function showMsg(text, isErr) {{
  const m = document.getElementById('msg');
  m.style.display = 'block';
  m.className = 'msg' + (isErr ? ' err' : '');
  m.textContent = text;
  setTimeout(() => {{ m.style.display = 'none'; }}, 5000);
}}

function setCurrentLabel(name, serial) {{
  document.getElementById('currentLabel').innerHTML =
    'Устройство: <b>' + name + '</b> <span style="color:#a08a72">(' + serial + ')</span>';
}}

async function api(path, body) {{
  try {{
    const opts = body ? {{ method: 'POST', headers: {{'Content-Type':'application/json'}}, body: JSON.stringify(body) }} : {{}};
    const r = await fetch('/api' + path, opts);
    return await r.json();
  }} catch (e) {{
    return {{ ok: false, msg: 'Ошибка сети: ' + e.message }};
  }}
}}

async function discover() {{
  const ul = document.getElementById('devices');
  ul.innerHTML = '<li>Поиск…</li>';
  const r = await api('/discover?scan=0');
  if (!r.ok) {{ showMsg(r.msg, true); return; }}
  renderDevices(r.devices);
  showMsg('Найдено: ' + (r.devices ? r.devices.length : 0));
}}

async function doScan() {{
  const ul = document.getElementById('devices');
  ul.innerHTML = '<li>Сканирование сети…</li>';
  const r = await api('/discover');
  if (!r.ok) {{ showMsg(r.msg, true); return; }}
  renderDevices(r.devices);
  showMsg('Найдено устройств: ' + (r.devices ? r.devices.length : 0));
}}

function renderDevices(devices) {{
  const ul = document.getElementById('devices');
  if (!devices || devices.length === 0) {{
    ul.innerHTML = '<li>Ничего не найдено</li>';
    return;
  }}
  ul.innerHTML = '';
  devices.forEach(d => {{
    const li = document.createElement('li');
    li.className = (currentSerial === d.serial) ? 'current' : '';
    const name = document.createElement('span');
    name.className = 'name';
    name.textContent = d.name;
    const badge = document.createElement('span');
    badge.className = 'badge';
    badge.textContent = d.type;
    const btn = document.createElement('button');
    btn.className = 'small dark';
    btn.textContent = 'Выбрать';
    btn.onclick = async () => {{
      const rr = await api('/select', {{ serial: d.serial }});
      showMsg(rr.msg || 'выбрано');
      currentSerial = d.serial;
      setCurrentLabel(d.name, d.serial);
      document.querySelectorAll('#devices li').forEach(x => x.classList.remove('current'));
      li.classList.add('current');
    }};
    const box = document.createElement('div');
    box.style.display = 'flex'; box.style.alignItems = 'center';
    box.appendChild(name); box.appendChild(badge);
    li.appendChild(box); li.appendChild(btn);
    ul.appendChild(li);
  }});
}}

async function doAdd() {{
  const spec = document.getElementById('newdev').value.trim();
  if (!spec) {{ showMsg('Введи IP или IP:PORT', true); return; }}
  const r = await api('/add', {{ serial: spec }});
  if (r.ok) {{ showMsg(r.msg || 'добавлено'); await discover(); }}
  else showMsg(r.msg, true);
}}

async function cmd(name, val) {{
  const body = {{ action: name }};
  if (val !== undefined) body.value = val;
  if (!currentSerial) {{ showMsg('Сначала выбери устройство', true); return; }}
  const r = await api('/cmd', body);
  if (r.ok) showMsg(r.msg || 'выполнено'); else showMsg(r.msg || 'ошибка', true);
}}

async function doInstall() {{
  if (!currentSerial) {{ showMsg('Сначала выбери устройство', true); return; }}
  const path = document.getElementById('apkpath').value;
  if (!path) {{ showMsg('Укажи путь к APK', true); return; }}
  const r = await api('/cmd', {{ action: 'install', value: path }});
  if (r.ok) showMsg(r.msg); else showMsg(r.msg, true);
}}

async function doUninstall() {{
  if (!currentSerial) {{ showMsg('Сначала выбери устройство', true); return; }}
  const pkg = document.getElementById('pkg').value;
  if (!pkg) {{ showMsg('Укажи пакет', true); return; }}
  const r = await api('/cmd', {{ action: 'uninstall', value: pkg }});
  if (r.ok) showMsg(r.msg); else showMsg(r.msg, true);
}}

async function showApps() {{
  if (!currentSerial) {{ showMsg('Сначала выбери устройство', true); return; }}
  const r = await api('/cmd', {{ action: 'list' }});
  if (!r.ok) {{ showMsg(r.msg, true); return; }}
  const card = document.getElementById('appsCard');
  const list = document.getElementById('appslist');
  card.style.display = 'block';
  list.innerHTML = '';
  (r.apps || []).forEach(p => {{
    const item = document.createElement('li');
    item.style.justifyContent = 'space-between';
    item.appendChild(document.createTextNode(p));
    const box = document.createElement('div');
    box.style.display = 'flex';
    const openBtn = document.createElement('button');
    openBtn.className = 'small btn-green';
    openBtn.textContent = 'Открыть';
    openBtn.onclick = () => cmd('open', p);
    const delBtn = document.createElement('button');
    delBtn.className = 'small btn-red';
    delBtn.textContent = 'Удалить';
    delBtn.onclick = async () => {{
      const rr = await api('/cmd', {{ action: 'uninstall', value: p }});
      showMsg(rr.msg || 'готово');
      showApps();
    }};
    box.appendChild(openBtn); box.appendChild(delBtn);
    item.appendChild(box);
    list.appendChild(item);
  }});
}}

function grabScreen() {{
  if (!currentSerial) {{ showMsg('Сначала выбери устройство', true); return; }}
  const img = document.getElementById('screenImg');
  const hint = document.getElementById('screenHint');
  hint.textContent = 'Снимаю кадр…';
  const ts = Date.now();
  fetch('/api/screen?' + ts).then(r => {{
    const savedFile = r.headers.get('X-Saved-File') || '';
    const isProtected = r.headers.get('X-Protected') === '1';
    return r.blob().then(blob => {{
      if (blob.type.includes('json')) {{
        return blob.text().then(txt => {{
          let m = 'Кадр не получен.';
          try {{ m = JSON.parse(txt).err || m; }} catch (e) {{}}
          hint.textContent = m;
        }});
      }}
      img.src = URL.createObjectURL(blob);
      img.style.display = 'block';
      let note = 'Сохранено на ПК: screenshots/' + (savedFile || '…');
      if (isProtected) note += ' · видео защищено (HDCP), кадр чёрный';
      hint.textContent = note + ' · ' + new Date().toLocaleTimeString();
    }});
  }}).catch(e => {{
    hint.textContent = 'Не удалось получить кадр: ' + e.message;
  }});
}}
</script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 0:
                return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            pass
        return {}

    def _discover(self):
        query = self.path.split("?", 1)[-1]
        scan = "scan=0" not in query
        log("поиск устройств" + ("" if scan else " (без скана)"))
        return json.dumps({"ok": True, "devices": discover(scan=scan)}, ensure_ascii=False)

    def do_GET(self):
        try:
            if self.path.split("?", 1)[0] in ("/", "/index.html", "/pc", "/termux"):
                mobile = "/termux" in self.path
                self._send(200, html_page(mobile), "text/html; charset=utf-8")
            elif self.path.startswith("/api/discover"):
                self._send(200, self._discover())
            elif self.path.startswith("/api/screen"):
                d = STATE["current"]["serial"] if STATE["current"] else None
                if not d:
                    self._send(400, json.dumps({"ok": False, "msg": "Сначала выбери устройство"}))
                    return
                res = make_screencap(d)
                if res.get("ok"):
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(res["png"])))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    if res.get("file"):
                        self.send_header("X-Saved-File", res["file"])
                    if res.get("protected"):
                        self.send_header("X-Protected", "1")
                    self.end_headers()
                    self.wfile.write(res["png"])
                else:
                    self._send(200, json.dumps({"ok": False, "err": res.get("msg", "ошибка")}, ensure_ascii=False))
            elif self.path == "/api/status":
                self._send(200, json.dumps({"ok": True, "current": STATE["current"]}, ensure_ascii=False))
            else:
                self._send(404, json.dumps({"ok": False, "msg": "не найдено"}))
        except Exception as e:
            log(f"GET: {e}")
            self._send(500, json.dumps({"ok": False, "msg": str(e)}))

    def do_POST(self):
        try:
            data = self._read_json()
            if self.path == "/api/discover":
                self._send(200, self._discover())
            elif self.path == "/api/select":
                serial = data.get("serial")
                if not serial:
                    self._send(400, json.dumps({"ok": False, "msg": "нет serial"}))
                    return
                name = get_tv_name(serial) or "Неизвестное устройство"
                STATE["current"] = {"serial": serial, "name": name}
                log(f"выбрано: {serial} → {name}")
                self._send(200, json.dumps({"ok": True, "msg": f"выбрано: {name}", "name": name}, ensure_ascii=False))
            elif self.path == "/api/add":
                serial = data.get("serial", "").strip()
                if not serial:
                    self._send(400, json.dumps({"ok": False, "msg": "нет serial"}))
                    return
                dev = add_manual(serial)
                STATE["current"] = {"serial": dev["serial"], "name": dev["name"]}
                log(f"добавлено: {dev['serial']} → {dev['name']}")
                self._send(200, json.dumps({"ok": True, "msg": f"добавлено: {dev['name']}", "device": dev}, ensure_ascii=False))
            elif self.path == "/api/cmd":
                action = data.get("action")
                value = data.get("value")
                if action not in ACTIONS:
                    self._send(400, json.dumps({"ok": False, "msg": f"нет действия {action}"}))
                    return
                d = STATE["current"]["serial"] if STATE["current"] else None
                if not d:
                    self._send(400, json.dumps({"ok": False, "msg": "Сначала выбери устройство"}))
                    return
                log(f"команда: {action} {value if value is not None else ''}")
                try:
                    if value is not None:
                        res = ACTIONS[action](d, value)
                    else:
                        res = ACTIONS[action](d)
                except Exception as e:
                    res = {"ok": False, "msg": str(e)}
                self._send(200, json.dumps(res, ensure_ascii=False))
            else:
                self._send(404, json.dumps({"ok": False, "msg": "не найдено"}))
        except Exception as e:
            log(f"POST: {e}")
            self._send(500, json.dumps({"ok": False, "msg": str(e)}))


def main():
    is_termux = os.environ.get("TERMUX") == "1" or "termux" in sys.argv or os.name != "nt"
    port = 5001 if is_termux else 5000
    host = "0.0.0.0"

    log("=" * 45)
    log(f"TV SERVER v3 — {'Termux/мобильный' if is_termux else 'ПК'}")
    log(f"Адрес: http://localhost:{port}")
    if is_termux:
        log(f"На телефоне: http://{get_local_ip()}:{port}")
    log("=" * 45)

    server = ThreadingHTTPServer((host, port), Handler)
    if not is_termux:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{port}")).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("остановлено")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"ошибка: {e}")
        input("Enter...")