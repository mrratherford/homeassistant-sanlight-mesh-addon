# SANlight Evo 5 Bluetooth Mesh

Home Assistant OS Add-on zur zuverlässigen Steuerung von **SANlight Evo 5** Lampen über die offiziellen **SANlight Bluetooth-Dimmer** via **dediziertem USB-Bluetooth-Stick** und **Mosquitto MQTT Auto-Discovery**.

## Voraussetzungen

- **Dedizierter USB-Bluetooth-Stick** (z. B. TP-Link UB500 `2357:0604` als `hci1`).
  - Der interne Bluetooth-Adapter (`hci0`) wird **nicht** verwendet oder geteilt.
  - Den USB-Stick in Home Assistant unter *Einstellungen → Geräte & Dienste → Bluetooth* **nicht** einrichten (am besten ignorieren).
- **Mosquitto MQTT Broker** installiert und aktiv.
- Exportierte **`SANlightMesh.json`** (Bluetooth Mesh CDB 1.0.1) aus der offiziellen SANlight / nRF Mesh App.

## Ersteinrichtung

1. Add-on installieren und starten.
2. Die Add-on-Seitenleiste (**Ingress Web-UI**) öffnen.
3. Deinen dedizierten USB-Bluetooth-Stick (z. B. `hci1`) auswählen.
4. Deine `SANlightMesh.json` hochladen.
5. Falls die JSON keine freie Provisioner-Unicast-Adresse enthält, wirst du nach einer freien Adresse gefragt (z. B. `5C00`).
6. Einrichtung abschließen – Lampen und Gruppen erscheinen automatisch per MQTT Auto-Discovery als `light`-Entitäten in Home Assistant.

## Re-Import einer aktualisierten `SANlightMesh.json`

- Über die Web-UI kann jederzeit eine neue `SANlightMesh.json` hochgeladen werden.
- Das Add-on zeigt zunächst eine **Vorschau** (hinzugefügte, beibehaltene/aktualisierte und entfernte Lampen & Gruppen).
- Erst nach deiner **Bestätigung** werden die Änderungen übernommen. Bestehende HA-Entitäten bleiben unangetastet, neue werden angelegt und nicht mehr vorhandene lokale Entitäten entfernt.

## Dimm-Verhalten (EVO 5)

- `0 %` / `OFF` schaltet die Lampe aus.
- Werte zwischen `1 %` und `20 %` werden auf das Dimmer-Minimum **`20 %`** gesetzt.
- `21 %`–`100 %` werden 1:1 übernommen.
- `ON` ohne explizite Helligkeit stellt die zuletzt bekannte Helligkeit (`>= 20 %`, Fallback `default_turn_on_brightness`) wieder her.

## Optionen

| Option | Standard | Beschreibung |
|---|---|---|
| `poll_interval_seconds` | `45` | Status-Abfrageintervall in Sekunden (App-Sync Fallback) |
| `failure_threshold` | `3` | Fehlversuche in Folge bis eine Lampe als `offline` markiert wird |
| `default_turn_on_brightness` | `50` | Fallback-Helligkeit beim Einschalten ohne gespeicherten Wert |
| `log_level` | `info` | Log-Level (`debug`, `info`, `warning`, `error`) |
