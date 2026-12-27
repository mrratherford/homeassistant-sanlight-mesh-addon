"""Home Assistant Ingress Web UI for setup wizard, status, and mesh re-import."""

from __future__ import annotations

from dataclasses import dataclass
import html
import logging
from typing import Any, Protocol

from aiohttp import web

from app.command_queue import CommandQueue
from app.config import PersistentStateStore, validate_dedicated_adapter
from app.mesh_cdb import MeshConfig, MeshParseError, parse_sanlight_mesh_json
from app.mesh_diff import MeshDiff, compute_mesh_diff, format_diff_summary_de
from app.mesh_transport import HciAdapterInfo, validate_usb_adapter

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingSetup:
    """Temporarily holds a validated setup upload when client_address is still needed."""

    adapter: str
    mesh_json_raw: str
    mesh_config: MeshConfig
    filename: str | None = None


@dataclass(frozen=True)
class StagedReimport:
    """Holds a parsed candidate mesh config and its diff awaiting user confirmation."""

    candidate_raw: str
    candidate_config: MeshConfig
    diff: MeshDiff


class WebRuntime(Protocol):
    """Runtime interface consumed by the Ingress Web UI."""

    state_store: PersistentStateStore
    mesh_config: MeshConfig | None
    command_queue: CommandQueue | None
    staged_reimport: StagedReimport | None
    pending_setup: PendingSetup | None

    def list_adapters(self) -> list[HciAdapterInfo]:
        """Return available dedicated USB Bluetooth adapters."""

    async def apply_setup(
        self,
        adapter: str,
        mesh_json_raw: str,
        mesh_config: MeshConfig,
        client_address: int,
    ) -> None:
        """Persist initial configuration and start mesh/MQTT runtime."""

    async def apply_reimport(
        self,
        diff: MeshDiff,
        new_config: MeshConfig,
        new_raw: str,
    ) -> None:
        """Apply confirmed mesh re-import diff and persist."""


_PAGE_STYLE = """
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: #111827;
  color: #f3f4f6;
  margin: 0;
  padding: 24px;
  line-height: 1.5;
}
.container {
  max-width: 820px;
  margin: 0 auto;
}
.card {
  background: #1f2937;
  border: 1px solid #374151;
  border-radius: 10px;
  padding: 20px;
  margin-bottom: 20px;
}
h1, h2 {
  margin-top: 0;
  color: #f9fafb;
}
label {
  display: block;
  font-weight: 600;
  margin-bottom: 6px;
}
input[type="text"], input[type="file"], select {
  width: 100%;
  box-sizing: border-box;
  padding: 10px;
  border-radius: 6px;
  border: 1px solid #4b5563;
  background: #111827;
  color: #f9fafb;
  margin-bottom: 14px;
}
button {
  background: #10b981;
  color: #06281e;
  border: none;
  border-radius: 6px;
  padding: 10px 18px;
  font-weight: 600;
  cursor: pointer;
}
button.secondary {
  background: #4b5563;
  color: #f9fafb;
}
.alert {
  padding: 12px 14px;
  border-radius: 8px;
  margin-bottom: 16px;
}
.alert.error {
  background: #7f1d1d;
  border: 1px solid #ef4444;
}
.alert.info {
  background: #064e3b;
  border: 1px solid #10b981;
}
.alert.warn {
  background: #78350f;
  border: 1px solid #f59e0b;
}
table {
  width: 100%;
  border-collapse: collapse;
}
th, td {
  text-align: left;
  padding: 8px 10px;
  border-bottom: 1px solid #374151;
}
pre {
  background: #111827;
  border: 1px solid #374151;
  border-radius: 6px;
  padding: 12px;
  white-space: pre-wrap;
}
.actions {
  display: flex;
  gap: 12px;
}
.muted {
  color: #9ca3af;
  font-size: 0.92rem;
}
"""


def _render_layout(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="de">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n"
        f"<style>{_PAGE_STYLE}</style>\n"
        "</head>\n"
        "<body>\n"
        '<div class="container">\n'
        f"<h1>{html.escape(title)}</h1>\n"
        f"{body}\n"
        "</div>\n"
        "</body>\n"
        "</html>\n"
    )


def _render_alert(kind: str, message: str | None) -> str:
    if not message:
        return ""
    return f'<div class="alert {html.escape(kind)}">{html.escape(message)}</div>'


