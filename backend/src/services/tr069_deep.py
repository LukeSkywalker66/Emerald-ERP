"""Lectura profunda TR-069 desde GenieACS (NBI).

Extrae del modelo de datos del dispositivo (TR-098 `InternetGatewayDevice` y,
si aplica, TR-181 `Device`) información útil para diagnóstico:
- identidad del CPE (vendor, modelo, firmware, ACS);
- SSIDs (nombre, banda, canal, habilitado);
- hosts conectados (MAC, IP, nombre) con banda/SSID/señal cuando el CPE las
  reporta (AssociatedDevice / X_HW_RSSI);
- snapshot persistido en `cpe_devices`, `cpe_hosts` y `cpe_wifi_status`.

Los valores en GenieACS vienen como `{"_value": ..., "_object": ...}` para
escalares, y dicts anidados para tablas/instancias.
"""
import re
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from src.clients import genieacs
from src.models.cpe import CpeDevice, CpeHost, CpeWifiStatus


def _scalar(node: Optional[dict], key: str):
    v = (node or {}).get(key)
    if isinstance(v, dict):
        return v.get("_value")
    return v


def _instances(node: Optional[dict]) -> dict:
    """Instancias de una tabla TR-098/TR-181 (excluye metadatos `_*`)."""
    out: dict = {}
    if isinstance(node, dict):
        for k, v in node.items():
            if not str(k).startswith("_"):
                out[k] = v
    return out


def _band_for_index(index: str) -> Optional[str]:
    """Convención Huawei TR-098: índices >= 5 son 5 GHz, el resto 2.4 GHz."""
    if not re.fullmatch(r"\d+", str(index)):
        return None
    return "5" if int(index) >= 5 else "2.4"


def _root(dev: dict) -> dict:
    """Devuelve el modelo raíz: TR-098 (Huawei) o TR-181 (Device.*)."""
    if isinstance(dev.get("InternetGatewayDevice"), dict):
        return dev["InternetGatewayDevice"]
    if isinstance(dev.get("Device"), dict):
        return dev["Device"]
    return {}


def parse_device(dev: Optional[dict]) -> dict:
    """Identidad del CPE desde `_deviceId` + raíz del modelo."""
    if not dev:
        return {}
    di = dev.get("_deviceId") or {}
    root = _root(dev)
    di_info = root.get("DeviceInfo") or {}
    mgmt = root.get("ManagementServer") or {}
    return {
        "device_id": dev.get("_id"),
        "serial_number": di.get("_SerialNumber"),
        "vendor": di.get("_Manufacturer"),
        "model_name": di.get("_ProductClass") or di.get("_ModelName"),
        "software_version": _scalar(di_info, "SoftwareVersion"),
        "online": True,
        "last_inform": dev.get("_lastInform"),
        "acs_url": _scalar(mgmt, "URL"),
    }


def _parse_wlan(dev: dict) -> list[dict]:
    root = _root(dev)
    # TR-098: InternetGatewayDevice.LANDevice.1.WLANConfiguration.{i}
    lan_dev = (root.get("LANDevice") or {}).get("1") or {}
    wlan = lan_dev.get("WLANConfiguration") or {}
    ssids = []
    for idx, w in _instances(wlan).items():
        ssids.append(
            {
                "index": idx,
                "ssid": _scalar(w, "SSID"),
                "band": _band_for_index(idx),
                "channel": _scalar(w, "Channel"),
                "enabled": _scalar(w, "Enable"),
                "bssid": _scalar(w, "BSSID"),
            }
        )
    if ssids:
        return ssids
    # TR-181: Device.WiFi.SSID.{i} + Device.WiFi.Radio.{i}
    wifi = root.get("WiFi") or {}
    ssid_node = wifi.get("SSID") or {}
    radio_node = wifi.get("Radio") or {}
    radios = {k: _scalar(v, "OperatingFrequencyBand") for k, v in _instances(radio_node).items()}
    for idx, s in _instances(ssid_node).items():
        band = None
        ref = _scalar(s, "LowerLayers")
        if ref and ref in radios:
            fb = radios[ref] or ""
            band = "2.4" if "2.4" in fb else ("5" if "5" in fb else None)
        ssids.append(
            {
                "index": idx,
                "ssid": _scalar(s, "SSID"),
                "band": band,
                "channel": _scalar(s, "X_HW_Channel") or None,
                "enabled": _scalar(s, "Enable"),
                "bssid": _scalar(s, "BSSID"),
            }
        )
    return ssids


