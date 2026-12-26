# SANlight Evo 5 Bluetooth-Mesh HA Add-on – Design

**Datum:** 2026-12-26  
**Status:** Aktualisiert nach Review-Kommentaren (bereit zur Freigabe)

## 1. Ziel & Motivation (Why)

Mehrere **SANlight Evo 5** Lampen mit den offiziellen **SANlight Bluetooth-Dimmern** sollen zuverlässig aus der Ferne über **Home Assistant (HA)** gesteuert und überwacht werden können:
- **Steuerung:** Einzeln und in Gruppen, manuell (Dashboard) sowie automatisiert (Zeitpläne, Wachstumsphasen), jeweils **Ein/Aus** und **Leuchtintensität (Dimmung)**.
- **Zustand:** Jederzeit verlässlicher Ist-Zustand in HA (ein/aus, aktuelle Helligkeit, Erreichbarkeit) – auch dann, wenn zwischendurch über die offizielle SANlight Android-App gedimmt wird.
- **Wechselnde Konstellationen:** Im Gebäude sind je nach Phase mal 0, mal 2 oder auch mehr als 2 Lampen aktiv bzw. am Strom. Die Lösung muss mit dynamisch an- und abgesteckten bzw. stromlos geschalteten Lampen sowie mit Änderungen über einen Re-Import der `SANlightMesh.json` sauber umgehen: Bestehende HA-Entitäten bleiben bei erneutem Import für dasselbe Mesh unangetastet, neue werden hinzugefügt und nicht mehr vorhandene lokale Entitäten werden entfernt.
- **Ablösung:** Die bisherige selbst erstellte `sanlight_mesh` Custom Integration wird ignoriert/ersetzt, da Befehle dort häufig verloren gehen und Entitäten ständig auf `unknown` springen.

## 2. Ziele, Nicht-Ziele & Anti-Ziele

### Ziele
- Zuverlässige Befehlsübertragung (Queueing, Bestätigungen/Acks, gezielte Retries).
- Stabile Entitätszustände ohne `unknown`-Flackern bei einzelnen Funk-Aussetzern.
- Parallele Nutzbarkeit der offiziellen SANlight Android-App inkl. Status-Synchronisation nach HA.
- Unterstützung wechselnder Lampen-Konstellationen (einzelne Lampen + Gruppen) inkl. komfortabler Ersteinrichtung und Re-Import per UI-Upload mit Änderungs-Vorschau und Bestätigung.
- Maximale Übernahme vorhandener Metadaten aus `SANlightMesh.json` (Lampennamen, Gruppennamen, Gruppenmitglieder, Adressen).
- Nahtlose Integration in HA als native `light`-Entitäten über den bereits laufenden **Mosquitto MQTT Broker** (MQTT Auto-Discovery).

### Nicht-Ziele
- Hardware-Umbau auf 0–10V-Dimmer (Shelly 0–10V, ESPHome DAC).
- Weiterentwicklung oder Reparatur der alten `sanlight_mesh` Custom Integration.
- Nutzung von ESP32 / ESPHome Bluetooth Proxies als Mesh-Funkmodul.

### Anti-Ziele
- Nutzung des internen HA-Bluetooth-Adapters (`hci0`) oder Sharing eines Adapters zwischen HA-Bluetooth-Scanner und Mesh-Dienst.
- Sofortiges Zurücksetzen auf `unknown` bei jedem einzelnen Paketverlust.
- Manuelle YAML-Konfiguration pro Lampe oder Gruppe, wenn die Daten bereits in `SANlightMesh.json` stehen.
- Umkonfigurieren der Dimmer-Publication-Adressen im Mesh (könnte die Android-App stören).

## 3. Rahmenbedingungen & Umgebung

- **Plattform:** Home Assistant OS auf einem Raspberry Pi (~3 m maximaler Abstand zu den Lampen).
- **Bluetooth-Hardware:**
  - Das Add-on funktioniert **ausschließlich mit einem dedizierten USB-Bluetooth-Stick** (z. B. `hci1`, TP-Link UB500 `2357:0604`), damit HAs internes Pi-Bluetooth (`bcm43438-bt` / `hci0`) ungestört für Home Assistant reserviert bleibt.
  - Bei der Ersteinrichtung fragt das Add-on den Nutzer gezielt, welcher dedizierte Bluetooth-Stick verwendet werden soll.
