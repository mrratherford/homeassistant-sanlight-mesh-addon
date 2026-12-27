<p align="center">
  <img src="sanlight-mesh-addon/logo.png" width="160" alt="SANlight Evo 5 Bluetooth Mesh Icon">
</p>

# SANlight Evo 5 Bluetooth Mesh – Home Assistant OS Add-on

[![Add Repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fmrratherford%2Fhomeassistant-sanlight-mesh-addon)

Home Assistant OS Add-on zur lokalen Steuerung von **SANlight Evo 5** Leuchten über die offiziellen **SANlight Bluetooth-Dimmer** (BlueZ `bluetooth-meshd`) und **Mosquitto MQTT Auto-Discovery** – vollständig lokal ohne Cloud.

## Features

- **Flexible Bluetooth-Adapter-Auswahl:** Unterstützt dedizierte USB-Bluetooth-Dongles sowie den internen Bluetooth-Adapter (per `sysfs`-Erkennung im Setup auswählbar).
- **CDB 1.0.1 Import & Diff-Re-Import:** Direkter Upload der exportierten `SANlightMesh.json` aus der SANlight / nRF Mesh App inkl. Vorschau bei Änderungen (neu, beibehalten, entfernt).
- **MQTT Auto-Discovery:** Legt automatisch `light`-Entitäten für Lampen und Gruppen sowie einen **`Helligkeit`**-Sensor pro Gerät an, damit jede Dimm-Änderung im Home-Assistant-Logbuch / Activity-Feed erscheint.
- **Ingress Web-UI:** Geführte Ersteinrichtung, Statusübersicht mit `IV-Index` und Adapterdetails sowie **Test-Buttons pro Lampe** (`Abfragen` & `50 % Test`) zur direkten Diagnose.
- **EVO-5-Dimmkurve:** Setzt `1–20 %` automatisch auf das Dimmer-Minimum `20 %`, `0 %`/`OFF` schaltet aus, und `ON` stellt die zuletzt bekannte Helligkeit wieder her.

## Hardware-Voraussetzungen & wichtiger Adapter-Hinweis

- **Exklusiver Bluetooth-Adapter:** BlueZ `bluetooth-meshd` benötigt **exklusiven** Zugriff auf genau einen Bluetooth-Adapter (`hci0` oder `hci1`). Dieser Adapter darf **nicht** gleichzeitig von Home Assistants normaler Bluetooth-Integration verwendet werden.
- **Zwei Adapter empfohlen:** Falls du neben SANlight weitere BLE-Geräte in Home Assistant nutzt, verwende einen zweiten Adapter (z. B. internen Adapter + USB-Dongle) und weise jeden Dienst seinem eigenen Adapter zu.
- **Hinweis zu Realtek `RTL8761B` (z. B. TP-Link UB500):** Realtek-`RTL8761B`-Chipsätze zeigen unter Linux mit `bluetooth-meshd` bekannte Eigenheiten/Timing-Probleme. Für das SANlight-Add-on empfehlen wir einen **Broadcom-Adapter** (z. B. den internen `bcm43438-bt` auf dem Raspberry Pi oder einen **ASUS USB-BT400**) bzw. **CSR8510**. Ein TP-Link UB500 (`RTL8761B`) funktioniert dagegen hervorragend als regulärer BLE-Adapter direkt in Home Assistant (Adapter-Rollentausch).
- **Mosquitto MQTT Broker:** Muss in Home Assistant installiert und aktiv sein.

## Installation

1. Klicke auf den Button oben oder füge in Home Assistant unter **Einstellungen → Add-ons → Add-on-Store → ⋮ → Repositories** diese URL manuell hinzu:
   ```
   https://github.com/mrratherford/homeassistant-sanlight-mesh-addon
   ```
2. Installiere **SANlight Evo 5 Bluetooth Mesh** und starte das Add-on.
3. Öffne die **Web-Oberfläche (Ingress)**, wähle den dedizierten Bluetooth-Adapter und lade deine `SANlightMesh.json` hoch.

## Hinweis & Support

Dieses Add-on wurde **privat entwickelt** und steht in keiner Verbindung zum Hersteller **SANlight**. SANlight übernimmt **keinen Support** für dieses Add-on.

Bei Fragen, Fehlern oder Verbesserungsvorschlägen öffne bitte ein [Issue in diesem Repository](https://github.com/mrratherford/homeassistant-sanlight-mesh-addon/issues).

## KI-Hinweis (AI Disclaimer)

Die Entwicklungsarbeit an diesem Projekt wurde zum Großteil durch **KI** geleistet und wäre ohne deren Unterstützung nicht möglich gewesen.

## Dokumentation & Lizenz

- Ausführliche Anleitung, Adapter-Rollentausch, RPL/Unicast-Hinweise und Optionen: [sanlight-mesh-addon/DOCS.md](sanlight-mesh-addon/DOCS.md)
- Änderungsprotokoll: [sanlight-mesh-addon/CHANGELOG.md](sanlight-mesh-addon/CHANGELOG.md)
- Lizenz: [MIT License](LICENSE)