def _get_all_adapters(runtime: WebRuntime) -> list[HciAdapterInfo]:
    fn = getattr(runtime, "list_all_adapters", None)
    if callable(fn):
        return list(fn())
    return runtime.list_adapters()


def _format_adapter_label(adapter: HciAdapterInfo) -> str:
    mac_part = f" ({adapter.address})" if adapter.address else ""
    bus_label = "USB" if adapter.is_usb else f"Intern/{adapter.bus.upper()}"
    return f"{adapter.name}{mac_part} — {bus_label}"


def _render_adapter_overview(all_adapters: list[HciAdapterInfo]) -> str:
    if not all_adapters:
        return ""
    rows = []
    for a in all_adapters:
        typ = "USB" if a.is_usb else f"Intern/{a.bus.upper()}"
        rows.append(
            "<tr>"
            f"<td><code>{html.escape(a.name)}</code></td>"
            f"<td><code>{html.escape(a.address or '–')}</code></td>"
            f"<td>{html.escape(typ)}</td>"
            "</tr>"
        )
    return (
        "<h3>Erkannte Bluetooth-Adapter</h3>"
        "<table><thead><tr><th>Adapter</th><th>MAC-Adresse</th><th>Typ</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _render_setup_page(
    runtime: WebRuntime,
    *,
    error: str | None = None,
    info: str | None = None,
    selected_adapter: str | None = None,
    require_client_address: bool = False,
    client_address_value: str | None = None,
) -> str:
    adapters = runtime.list_adapters()
    all_adapters = _get_all_adapters(runtime)
    swapped_hint = ""
    usb_on_hci0 = any(a.name.lower() == "hci0" and a.is_usb for a in all_adapters)
    onboard_not_hci0 = any(a.name.lower() != "hci0" and not a.is_usb for a in all_adapters)
    if usb_on_hci0 or onboard_not_hci0:
        swapped_hint = (
            '<div class="alert warn">'
            "<strong>Hinweis zur Adapter-Reihenfolge:</strong> Linux hat einen "
            "USB-Dongle als <code>hci0</code> und/oder den internen Bluetooth-Chip "
            "als <code>hci1</code> erkannt. Wähle nicht den internen Chip aus, "
            "sonst verlieren andere Home-Assistant-Bluetooth-Geräte die Verbindung."
            "</div>"
        )

    selectable = all_adapters if all_adapters else adapters
    if selectable:
        options_html = "\n".join(
            (
                f'<option value="{html.escape(a.name)}"'
                f'{" selected" if a.name == selected_adapter else ""}>'
                f"{html.escape(_format_adapter_label(a))}"
                f"</option>"
            )
            for a in selectable
        )
        adapter_input = f'<select id="adapter" name="adapter">{options_html}</select>'
    else:
        adapter_input = (
            '<div class="alert warn">Kein dedizierter USB-Bluetooth-Adapter gefunden '
            "(der interne Chip ist für Home Assistant reserviert). Bitte USB-Stick "
            "einstecken oder Adapternamen manuell eingeben.</div>"
            '<input id="adapter" type="text" name="adapter" '
            f'value="{html.escape(selected_adapter or "hci1")}" placeholder="z.B. hci1">'
        )

    address_prompt = ""
    if require_client_address:
        address_prompt = (
            '<div class="alert warn">'
            "In der hochgeladenen SANlightMesh.json wurde keine freie "
            "Client-Unicast-Adresse gefunden. Bitte gib eine freie, einzigartige "
            "Client-Unicast-Adresse (z. B. 0x5C00) ein."
            "</div>"
        )

    file_required = "" if runtime.pending_setup is not None else " required"
    if runtime.pending_setup is not None:
        cached_name = html.escape(runtime.pending_setup.filename or "SANlightMesh.json")
        file_hint = (
            f'<p class="muted"><strong>Geladene Datei behalten:</strong> '
            f"<code>{cached_name}</code> – du musst sie bei einem Fehler nicht erneut "
            "auswählen (außer du möchtest eine andere Datei hochladen).</p>"
        )
    else:
        file_hint = '<p class="muted">Export aus der SANlight Mesh App (CDB 1.0.1).</p>'

    addr_value_attr = (
        f' value="{html.escape(client_address_value)}"'
        if client_address_value
        else ""
    )

    body = (
        _render_alert("error", error)
        + _render_alert("info", info)
        + swapped_hint
        + address_prompt
        + '<div class="card">'
        "<h2>Ersteinrichtung</h2>"
        + _render_adapter_overview(all_adapters)
        + '<form action="./setup" method="post" enctype="multipart/form-data">'
        '<label for="adapter">Bluetooth-Adapter für SANlight Mesh</label>'
        f"{adapter_input}"
        '<p class="muted">Hinweis: Wähle einen Adapter, den Home Assistant nicht '
        "gleichzeitig verwendet (z. B. HA auf dem externen USB-Stick und dieses "
        "Add-on auf dem internen Pi-Chip).</p>"
        '<label for="mesh_file">SANlightMesh.json</label>'
        f'<input id="mesh_file" type="file" name="mesh_file" accept=".json,application/json"{file_required}>'
        f"{file_hint}"
        '<label for="client_address">Client-Unicast-Adresse (optional, falls automatisch erkannt)</label>'
        f'<input id="client_address" type="text" name="client_address"{addr_value_attr} placeholder="z. B. 0x5C00">'
        '<p class="muted">'
        "Die <strong>Client-Unicast-Adresse</strong> (Hex-Wert von <code>0x0001</code> "
        "bis <code>0x7FFF</code>, z. B. <code>0x5C00</code>) ist die eigene "
        "Bluetooth-Mesh-Adresse dieses Home-Assistant-Add-ons. "
        "<strong>Warum sie einzigartig sein muss:</strong> Im Bluetooth Mesh darf keine "
        "Adresse doppelt vergeben sein. Nutzt das Add-on dieselbe "
        "Client-Unicast-Adresse wie eine Lampe, die SANlight-App oder ein anderer "
        "Provisioner, entstehen Adress- und Sequenznummern-Kollisionen – Pakete werden "
        "vom Replay-Schutz verworfen und die Lampen reagieren nicht mehr zuverlässig."
        "</p>"
        '<button type="submit">Einrichtung abschließen</button>'
        "</form>"
        "</div>"
    )
    return _render_layout("SANlight Evo 5 Mesh – Einrichtung", body)