- **MQTT:** `Mosquitto Mqtt Broker` ist in Home Assistant bereits installiert und aktiv.
- **Mesh-Daten (`SANlightMesh.json`):**
  - Standard **Bluetooth Mesh CDB 1.0.1** JSON (`mesh-cdb-1-0-1-schema.json`), exportiert aus der SANlight/nRF-Mesh-App.
  - Enthält `netKeys`, `appKeys` (Index `0` gebunden an die Dimmer), `provisioners` (u. a. `SANlight Provisioner 1..15` mit Unicast-Bereichen `2400`–`5FFF`), `nodes` (inkl. vergebener Namen wie `SLD V4 2` auf `0002`, `SLD V4 3` auf `0003`, `subscribe`-Listen) und `groups` (z. B. `1,44m2 ` auf `C000`).
  - Jede Evo-5-Lampe (`cid: 0A8B`, `pid: 0BD3`) nutzt das **SANlight Vendor Model `0A8B0001`** auf Element 0 (gebunden an AppKey `0`, subscribed auf `0000` und Gruppenadressen wie `C000`).

## 4. Betrachtete Ansätze

1. **Ansatz A (Gewählt): Eigenständiges Home Assistant OS Add-on mit Web-UI (Ingress) + dediziertem USB-Stick → MQTT Auto-Discovery**
   - *Beschreibung:* Ein isoliertes HA-Add-on mit eigener Ingress-Weboberfläche betreibt den Bluetooth-Mesh-Stack exklusiv auf dem gewählten USB-Stick, bietet einen Setup-Assistenten sowie JSON-Re-Import mit Diff-Bestätigung und publiziert alle Lampen und Gruppen per MQTT Discovery an Mosquitto.
   - *Trade-offs:* Benötigt einen separaten USB-BT-Stick (~10 €) und den Upload von `SANlightMesh.json`; dafür saubere Trennung von HA-Core und `hci0`, geführte Einrichtung, hohe Zuverlässigkeit und native HA-Entitäten.

2. **Ansatz B (Verworfen): Neue HA Custom Integration (`custom_component`)**
   - *Trade-offs:* Alles direkt in HA ohne Add-on/MQTT, teilt sich aber weiterhin Event-Loop und Bluetooth-Stack mit HA – hohes Risiko erneuter HCI-Kollisionen und Paketverluste.

3. **Ansatz C (Verworfen): 0–10V-Hardware-Umbau oder ESP32-Custom-Firmware**
   - *Trade-offs:* Umgeht die offiziellen SANlight-BT-Dimmer (widerspricht Anforderung) bzw. erfordert komplette Eigenentwicklung des BLE-Mesh-Stacks in C/ESP-IDF.

## 5. Vorgeschlagenes Design (Das Wie)

### 5.1 Verpackung, Ersteinrichtung & Web-UI (Ingress)
- Entwicklung als **lokales Home Assistant OS Add-on** (inkl. `config.yaml`, `Dockerfile`, HA Ingress Web-UI) in diesem Repository.
- Verbindung zu Mosquitto über die Supervisor-MQTT-Integration (mit optionalen manuellen Zugangsdaten in den Add-on-Optionen).
- **Ersteinrichtung (Setup-Flow in der Add-on-UI):**
  1. **Bluetooth-Stick-Auswahl:** Zeigt verfügbare USB-Bluetooth-Adapter an und lässt den Nutzer den dedizierten Stick auswählen (nur dedizierte USB-Adapter, kein Teilen des internen `hci0`).
  2. **JSON-Upload:** Der Nutzer wird aufgefordert, seine `SANlightMesh.json` hochzuladen. Die Datei wird persistent im Add-on-Datenverzeichnis (`/data/`) gespeichert (nicht im Git-Repo).
  3. **Client-Unicast-Adresse:** Das Add-on ermittelt automatisch eine freie Provisioner-Unicast-Adresse aus `SANlightMesh.json` (z. B. `5C00` / `SANlight Provisioner 15`). **Falls keine freie Adresse aus der JSON entnehmbar ist**, wird der Nutzer bei der Ersteinrichtung gezielt danach gefragt.
- **Re-Import im laufenden Betrieb:**
  - Über die Add-on-UI kann jederzeit eine aktualisierte `SANlightMesh.json` hochgeladen werden.
  - **Änderungsvorschau & Bestätigung:** Nach dem Upload prüft das Add-on die Unterschiede zur aktuellen Konfiguration und informiert den Nutzer in einer klaren Meldung, was sich ändern wird (hinzugefügte, unverändert beibehaltene/aktualisierte und entfernte Lampen sowie Gruppen).
  - Erst **nach Bestätigung durch den Nutzer** werden die Änderungen umgesetzt: Bestehende HA-Entitäten bleiben unangetastet, neue werden angelegt und nicht mehr in der JSON enthaltene lokale Entitäten werden sauber entfernt.

