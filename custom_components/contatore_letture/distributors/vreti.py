"""Plugin distributore V-Reti (snc.v-reti.it: Verona, Vicenza, Grezzana -
gruppo AGSM AIM, ex Megareti).

Sottile: tutta la logica reale vive in puf_common, parametrizzata sul
Portale qui sotto. Stesso portale Terranova PUF di Edyna: provato dal vivo
il 16/12/2026 con scripts/verify_puf_login.py (login, griglia Utenze, curve
orarie di un mese intero). Se domani V-Reti diverge, l'override va qui,
senza toccare puf_common né edyna.py. Dettagli in
documentation/protocols/v-reti-protocol.md.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .puf_common.const import Portale
from .puf_common.coordinator import PufCoordinator
from .puf_common.sensor import build_puf_entities

DISPLAY_NAME = "V-Reti"
# Fonte: registro imprese (vedi documentation/protocols/v-reti-protocol.md).
PIVA = "03178060236"
PORTALE = Portale(
    nome=DISPLAY_NAME,
    host="https://snc.v-reti.it",
    percorso="/EPUF/PUF/it-IT/D1E",
)

REQUIRED_INFO = [
    "Identificativo (nome utente) e password del Portale Utente V-Reti (snc.v-reti.it)",
    "Almeno un POD elettrico di prelievo già associato al tuo account e validato "
    "dal distributore",
]


def create_coordinator(hass: HomeAssistant, entry: ConfigEntry) -> PufCoordinator:
    return PufCoordinator(hass, entry, PORTALE)


def build_sensor_entities(hass, coordinator: PufCoordinator, entry: ConfigEntry) -> list:
    return build_puf_entities(hass, coordinator)
