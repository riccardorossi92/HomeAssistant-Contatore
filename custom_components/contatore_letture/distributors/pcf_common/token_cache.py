"""Cache del token PCF, condivisa tra tutti i client con le stesse credenziali.

Il distributore ammette un solo token attivo per utente: finché quello
emesso è valido (10 minuti) non se ne può chiedere un altro. Config flow,
opzioni e coordinator creano però ciascuno il proprio PcfApiClient: con la
cache dentro il client, il secondo chiederebbe un token mentre quello del
primo è ancora attivo. Su Unareti questo coincide con la pagina "Request
Rejected" del WAF, da cui il token attivo non è recuperabile.

Questo modulo non importa homeassistant, come api.py: la persistenza su
disco (per riusare il token dopo un riavvio) è in token_store.py.
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass

from .const import TOKEN_VALIDITY_SECONDS


@dataclass(frozen=True)
class TokenAttivo:
    """Un token e l'istante (epoch) oltre il quale è di sicuro scaduto."""

    token: str
    scadenza: float

    def residuo(self) -> float:
        """Secondi alla scadenza; 0 se scaduto.

        Oltre la validità massima l'orologio di sistema è tornato indietro:
        la scadenza salvata non significa più nulla.
        """
        residuo = self.scadenza - time.time()
        return residuo if 0 < residuo <= TOKEN_VALIDITY_SECONDS else 0.0


def chiave_token(base_url: str, client_id: str, secret_id: str) -> str:
    """Chiave della cache: un hash, così le credenziali non finiscono nel file.

    Comprende il Secret ID: un token ottenuto con un secret non deve far
    passare per valido un secret diverso.
    """
    testo = "\0".join((base_url.rstrip("/"), client_id, secret_id))
    return hashlib.sha256(testo.encode()).hexdigest()


class TokenCache:
    """Token attivi per chiave, solo in memoria."""

    def __init__(self) -> None:
        self._token: dict[str, TokenAttivo] = {}
        self._lock: dict[str, asyncio.Lock] = {}

    def lock(self, chiave: str) -> asyncio.Lock:
        """Lock da tenere mentre si legge o si rinnova il token di 'chiave'."""
        return self._lock.setdefault(chiave, asyncio.Lock())

    async def async_leggi(self, chiave: str) -> TokenAttivo | None:
        """Token non ancora scaduto, o None."""
        attivo = self._token.get(chiave)
        return attivo if attivo and attivo.residuo() else None

    async def async_scrivi(self, chiave: str, token: str) -> None:
        """Salva un token appena ottenuto.

        Vale anche per un token recuperato da un 409, di cui non si conosce
        l'età: la scadenza è quella massima possibile. Se scade prima, il
        distributore risponde 401 e il client ne chiede uno nuovo.
        """
        self._token[chiave] = TokenAttivo(token, time.time() + TOKEN_VALIDITY_SECONDS)

    async def async_dimentica(self, chiave: str) -> None:
        """Scarta un token rifiutato dal distributore."""
        self._token.pop(chiave, None)
