# SANlight Evo 5 Bluetooth Mesh

Home Assistant OS Add-on zur zuverlässigen Steuerung von **SANlight Evo 5** Lampen über die offiziellen **SANlight Bluetooth-Dimmer** via **dediziertem Bluetooth-Adapter** und **Mosquitto MQTT Auto-Discovery**.

## Voraussetzungen

- **Dedizierter Bluetooth-Adapter** (z. B. interner Adapter `bcm43438-bt` oder ein externer USB-Bluetooth-Stick).
  - BlueZ `bluetooth-meshd` benötigt diesen Adapter **exklusiv** — er darf **nicht** gleichzeitig von Home Assistant für normale BLE-Geräte genutzt werden.
  - Den für das Add-on verwendeten Adapter in Home Assistant unter *Einstellungen → Geräte & Dienste → Bluetooth* **nicht** einrichten (am besten ignorieren).
- **Mosquitto MQTT Broker** installiert und aktiv.
- Exportierte **`SANlightMesh.json`** (Bluetooth Mesh CDB 1.0.1) aus der offiziellen SANlight / nRF Mesh App.

## Adapter-Rollentausch (TP-Link UB500 / Realtek RTL8761B vs. Broadcom `bcm43438-bt`)

In vielen Home-Assistant-Installationen (z. B. auf einem Raspberry Pi) stehen zwei Bluetooth-Adapter zur Verfügung: der interne Broadcom-Chip (`bcm43438-bt`) und ein USB-Stick wie der TP-Link UB500 (`2357:0604`, Realtek `RTL8761B`).

- **Realtek `RTL8761B` (z. B. TP-Link UB500):** Arbeitet hervorragend als regulärer BLE-Adapter direkt in Home Assistant, zeigt aber mit `bluetooth-meshd` unter Linux bekannte Eigenheiten beim Mesh-Advertising/Timing.
- **Broadcom (`bcm43438-bt`, ASUS USB-BT400) oder CSR8510:** Laufen deutlich zuverlässiger mit `bluetooth-meshd`.
- **Empfehlung:** Falls vorhanden, weise Home Assistant (Bluetooth-Integration) den **TP-Link UB500** zu und wähle im Setup dieses Add-ons den **internen Broadcom-Adapter (`bcm43438-bt`)** – oder nutze für das Add-on einen Broadcom-/CSR8510-USB-Stick. Die Erkennung im Add-on erfolgt über `sysfs` unabhängig davon, ob Linux den Adapter `hci0` oder `hci1` nennt.

## Ersteinrichtung

1. Add-on installieren und starten.
2. Die Add-on-Seitenleiste (**Ingress Web-UI**) öffnen.
3. Deinen dedizierten Bluetooth-Adapter (USB oder Intern) auswählen.
4. Deine `SANlightMesh.json` hochladen.
5. Falls die JSON keine freie Provisioner-Unicast-Adresse enthält, wirst du nach einer freien **`Client-Unicast-Adresse`** gefragt (z. B. `20` bzw. `0x0014` oder `23552` / `0x5C00`).
6. Einrichtung abschließen – Lampen und Gruppen erscheinen automatisch per MQTT Auto-Discovery als `light`-Entitäten in Home Assistant.

## `Client-Unicast-Adresse` & Replay Protection List (RPL)

Jeder Bluetooth-Mesh-Dimmer führt intern eine **Replay Protection List (RPL)**, die sich die höchste empfangene Sequenznummer (`Seq`) pro Absender-Unicast-Adresse merkt.

- **Nach einem kompletten Zurücksetzen/Löschen der Add-on-Daten (`/data`)** beginnt `bluetooth-meshd` wieder bei Sequenznummer `0`. Wenn du dann dieselbe `Client-Unicast-Adresse` erneut verwendest, verwerfen die Dimmer die Pakete als vermeintliche Replay-Attacke (die Lampen reagieren nicht mehr, bis eine höhere Sequenznummer erreicht ist).
- **Lösung:** Wähle nach einem Daten-Reset einfach eine **neue, bisher ungenutzte `Client-Unicast-Adresse`** (z. B. `20`, danach `21`, `22`, …).
- **Dezimal / Hexadezimal:** Dezimal- und Hex-Schreibweise bezeichnen dieselbe Adresse — zum Beispiel entspricht **`21` = `0x0015`** (oder `20` = `0x0014`). Achte lediglich darauf, dass die gewählte Adresse nicht bereits von einer Lampe, einem anderen Provisioner oder einem früheren Add-on-Setup belegt ist.

## Re-Import einer aktualisierten `SANlightMesh.json`

- Über die Web-UI kann jederzeit eine neue `SANlightMesh.json` hochgeladen werden.
- Das Add-on zeigt zunächst eine **Vorschau** (hinzugefügte, beibehaltene/aktualisierte und entfernte Lampen & Gruppen).
- Erst nach deiner **Bestätigung** werden die Änderungen übernommen. Bestehende HA-Entitäten bleiben unangetastet, neue werden angelegt und nicht mehr vorhandene lokale Entitäten entfernt.

## Aktivitäts- & Logbuch-Anzeige (`Helligkeit`-Sensor)

Zusätzlich zur `light`-Entität legt das Add-on pro Lampe und Gruppe einen MQTT-Discovery-Sensor **`Helligkeit`** am selben Home-Assistant-Gerät an (`"{{ value_json.brightness }} %"` ohne `unit_of_measurement` / `state_class`). Dadurch protokolliert Home Assistant jede Dimm-Änderung sichtbar im **Aktivitäten-Feed / Logbuch** und im Verlauf.

## Dimm-Verhalten (EVO 5)

- `0 %` / `OFF` schaltet die Lampe aus.
- Werte zwischen `1 %` und `20 %` werden auf das Dimmer-Minimum **`20 %`** gesetzt.
- `21 %`–`100 %` werden 1:1 übernommen.
- `ON` ohne explizite Helligkeit stellt die zuletzt bekannte Helligkeit (`>= 20 %`, Fallback `default_turn_on_brightness`) wieder her.

## Hinweis & Support

Dieses Add-on wurde **privat entwickelt** und steht in keiner Verbindung zum Hersteller **SANlight**. SANlight übernimmt **keinen Support** für dieses Add-on.

Bei Fragen, Fehlern oder Verbesserungsvorschlägen öffne bitte ein [Issue im Repository](https://github.com/mrratherford/homeassistant-sanlight-mesh-addon/issues).

## Optionen

| Option | Standard | Beschreibung |
|---|---|---|
| `poll_interval_seconds` | `45` | Status-Abfrageintervall in Sekunden (App-Sync Fallback) |
| `failure_threshold` | `3` | Fehlversuche in Folge bis eine Lampe als `offline` markiert wird |
| `default_turn_on_brightness` | `50` | Fallback-Helligkeit beim Einschalten ohne gespeicherten Wert |
| `log_level` | `info` | Log-Level (`debug`, `info`, `warning`, `error`) |