def _render_status_page(
    runtime: WebRuntime,
    *,
    error: str | None = None,
    info: str | None = None,
) -> str:
    state = runtime.state_store.load()
    config = runtime.mesh_config
    assert config is not None
    all_adapters = _get_all_adapters(runtime)
    adapter_switch_html = ""
    if all_adapters:
        opts = "\n".join(
            f'<option value="{html.escape(a.name)}"'
            f'{" selected" if a.name == state.adapter else ""}>'
            f"{html.escape(_format_adapter_label(a))}"
            "</option>"
            for a in all_adapters
        )
        adapter_switch_html = (
            '<form action="./adapter" method="post">'
            '<label for="switch_adapter">Aktiven Bluetooth-Adapter wechseln</label>'
            f'<select id="switch_adapter" name="adapter">{opts}</select>'
            '<p class="muted">Hinweis: Wähle einen Adapter, den Home Assistant '
            "nicht gleichzeitig verwendet.</p>"
            '<button type="submit">Adapter wechseln</button>'
            "</form>"
        )

    lamp_rows = []
    for lamp in config.lamps:
        lamp_state = (
            runtime.command_queue.get_lamp_state(lamp.unicast_address)
            if runtime.command_queue is not None
            else None
        )
        if lamp_state is None:
            status_text = "Unbekannt"
            brightness_text = "–"
        else:
            status_text = "Online" if lamp_state.online else "Offline"
            brightness_text = (
                f"{lamp_state.brightness}%" if lamp_state.is_on else "Aus (0%)"
            )
        lamp_rows.append(
            "<tr>"
            f"<td>{html.escape(lamp.name)}</td>"
            f"<td><code>0x{lamp.unicast_address:04X}</code></td>"
            f"<td>{html.escape(status_text)}</td>"
            f"<td>{html.escape(brightness_text)}</td>"
            '<td><div class="actions">'
            '<form action="./test/poll" method="post">'
            f'<input type="hidden" name="addr" value="0x{lamp.unicast_address:04X}">'
            '<button type="submit" class="secondary">Abfragen</button>'
            "</form>"
            '<form action="./test/brightness" method="post">'
            f'<input type="hidden" name="addr" value="0x{lamp.unicast_address:04X}">'
            '<input type="hidden" name="brightness" value="50">'
            '<button type="submit">50 % Test</button>'
            "</form>"
            "</div></td>"
            "</tr>"
        )

    group_rows = [
        "<tr>"
        f"<td>{html.escape(group.name)}</td>"
        f"<td><code>0x{group.address:04X}</code></td>"
        f"<td>{len(group.member_addresses)}</td>"
        "</tr>"
        for group in config.groups
    ]

    addr_hex = (
        f"{state.client_unicast_address} (0x{state.client_unicast_address:04X})"
        if state.client_unicast_address is not None
        else "–"
    )

    staged_section = ""
    if runtime.staged_reimport is not None:
        staged_section = _render_diff_card(runtime.staged_reimport.diff)

    body = (
        _render_alert("error", error)
        + _render_alert("info", info)
        + '<div class="card">'
        "<h2>Mesh-Status</h2>"
        f"<p><strong>Mesh:</strong> {html.escape(config.mesh_name)} "
        f"(<code>{html.escape(config.mesh_uuid)}</code>)</p>"
        f"<p><strong>USB-Adapter:</strong> <code>{html.escape(state.adapter or '–')}</code> "
        f"| <strong>Client-Unicast-Adresse:</strong> <code>{addr_hex}</code> "
        f"| <strong>IV-Index:</strong> <code>{state.iv_index}</code></p>"
        "<h3>Lampen</h3>"
        "<table><thead><tr><th>Name</th><th>Adresse</th><th>Status</th><th>Helligkeit</th><th>Test</th></tr></thead>"
        f"<tbody>{''.join(lamp_rows) or '<tr><td colspan=5>Keine Lampen</td></tr>'}</tbody></table>"
        "<h3>Gruppen</h3>"
        "<table><thead><tr><th>Name</th><th>Gruppenadresse</th><th>Lampen</th></tr></thead>"
        f"<tbody>{''.join(group_rows) or '<tr><td colspan=3>Keine Gruppen</td></tr>'}</tbody></table>"
        + _render_adapter_overview(all_adapters)
        + adapter_switch_html
        + "</div>"
        + staged_section
        + '<div class="card">'
        "<h2>SANlightMesh.json neu importieren</h2>"
        '<p class="muted">Änderungen werden zuerst als Vorschau angezeigt und erst nach Bestätigung übernommen.</p>'
        '<form action="./reimport/preview" method="post" enctype="multipart/form-data">'
        '<label for="reimport_file">Neue SANlightMesh.json</label>'
        '<input id="reimport_file" type="file" name="mesh_file" accept=".json,application/json" required>'
        '<button type="submit">Vorschau anzeigen</button>'
        "</form>"
        "</div>"
    )
    return _render_layout("SANlight Evo 5 Mesh – Status", body)


