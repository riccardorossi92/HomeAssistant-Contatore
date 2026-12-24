"""Versione della cache dei token PCF salvata in .storage.

Senza, un riavvio di Home Assistant entro i 10 minuti di validità
perderebbe un token ancora attivo lato distributore (vedi token_cache.py).
"""
from __future__ import annotations

import asyncio

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from ...const import DOMAIN
from .token_cache import TokenAttivo, TokenCache

_VERSIONE = 1
# Chiave a parte e non dentro hass.data[DOMAIN], che contiene i coordinator.
_CHIAVE_STORE = f"{DOMAIN}.pcf_token"


class TokenCachePersistente(TokenCache):
    """TokenCache che sopravvive ai riavvii."""

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__()
        self._store: Store[dict[str, dict]] = Store(hass, _VERSIONE, _CHIAVE_STORE, private=True)
        self._caricato = False
        self._lock_caricamento = asyncio.Lock()

    async def _async_carica(self) -> None:
        async with self._lock_caricamento:
            if self._caricato:
                return
            for chiave, voce in (await self._store.async_load() or {}).items():
                self._token.setdefault(chiave, TokenAttivo(voce["token"], voce["scadenza"]))
            self._caricato = True

    async def _async_salva(self) -> None:
        # I token scaduti non servono più: non restano nel file.
        self._token = {k: v for k, v in self._token.items() if v.residuo()}
        await self._store.async_save(
            {k: {"token": v.token, "scadenza": v.scadenza} for k, v in self._token.items()}
        )

    async def async_leggi(self, chiave: str) -> TokenAttivo | None:
        await self._async_carica()
        return await super().async_leggi(chiave)

    async def async_scrivi(self, chiave: str, token: str) -> None:
        await self._async_carica()
        await super().async_scrivi(chiave, token)
        await self._async_salva()

    async def async_dimentica(self, chiave: str) -> None:
        await self._async_carica()
        await super().async_dimentica(chiave)
        await self._async_salva()


_DATI: HassKey[TokenCachePersistente] = HassKey(_CHIAVE_STORE)


@callback
def token_cache(hass: HomeAssistant) -> TokenCachePersistente:
    """La cache unica di questa istanza di Home Assistant."""
    if _DATI not in hass.data:
        hass.data[_DATI] = TokenCachePersistente(hass)
    return hass.data[_DATI]
