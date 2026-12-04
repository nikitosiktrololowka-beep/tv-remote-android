package ru.tvcontrol.app;

/** Модель устройства (ТВ/бокс), подключенного по ADB Wi-Fi. */
public class Device {
    public final String host;
    public final int port;
    public final String name;

    public Device(String host, int port, String name) {
        this.host = host;
        this.port = port;
        this.name = (name == null || name.isEmpty()) ? "Неизвестное устройство" : name;
    }

    /** "192.168.1.50:5555" */
    public String serial() {
        return host + ":" + port;
    }
}