def _render_diff_card(diff: MeshDiff) -> str:
    summary = format_diff_summary_de(diff)
    return (
        '<div class="card">'
        "<h2>Re-Import Vorschau</h2>"
        f"<pre>{html.escape(summary)}</pre>"
        '<div class="actions">'
        '<form action="./reimport/confirm" method="post">'
        '<button type="submit">Änderungen übernehmen</button>'
        "</form>"
        '<form action="./reimport/cancel" method="post">'
        '<button type="submit" class="secondary">Abbrechen</button>'
        "</form>"
        "</div>"
        "</div>"
    )


async def _extract_upload_with_name(
    post_data: Any, field_name: str = "mesh_file"
) -> tuple[str | None, str | None]:
    field = post_data.get(field_name)
    if field is None:
        return None, None
    filename = getattr(field, "filename", None) or None
    if hasattr(field, "file"):
        raw_bytes = field.file.read()
        if isinstance(raw_bytes, bytes):
            return raw_bytes.decode("utf-8"), filename
        return str(raw_bytes), filename
    if isinstance(field, bytes):
        return field.decode("utf-8"), filename
    if isinstance(field, str):
        return field, filename
    return None, filename


async def _extract_upload_text(post_data: Any, field_name: str = "mesh_file") -> str | None:
    text, _ = await _extract_upload_with_name(post_data, field_name)
    return text