def _parse_hosts(dev: dict) -> list[dict]:
    root = _root(dev)
    lan_dev = (root.get("LANDevice") or {}).get("1") or {}
    hosts_node = (lan_dev.get("Hosts") or {}).get("Host") or {}
    hosts = []
    for idx, h in _instances(hosts_node).items():
        stats = h.get("X_HW_Stats") or {}
        hosts.append(
            {
                "index": idx,
                "mac": _scalar(h, "MACAddress"),
                "ip": _scalar(h, "IPAddress"),
                "hostname": _scalar(h, "HostName"),
                "layer2": _scalar(h, "Layer2Interface"),
                "interface_type": _scalar(h, "InterfaceType"),
                "rssi": _scalar(h, "X_HW_RSSI"),
                "rx_bytes": _scalar(stats, "BytesReceived"),
                "tx_bytes": _scalar(stats, "BytesSent"),
                "rate": _scalar(h, "X_HW_NegotiatedRate"),
            }
        )
    return hosts


def _ssid_index_from_layer2(layer2: Optional[str]) -> Optional[str]:
    """Índice WLANConfiguration desde un Layer2Interface (ej. ...WLANConfiguration.5)."""
    if not layer2:
        return None
    m = re.search(r"WLANConfiguration\.(\d+)", layer2)
    return m.group(1) if m else None


def _parse_associated(dev: dict) -> dict[str, dict]:
    """Mapeo MAC → {ssid, band, rssi} desde AssociatedDevice (si el CPE lo reporta)."""
    root = _root(dev)
    lan_dev = (root.get("LANDevice") or {}).get("1") or {}
    wlan = lan_dev.get("WLANConfiguration") or {}
    out: dict[str, dict] = {}
    for idx, w in _instances(wlan).items():
        assoc = w.get("AssociatedDevice") or {}
        for k, a in _instances(assoc).items():
            mac = _scalar(a, "AssociatedDeviceMACAddress")
            rssi = _scalar(a, "AssociatedDeviceSignalStrength")
            if not mac:
                continue
            key = (mac or "").lower()
            out[key] = {
                "mac": mac,
                "rssi": _to_int(rssi),
                "ssid": _scalar(w, "SSID"),
                "band": _band_for_index(idx),
            }
    return out


def _to_int(v) -> Optional[int]:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def host_indices(dev: Optional[dict]) -> list[str]:
    """Índices de instancias `Hosts.Host.{i}` presentes en el modelo."""
    if not dev:
        return []
    root = _root(dev)
    lan_dev = (root.get("LANDevice") or {}).get("1") or {}
    hosts_node = (lan_dev.get("Hosts") or {}).get("Host") or {}
    return sorted(_instances(hosts_node).keys())


def wlan_indices(dev: Optional[dict]) -> list[str]:
    """Índices de instancias `WLANConfiguration.{i}` presentes en el modelo."""
    if not dev:
        return []
    root = _root(dev)
    lan_dev = (root.get("LANDevice") or {}).get("1") or {}
    wlan = lan_dev.get("WLANConfiguration") or {}
    return sorted(_instances(wlan).keys())


