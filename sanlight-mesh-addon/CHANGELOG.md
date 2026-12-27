# Changelog

## 0.2.1 (2026-12-27)

- Fehlendes Verzeichnis-Leserecht `/app/ r,` (sowie `/etc/`, `/proc/`, `/sys/`, `/dev/`, `/usr/`, `/lib/`, `/bin/`, `/sbin/`) in `apparmor.txt` ergänzt (`ModuleNotFoundError: No module named 'app'` beim Start von `0.2.0`).

## 0.2.0 (2026-12-27)

- Deutsches `README.md` mit Hardware-Empfehlungen (`bcm43438-bt` vs. Realtek `RTL8761B`), Installations-Badge und Sicherheitshinweis ergänzt.
- Standard-MIT-`LICENSE` und Add-on-`url` in `config.yaml` ergänzt.
- Add-on-Übersetzungen (`translations/de.yaml` und `translations/en.yaml`) für alle Konfigurationsoptionen hinzugefügt.
- `DOCS.md` um Adapter-Rollentausch, `Client-Unicast-Adresse` & Replay Protection List (RPL) inkl. Dezimal/Hex-Erklärung (`21` = `0x0015`), Sicherheitshinweis und `Helligkeit`-Logbuch-Hinweis erweitert.
- Eigenes AppArmor-Profil (`apparmor.txt`) statt `apparmor: false` sowie GitHub-Actions-Workflow für GHCR-Container-Builds (`image:`) ergänzt.
- Saubere MQTT-`light`-Entitätsnamen (ohne doppelten Gerätenamen), `dec (hex)`-Anzeige in der Web-UI und erweiterte Unit-Tests.

## 0.1.24 (2026-12-27)

- Add-on-Icon (`icon.png`, 256×256) und Logo (`logo.png`, 512×512) für den Home Assistant Add-on Store ergänzt.

## 0.1.23 (2026-12-27)

- `unit_of_measurement` und `state_class` beim `Helligkeit`-Sensor entfernt (`value_template: "{{ value_json.brightness }} %"`), damit Home Assistant jede Dimm-Änderung tatsächlich im **Activity / Logbuch** anzeigt (numerische `measurement`-Sensoren blendet HA dort automatisch aus).

## 0.1.22 (2026-12-27)

- Ergänzt pro Lampe und Gruppe einen MQTT-Discovery-Sensor **`Helligkeit` (`%`)** am selben Gerät, sodass jede Dimm-Änderung automatisch in Home Assistants **Aktivitäten / Logbuch** und im Verlauf sichtbar ist.

## 0.1.21 (2026-12-27)

- Beendet beim Adapterwechsel (`POST /adapter`) einen laufenden `bluetooth-meshd`-Prozess sauber per `SIGTERM`, damit `bluetooth-meshd` sofort mit dem neuen `--io generic:<index>` startet (ohne manuellen Add-on-Neustart).

## 0.1.20 (2026-12-26)

- Erlaubt jetzt auch die Auswahl und Nutzung des internen Bluetooth-Adapters (z. B. `hci1` / `bcm43438-bt`), wenn Home Assistant stattdessen den externen USB-Stick verwendet.
- Alle erkannten Bluetooth-Adapter (`USB` und `Intern`) erscheinen direkt im Setup-Dropdown.

## 0.1.19 (2026-12-26)

- Erlaubt `hci0` in Setup, Laufzeit (`main.py`/`mesh_transport.py`) und `run.sh`, sobald der Adapter per `sysfs` als dedizierter **USB-Adapter** erkannt wird — und blockiert stattdessen konsequent jeden **internen Nicht-USB-Adapter** (auch wenn Linux ihn `hci1` nennt).
- Entfernt den widersprüchlichen `(nicht hci0)`-Hinweis im Setup-Label.

## 0.1.18 (2026-12-26)

- Listet alle erkannten lokalen Bluetooth-Adapter (`USB` vs. `Intern/UART/SDIO`) mit MAC-Adresse auf Setup- und Statusseite auf.
- Bietet im Setup-Dropdown nur USB-Adapter zur Auswahl an und warnt deutlich, falls Linux den USB-Dongle als `hci0` und den internen Bluetooth-Chip als `hci1` nummeriert hat.

## 0.1.17 (2026-12-26)