### 5.2 Bluetooth-Mesh-Schicht & Persistenz
- Der ausgewählte dedizierte USB-Bluetooth-Stick wird exklusiv vom Add-on genutzt.
- **Replay-Protection-Persistenz:** `IV Index` und `Sequence Number (SeqNum)` des Add-on-Clients werden persistent in `/data/` gespeichert, damit Neustarts keine Paketverluste durch Replay-Protection auslösen.
- **Befehlszuverlässigkeit:** Serialisierte Command-Queue pro Mesh-Netzwerk, Vendor-Model-Opcodes (`0A8B0001`, angelehnt an die bekannte Open-Source-Referenz `sanlight-mesh-mqtt-gateway`), Bestätigungen und automatische Retries mit Backoff.

### 5.3 App-Sync & Status-Updates
- „App-Sync“ bedeutet, dass Änderungen aus der Android-App auch in HA sichtbar werden.
- **Keine Umkonfiguration der Dimmer:** Das Add-on verändert **nicht** die Publication-Konfiguration der Dimmer (schont die Kompatibilität zur Android-App).
- Stattdessen kombiniert das Add-on **passives Mithören** eingehender Statusmeldungen, einen **sofortigen Status-Abgleich nach jedem HA-Befehl** sowie ein **schonendes, konfigurierbares Polling-Intervall** (z. B. 30–60 s) als Fallback für Änderungen aus der App.

### 5.4 Dimm-Semantik & Ein/Aus-Verhalten (Evo 5)
- Der **SANlight EVO Bluetooth-Dimmer** unterstützt **Dimm-to-Off (`0 %`)** sowie stufenloses Dimmen von **20 % bis 100 %** in **1-%-Schritten**.
- **HA-Light-Mapping:**
  - `0 %` bzw. `OFF` sendet Aus (`0 %`).
  - Werte zwischen **`1 %` und `20 %`** legen die Lampe fest auf **`20 %`** (Mindest-Dimmstufe), sodass HA-Zustand und Lampe konsistent bleiben.
  - `ON` ohne explizite Helligkeit stellt die **zuletzt bekannte Helligkeit** (≥ 20 %, Fallback 50 % / konfigurierbar) wieder her, statt auf 100 % zu springen.

### 5.5 Metadaten-Übernahme, wechselnde Konstellationen & Gruppen
- **Maximale Übernahme aus `SANlightMesh.json`:** Alle relevanten Informationen werden direkt aus der JSON übernommen – insbesondere die vergebenen **Lampennamen** (z. B. `SLD V4 2`), Unicast-Adressen, **Gruppennamen** (z. B. `1,44m2`) und **Gruppenmitglieder** (anhand der `subscribe`-Adressen der Nodes).
- **Verfügbarkeit (`online` / `offline`) statt `unknown`-Flackern:**
  - Kurze Einzel-Timeouts führen **nicht** sofort zu `unknown` – der letzte bekannte Zustand bleibt erhalten.
  - Erst nach einer konfigurierbaren Anzahl fehlgeschlagener Abfragen/Befehle in Folge (z. B. 3) wird die Lampe sauber als `offline` (`unavailable`) markiert – passend, wenn sie stromlos ist. Sobald sie wieder antwortet, geht sie sofort auf `online`.
- **Gruppensteuerung:** Jede Lampe erhält ihre eigene `light`-Entität in HA; zusätzlich werden die in `SANlightMesh.json` definierten Gruppen samt Mitgliedern als HA-Gruppen-Entitäten abgebildet und bei erneutem JSON-Upload analog den Lampen-Entitäten (nach Bestätigung) synchronisiert.

## 6. Offene Punkte für die Umsetzungsplanung (Builder)

- Konkrete Wahl der BlueZ-Mesh-Anbindung im HA-OS-Add-on-Container (`bluetooth-meshd` via D-Bus vs. direkte Python-BlueZ-HCI/Mesh-Implementierung, inkl. Prüfung des `hci1`-Durchreichens unter HA OS ohne Konflikt mit Host-`bluetoothd`).
- Verifikation der exakten Vendor-Opcodes (`0A8B0001`) anhand von `Nibbels/sanlight-mesh-mqtt-gateway` (bzw. eigenem Test gegen die Hardware).
- Exaktes MQTT-Topic-Schema, Discovery-Payloads (inkl. sauberer Entfernung gelöschter Entitäten via leerem Retained-Payload und Gruppen-Abbildung in HA), Retry-/Timeout-Parameter und optionale Diagnose-Entitäten.
- Struktur der automatisierten Unit-Tests (`SANlightMesh.json`-Parser, Diff/Re-Import-Logik, Mesh-Protokoll/Opcodes, Queue/Retry-Zustandsautomat, MQTT-Discovery-Payloads).
