# Changelog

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