- Gruppen-Verfügbarkeit und -Zustand (`online`/`offline`, `ON`/`OFF`, Durchschnitts-Helligkeit) werden jetzt automatisch aktualisiert, sobald eine zugehörige Lampe ihren Status oder ihre Verfügbarkeit meldet (Gruppen bleiben nicht mehr auf `unavailable`).

## 0.1.16 (2026-12-26)

- Test-Buttons **Abfragen** (`0xC80A8B`) und **50 % Test** (`0xC60A8B`) pro Lampe in der Ingress-Statusseite ergänzt, um Lampen auch bei `unavailable`-Status direkt testen zu können.

## 0.1.15 (2026-12-26)

- Protokolliert alle eingehenden `MessageReceived`-Frames inkl. Quelle, Ziel, Key-Index, Opcode und Payload auf `INFO`-Level.
- Zeigt den aktuellen `IV-Index` auf der Statusseite an.

## 0.1.14 (2026-12-26)

- Importiert den eigenen `deviceKey` aus `bluetooth-mesh/*/node.json` per `Management1.ImportRemoteNode`, damit `DevKeySend(remote=True)` an den lokalen Node nicht mit `Object not found` fehlschlägt.

## 0.1.13 (2026-12-26)

- `remote=True` bei `DevKeySend` für lokale `ConfigAppKeyAdd`/`ConfigModelAppBind`-Aufrufe an die eigene `unicastAddress` gesetzt (mit `remote=False` lehnt `bluetooth-meshd` Self-Config-Sendungen mit `Invalid arguments` ab).

## 0.1.12 (2026-12-26)

- Liest die tatsächliche lokale `unicastAddress` aus `bluetooth-mesh/*/node.json` und verwendet sie als Ziel für `ConfigAppKeyAdd` und `ConfigModelAppBind` (verhindert, dass bei abweichender `client_unicast_address` in `state.json` an die falsche Adresse gesendet wird).

## 0.1.11 (2026-12-26)

- SIG Configuration Client Modell (`0x0001`) auf Element 0 ergänzt (`Models: [[0x0001, {}]]`), damit `bluetooth-meshd` `ConfigAppKeyStatus`/`ConfigModelAppStatus` über `DevKeyMessageReceived` an Element 0 zustellt.
- `run.sh` startet `bluetooth-meshd` bei `log_level: debug` ebenfalls mit `--debug`.

## 0.1.10 (2026-12-26)

- Auf `ConfigAppKeyStatus` (`0x8003`) und `ConfigModelAppStatus` (`0x803E`) über `DevKeyMessageReceived` warten, bevor das Polling (`Node1.Send`) startet (behebt das `Key not found`-Race direkt nach `Attach`).
- Status-Codes der lokalen Mesh-Konfiguration werden sichtbar geloggt.

## 0.1.9 (2026-12-26)

- Fehler bei `Node1.Send`/Timeout in `app/command_queue.py` werden jetzt sichtbar geloggt statt still verschluckt.
- `ConfigAppKeyAdd` (`0x00`) wird vor `ConfigModelAppBind` (`0x803D`) an den lokalen Node gesendet, damit der AppKey lokal für `Node1.Send` verfügbar ist.

## 0.1.8 (2026-12-26)

- Einheitliche Bezeichnung `Client-Unicast-Adresse` in Setup-UI, Statusseite und allen Fehlermeldungen.
- Ausführliche Erklärung in der Setup-UI, was die `Client-Unicast-Adresse` ist und warum sie im Mesh-Netzwerk einzigartig sein muss.
- Aussagekräftige deutsche Fehlermeldungen statt rohem `Invalid arguments` / `Bound net key not found`.
- Die hochgeladene `SANlightMesh.json` (inkl. Dateiname) und die eingegebene `Client-Unicast-Adresse` bleiben bei jedem Fehler im Setup-Formular erhalten.

## 0.1.7 (2026-12-26)

- `Management1.ImportSubnet` vor `Management1.ImportAppKey` in `app/mesh_transport.py` aufgerufen (ignoriert `AlreadyExists`), damit der gebundene NetKey in der `bluetooth-meshd`-Key-Datenbank vorhanden ist (`Bound net key not found`).

## 0.1.6 (2026-12-26)