def _format_setup_error_de(exc: Exception) -> str:
    detail = str(exc).strip()
    lower = detail.lower()
    if "invalid arguments" in lower:
        return (
            "Start der Mesh-Bridge fehlgeschlagen: Ungültige Argumente beim Anbinden "
            "der Client-Unicast-Adresse. Prüfe, ob eine gültige, freie und eindeutige "
            "Client-Unicast-Adresse (z. B. 0x5C00) angegeben ist und zur bereits "
            "importierten Node-Konfiguration passt."
        )
    if "bound net key not found" in lower:
        return (
            "Start der Mesh-Bridge fehlgeschlagen: Der zugehörige Network-Key (NetKey) "
            "für den AppKey wurde im Bluetooth-Mesh-Speicher nicht gefunden. Bitte prüfe "
            "die SANlightMesh.json und versuche es erneut."
        )
    if "already in use" in lower:
        return (
            "Start der Mesh-Bridge fehlgeschlagen: Der Bluetooth-Mesh-Node ist noch "
            "belegt. Bitte warte einen Moment oder starte das Add-on neu."
        )
    return f"Start der Mesh-Bridge fehlgeschlagen: {detail}"


def _parse_unicast_address(raw: str) -> int:
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Client-Unicast-Adresse darf nicht leer sein.")
    try:
        value = int(cleaned, 0)
    except ValueError as exc:
        raise ValueError(
            f"Ungültige Client-Unicast-Adresse: {cleaned!r} (erwartet z. B. 0x5C00)."
        ) from exc
    if not (0x0001 <= value <= 0x7FFF):
        raise ValueError(
            f"Client-Unicast-Adresse 0x{value:04X} liegt außerhalb des gültigen "
            "Bereichs (0x0001..0x7FFF)."
        )
    return value


def _is_configured(runtime: WebRuntime) -> bool:
    state = runtime.state_store.load()
    return (
        state.adapter is not None
        and state.client_unicast_address is not None
        and state.mesh_json_raw is not None
        and runtime.mesh_config is not None
    )


def _pop_flash(runtime: WebRuntime) -> tuple[str | None, str | None]:
    flash = getattr(runtime, "flash_message", None)
    if flash is None:
        return None, None
    setattr(runtime, "flash_message", None)
    kind, msg = flash
    if kind == "error":
        return msg, None
    return None, msg


def _set_flash(runtime: WebRuntime, kind: str, message: str) -> None:
    setattr(runtime, "flash_message", (kind, message))


