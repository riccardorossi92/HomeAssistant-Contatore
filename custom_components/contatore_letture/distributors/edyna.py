"""Plugin distributore Edyna (portaledistributore.edyna.net, Alto Adige /
Südtirol, gruppo Alperia).

Sottile: tutta la logica reale vive in puf_common, parametrizzata sul
Portale qui sotto. Se domani Edyna diverge dagli altri portali Terranova
PUF, l'override va qui, senza toccare puf_common né vreti.py. Dettagli e
"perché" in documentation/protocols/edyna-protocol.md.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .puf_common.const import Portale
from .puf_common.coordinator import PufCoordinator
from .puf_common.sensor import build_puf_entities

DISPLAY_NAME = "Edyna"
# Confermata via query ARERA live (comuni di Bolzano e Salorno, 05/11/2026).
PIVA = "02689370217"
PORTALE = Portale(
    nome=DISPLAY_NAME,
    host="https://portaledistributore.edyna.net",
    percorso="/EIPPUF/EIPPUF/it-IT/dD4",
)

REQUIRED_INFO = [
    "Nome utente (non l'email) e password del portale Edyna "
    "(portaledistributore.edyna.net)",
    "Almeno un POD elettrico di prelievo già associato al tuo account sul portale",
]


def create_coordinator(hass: HomeAssistant, entry: ConfigEntry) -> PufCoordinator:
    return PufCoordinator(hass, entry, PORTALE)


def build_sensor_entities(hass, coordinator: PufCoordinator, entry: ConfigEntry) -> list:
    return build_puf_entities(hass, coordinator)