- Bei fehlgeschlagenem `transport.start()` wird `transport.stop()` jetzt zuverlässig aufgerufen, damit `bluetooth-meshd` den Node nicht mit `The node is already in use` blockiert.
- Fehler beim Setup (`POST /setup`) werden nun inkl. Traceback geloggt; bei `log_level: debug` wird `bluetooth-meshd` mit `--debug` gestartet.
- Kurze Pause (`0.2 s`) zwischen `JoinComplete` und `Attach()`, damit die D-Bus-Antwort von `JoinComplete` vorher gesendet wird.

## 0.1.5 (2026-12-26)

- `org.bluez.mesh.Application1` auf den Kind-Pfad `/org/sanlight/mesh/application` unterhalb von `APP_ROOT_PATH` (`/org/sanlight/mesh`) verschoben, damit `dbus-fast`'s `ObjectManager.GetManagedObjects` sowohl `Application1` als auch `Element1` zurückgibt (`Interface org.bluez.mesh.Application1 not found`).
- CI-Fehler behoben: Default-Wert `ingress_port: 8099` aus `config.yaml` entfernt (`addon-linter`) und `DL3018` in `Dockerfile` ignoriert (`hadolint`).

## 0.1.4 (2026-12-26)

- `host_network: true` und `NET_RAW` in `config.yaml` ergänzt, damit `bluetooth-meshd` auf den Host-Bluetooth-Management-Socket (`AF_BLUETOOTH` / `HCI_CHANNEL_CONTROL`) zugreifen kann (`Failed to initialize mesh management`).
- `--config` durch `--storage` beim Aufruf von `bluetooth-meshd` in `run.sh` und `app/mesh_transport.py` ersetzt, damit die Node-Konfiguration persistent in `/data/bluetooth-mesh` statt in `/var/lib/bluetooth/mesh` gespeichert wird.
- `SIGTERM`/`SIGINT` in `run.sh` sauber abgefangen und mit Exit-Code `0` beendet (beseitigt die Supervisor-Warnung zu Exit-Code `143`).

## 0.1.3 (2026-12-26)

- `apparmor: false` in `config.yaml` gesetzt, damit das HA-Standard-AppArmor-Profil `AF_ALG`-Crypto-Sockets für `bluetooth-meshd` nicht blockiert.
- `AF_ALG ccm(aes)`-Selbsttest im Startlog (`run.sh`) ergänzt.

## 0.1.2 (2026-12-26)

- `SYS_MODULE` zu `privileged` in `config.yaml` ergänzt, damit `modprobe` die Kernel-Crypto-Module (`algif_aead`, `algif_hash`, `algif_skcipher`, `crypto_user`) tatsächlich laden darf.
- `modprobe`-Ausgabe in `run.sh` wird jetzt sichtbar protokolliert.

## 0.1.1 (2026-12-26)

- `kernel_modules: true` und `kmod` ergänzt sowie automatisches Laden der von `bluetooth-meshd` benötigten Kernel-Crypto-Module (`crypto_user`, `algif_hash`, `algif_skcipher`, `algif_aead`, `ecb`, `cmac`, `ccm`) in `run.sh`.
- Fehler beim Start der Mesh-Bridge während `POST /setup` werden jetzt abgefangen und verständlich in der Ingress-Weboberfläche angezeigt (statt rohem `500 Internal Server Error`).

## 0.1.0 (2026-12-26)

- Erste Version des lokalen Home Assistant OS Add-ons `SANlight Evo 5 Bluetooth Mesh`.
- Dedizierte USB-Bluetooth-Stick-Erkennung und -Isolation (`hci0` ausgeschlossen).
- Bluetooth Mesh CDB 1.0.1 (`SANlightMesh.json`) Parser mit maximaler Übernahme von Lampennamen, Gruppennamen und Gruppenmitgliedern.
- Geführte Ersteinrichtung und Re-Import mit deutscher Diff-Vorschau und Bestätigung über Home Assistant Ingress.
- Verifizierte SANlight-Vendor-Opcodes (`0xC60A8B`, `0xC70A8B`, `0xC80A8B`, `0xC90A8B`) mit serialisierter Retry-Queue und `offline`-Erkennung nach konfigurierbarer Fehlerschwelle.
- EVO-5-Dimmkurve (`0 %` Aus, `1–20 %` → `20 %`, `ON` stellt letzte Helligkeit wieder her).
- MQTT Auto-Discovery für Lampen und Gruppen inkl. sauberer Entfernung gelöschter lokaler Entitäten.