def create_web_app(runtime: WebRuntime) -> web.Application:
    """Create the aiohttp Application for the Home Assistant Ingress Web UI."""
    app = web.Application(client_max_size=16 * 1024 * 1024)

    async def handle_index(_request: web.Request) -> web.Response:
        flash_error, flash_info = _pop_flash(runtime)
        if not _is_configured(runtime):
            html_doc = _render_setup_page(
                runtime, error=flash_error, info=flash_info
            )
        else:
            html_doc = _render_status_page(
                runtime, error=flash_error, info=flash_info
            )
        return web.Response(text=html_doc, content_type="text/html")

    async def handle_setup(request: web.Request) -> web.Response:
        post_data = await request.post()
        raw_adapter = str(post_data.get("adapter") or "")
        raw_client_addr = str(post_data.get("client_address") or "").strip()

        try:
            uploaded_raw, uploaded_name = await _extract_upload_with_name(
                post_data, "mesh_file"
            )
        except UnicodeDecodeError:
            return web.Response(
                text=_render_setup_page(
                    runtime,
                    error="Die hochgeladene SANlightMesh.json ist kein gültiges UTF-8.",
                    selected_adapter=raw_adapter,
                    client_address_value=raw_client_addr,
                ),
                status=400,
                content_type="text/html",
            )

        if uploaded_raw is not None and uploaded_raw.strip():
            mesh_raw = uploaded_raw
            mesh_filename = uploaded_name
            try:
                mesh_config = parse_sanlight_mesh_json(mesh_raw)
            except MeshParseError as exc:
                return web.Response(
                    text=_render_setup_page(
                        runtime,
                        error=f"Ungültige SANlightMesh.json: {exc}",
                        selected_adapter=raw_adapter,
                        client_address_value=raw_client_addr,
                    ),
                    status=400,
                    content_type="text/html",
                )
        elif runtime.pending_setup is not None:
            mesh_raw = runtime.pending_setup.mesh_json_raw
            mesh_config = runtime.pending_setup.mesh_config
            mesh_filename = runtime.pending_setup.filename
        else:
            mesh_raw = None
            mesh_config = None
            mesh_filename = None

        try:
            adapter = validate_usb_adapter(
                raw_adapter, _get_all_adapters(runtime), allow_onboard=True
            )
        except ValueError as exc:
            if mesh_raw is not None and mesh_config is not None:
                runtime.pending_setup = PendingSetup(
                    adapter=raw_adapter,
                    mesh_json_raw=mesh_raw,
                    mesh_config=mesh_config,
                    filename=mesh_filename,
                )
            return web.Response(
                text=_render_setup_page(
                    runtime,
                    error=f"Ungültiger Bluetooth-Adapter: {exc}",
                    selected_adapter=raw_adapter,
                    client_address_value=raw_client_addr,
                ),
                status=400,
                content_type="text/html",
            )

        if mesh_raw is None or mesh_config is None:
            return web.Response(
                text=_render_setup_page(
                    runtime,
                    error="Bitte eine gültige SANlightMesh.json hochladen.",
                    selected_adapter=adapter,
                    client_address_value=raw_client_addr,
                ),
                status=400,
                content_type="text/html",
            )

        if raw_client_addr:
            try:
                client_address = _parse_unicast_address(raw_client_addr)
            except ValueError as exc:
                runtime.pending_setup = PendingSetup(
                    adapter=adapter,
                    mesh_json_raw=mesh_raw,
                    mesh_config=mesh_config,
                    filename=mesh_filename,
                )
                return web.Response(
                    text=_render_setup_page(
                        runtime,
                        error=str(exc),
                        selected_adapter=adapter,
                        require_client_address=True,
                        client_address_value=raw_client_addr,
                    ),
                    status=400,
                    content_type="text/html",
                )
        else:
            client_address = mesh_config.suggested_client_address

        if client_address is None:
            runtime.pending_setup = PendingSetup(
                adapter=adapter,
                mesh_json_raw=mesh_raw,
                mesh_config=mesh_config,
                filename=mesh_filename,
            )
            return web.Response(
                text=_render_setup_page(
                    runtime,
                    selected_adapter=adapter,
                    require_client_address=True,
                    client_address_value=raw_client_addr,
                ),
                status=200,
                content_type="text/html",
            )

        runtime.pending_setup = None
        try:
            await runtime.apply_setup(adapter, mesh_raw, mesh_config, client_address)
        except Exception as exc:
            _LOGGER.exception("Start der Mesh-Bridge fehlgeschlagen")
            runtime.pending_setup = PendingSetup(
                adapter=adapter,
                mesh_json_raw=mesh_raw,
                mesh_config=mesh_config,
                filename=mesh_filename,
            )
            return web.Response(
                text=_render_setup_page(
                    runtime,
                    error=_format_setup_error_de(exc),
                    selected_adapter=adapter,
                    client_address_value=raw_client_addr,
                ),
                status=500,
                content_type="text/html",
            )
        _set_flash(
            runtime,
            "info",
            "Einrichtung erfolgreich gespeichert und Mesh-Bridge gestartet.",
        )
        raise web.HTTPFound("./")

    async def handle_reimport_preview(request: web.Request) -> web.Response:
        if not _is_configured(runtime) or runtime.mesh_config is None:
            return web.Response(
                text=_render_setup_page(
                    runtime,
                    error="Bitte zuerst die Ersteinrichtung abschließen.",
                ),
                status=400,
                content_type="text/html",
            )

        post_data = await request.post()
        try:
            candidate_raw = await _extract_upload_text(post_data, "mesh_file")
        except UnicodeDecodeError:
            return web.Response(
                text=_render_status_page(
                    runtime,
                    error="Die hochgeladene SANlightMesh.json ist kein gültiges UTF-8.",
                ),
                status=400,
                content_type="text/html",
            )

        if not candidate_raw or not candidate_raw.strip():
            return web.Response(
                text=_render_status_page(
                    runtime,
                    error="Bitte eine gültige SANlightMesh.json für den Re-Import auswählen.",
                ),
                status=400,
                content_type="text/html",
            )

        try:
            candidate_config = parse_sanlight_mesh_json(candidate_raw)
        except MeshParseError as exc:
            return web.Response(
                text=_render_status_page(
                    runtime,
                    error=f"Ungültige SANlightMesh.json: {exc}",
                ),
                status=400,
                content_type="text/html",
            )

        diff = compute_mesh_diff(runtime.mesh_config, candidate_config)
        runtime.staged_reimport = StagedReimport(
            candidate_raw=candidate_raw,
            candidate_config=candidate_config,
            diff=diff,
        )
        raise web.HTTPFound("../")

    async def handle_reimport_confirm(_request: web.Request) -> web.Response:
        staged = runtime.staged_reimport
        if staged is None:
            return web.Response(
                text=_render_status_page(
                    runtime,
                    error="Kein ausstehender Re-Import zum Bestätigen vorhanden.",
                ),
                status=400,
                content_type="text/html",
            )

        runtime.staged_reimport = None
        await runtime.apply_reimport(
            staged.diff, staged.candidate_config, staged.candidate_raw
        )
        _set_flash(
            runtime,
            "info",
            "Re-Import erfolgreich übernommen und MQTT-Entitäten aktualisiert.",
        )
        raise web.HTTPFound("../")

    async def handle_reimport_cancel(_request: web.Request) -> web.Response:
        runtime.staged_reimport = None
        _set_flash(
            runtime,
            "info",
            "Re-Import abgebrochen. Aktive Konfiguration unverändert.",
        )
        raise web.HTTPFound("../")

    async def handle_test_poll(request: web.Request) -> web.Response:
        if runtime.command_queue is None:
            _set_flash(runtime, "error", "Mesh-Bridge ist nicht aktiv.")
            raise web.HTTPFound("../")
        post_data = await request.post()
        try:
            addr = _parse_unicast_address(str(post_data.get("addr") or ""))
        except ValueError as exc:
            _set_flash(runtime, "error", str(exc))
            raise web.HTTPFound("../")
        status = await runtime.command_queue.poll_lamp(addr)
        if status is not None:
            _set_flash(
                runtime,
                "info",
                f"Antwort von 0x{addr:04X}: "
                f"{f'{status.brightness}%' if status.is_on else 'Aus (0%)'}.",
            )
        else:
            _set_flash(
                runtime,
                "error",
                f"Keine Antwort von 0x{addr:04X} auf Status-Abfrage (0xC80A8B).",
            )
        raise web.HTTPFound("../")

    async def handle_test_brightness(request: web.Request) -> web.Response:
        if runtime.command_queue is None:
            _set_flash(runtime, "error", "Mesh-Bridge ist nicht aktiv.")
            raise web.HTTPFound("../")
        post_data = await request.post()
        try:
            addr = _parse_unicast_address(str(post_data.get("addr") or ""))
            brightness = int(str(post_data.get("brightness") or "50"))
        except ValueError as exc:
            _set_flash(runtime, "error", str(exc))
            raise web.HTTPFound("../")
        acked = await runtime.command_queue.set_brightness(addr, brightness)
        if acked:
            _set_flash(
                runtime,
                "info",
                f"ACK von 0x{addr:04X} erhalten (Befehl {brightness}% / 0xC60A8B).",
            )
        else:
            _set_flash(
                runtime,
                "error",
                f"Kein ACK von 0x{addr:04X} auf {brightness}%-Befehl (0xC60A8B).",
            )
        raise web.HTTPFound("../")

    async def handle_switch_adapter(request: web.Request) -> web.Response:
        state = runtime.state_store.load()
        if runtime.mesh_config is None or state.mesh_json_raw is None or state.client_unicast_address is None:
            _set_flash(runtime, "error", "Bitte zuerst die Ersteinrichtung abschließen.")
            raise web.HTTPFound("./")
        post_data = await request.post()
        raw_adapter = str(post_data.get("adapter") or "")
        try:
            adapter = validate_usb_adapter(
                raw_adapter, _get_all_adapters(runtime), allow_onboard=True
            )
            await runtime.apply_setup(
                adapter,
                state.mesh_json_raw,
                runtime.mesh_config,
                state.client_unicast_address,
            )
        except Exception as exc:
            _LOGGER.exception("Adapterwechsel fehlgeschlagen")
            _set_flash(runtime, "error", f"Adapterwechsel fehlgeschlagen: {exc}")
            raise web.HTTPFound("./")
        _set_flash(
            runtime,
            "info",
            f"Bluetooth-Adapter auf {adapter} gewechselt und Mesh-Bridge neu gestartet.",
        )
        raise web.HTTPFound("./")

    app.router.add_get("/", handle_index)
    app.router.add_post("/setup", handle_setup)
    app.router.add_post("/adapter", handle_switch_adapter)
    app.router.add_post("/test/poll", handle_test_poll)
    app.router.add_post("/test/brightness", handle_test_brightness)
    app.router.add_post("/reimport/preview", handle_reimport_preview)
    app.router.add_post("/reimport/confirm", handle_reimport_confirm)
    app.router.add_post("/reimport/cancel", handle_reimport_cancel)
    return app