def parse_deep(dev: Optional[dict]) -> dict:
    """Parseo completo del dispositivo en un dict listo para el endpoint."""
    if not dev:
        return {"device": {}, "ssids": [], "hosts": [], "has_rssi": False}
    device = parse_device(dev)
    ssids = _parse_wlan(dev)
    hosts_raw = _parse_hosts(dev)
    associated = _parse_associated(dev)

    ssid_by_index = {str(s.get("index")): s for s in ssids}

    hosts = []
    for h in hosts_raw:
        mac = (h.get("mac") or "").lower()
        assoc = associated.get(mac)
        layer2 = (h.get("layer2") or "").lower()
        itype = (h.get("interface_type") or "").lower()
        # Fuente principal: Layer2Interface → WLANConfiguration.{i} (SSID/banda).
        wlan_match = ssid_by_index.get(_ssid_index_from_layer2(h.get("layer2")))
        rssi = _to_int(h.get("rssi"))
        if rssi == 0:
            rssi = None  # 0 = sin señal/desconocido
        is_wifi = bool(wlan_match or assoc or rssi is not None or "802.11" in itype or "wlan" in layer2)
        is_ethernet = bool("ethernet" in itype or "802.3" in itype or "lanethernet" in layer2)
        hosts.append(
            {
                "mac": h.get("mac"),
                "ip": h.get("ip"),
                "hostname": h.get("hostname"),
                "kind": "wifi" if is_wifi else "lan",
                "interface": "ethernet" if is_ethernet else ("wifi" if is_wifi else None),
                "band": (wlan_match or {}).get("band") or (assoc.get("band") if assoc else None),
                "ssid": (wlan_match or {}).get("ssid") or (assoc.get("ssid") if assoc else None),
                "rssi": rssi if rssi is not None else (assoc.get("rssi") if assoc else None),
                "rx_bytes": h.get("rx_bytes"),
                "tx_bytes": h.get("tx_bytes"),
                "rate": h.get("rate"),
            }
        )

    return {
        "device": device,
        "ssids": ssids,
        "hosts": hosts,
        "has_rssi": any(h.get("rssi") is not None for h in hosts),
    }


def hosts_have_rssi(dev: Optional[dict]) -> bool:
    """True si el modelo ya trae señal (X_HW_RSSI) en al menos un host."""
    for h in _parse_hosts(dev):
        v = _to_int(h.get("rssi"))
        if v is not None and v != 0:
            return True
    return False


def persist_deep(db: Session, connection_id: int, serial: str, deep: dict) -> None:
    """Persiste el snapshot profundo en las tablas caché CPE."""
    now = datetime.now(timezone.utc)
    device = deep.get("device") or {}

    row = db.query(CpeDevice).filter(CpeDevice.serial_number == serial).first()
    if not row:
        row = CpeDevice(serial_number=serial)
        db.add(row)
    row.device_id = device.get("device_id")
    row.vendor = device.get("vendor")
    row.model_name = device.get("model_name")
    row.product_class = None
    row.software_version = device.get("software_version")
    row.last_inform = now
    row.online = True
    row.connection_id = connection_id
    row.synced_at = now

    ssids = deep.get("ssids") or []
    wifi = db.query(CpeWifiStatus).filter(CpeWifiStatus.connection_id == connection_id).first()
    if not wifi:
        wifi = CpeWifiStatus(connection_id=connection_id, serial_number=serial)
        db.add(wifi)
    for s in ssids:
        band = s.get("band")
        if band == "2.4":
            wifi.ssid_2g = s.get("ssid")
            wifi.channel_2g = _to_int(s.get("channel"))
            wifi.enabled_2g = bool(s.get("enabled"))
        elif band == "5":
            wifi.ssid_5g = s.get("ssid")
            wifi.channel_5g = _to_int(s.get("channel"))
            wifi.enabled_5g = bool(s.get("enabled"))
    wifi.synced_at = now

    for h in deep.get("hosts") or []:
        mac = h.get("mac")
        if not mac:
            continue
        host = (
            db.query(CpeHost)
            .filter(CpeHost.connection_id == connection_id, CpeHost.mac == mac)
            .first()
        )
        if not host:
            host = CpeHost(connection_id=connection_id, serial_number=serial, mac=mac)
            db.add(host)
        host.ip = h.get("ip")
        host.kind = h.get("kind") or "lan"
        host.band = h.get("band")
        host.ssid = h.get("ssid")
        host.rssi = h.get("rssi")
        host.last_seen = now
        host.synced_at = now

    db.commit()


def fetch_deep(pppoe: Optional[str], serial: Optional[str]) -> tuple[Optional[dict], dict]:
    """Resuelve el dispositivo en GenieACS y lo parsea en profundidad."""
    dev = genieacs.get_device_for_connection(pppoe, serial)
    deep = parse_deep(dev)
    return dev, deep
