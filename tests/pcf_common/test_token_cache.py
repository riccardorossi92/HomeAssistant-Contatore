"""Test sulla condivisione del token PCF tra client diversi.

Il distributore ammette un solo token attivo: _Server risponde a una seconda
requestToken, finché il primo è valido, con la pagina del WAF vista su Unareti.
"""
import asyncio
import json
import time
from datetime import date
from unittest.mock import patch

import pytest

from custom_components.contatore_letture.distributors.pcf_common import api as api_mod
from custom_components.contatore_letture.distributors.pcf_common import (
    config_flow_helpers,
    token_store,
)
from custom_components.contatore_letture.distributors.pcf_common.api import (
    PcfApiClient,
    PcfApiError,
    PcfAuthError,
)
from custom_components.contatore_letture.distributors.pcf_common.token_cache import (
    TokenAttivo,
    TokenCache,
    chiave_token,
)

URL = "https://example.invalid/misure"
POD = {"pod": "IT001E00000001", "df": "RSSMRA80A01F205X"}
PAGINA_WAF = "<html><title>Request Rejected</title>Your support ID is: 1</html>"
GIORNI = (date(2026, 11, 1), date(2026, 11, 30))


class _Risposta:
    url = URL
    headers: dict = {}

    def __init__(self, status, corpo):
        self.status = status
        self._testo = corpo if isinstance(corpo, str) else json.dumps(corpo)

    async def text(self):
        await asyncio.sleep(0)
        return self._testo

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Server:
    def __init__(self):
        self.attivo = None
        self.emessi = 0
        self.richieste_token = 0

    def post(self, url, json=None, headers=None):
        if url.endswith("requestToken"):
            self.richieste_token += 1
            if self.attivo:
                return _Risposta(200, PAGINA_WAF)
            if json["secretId"] != "sid":
                return _Risposta(401, {"esito": 1, "message": "Dati non validi"})
            self.emessi += 1
            self.attivo = f"TOKEN-{self.emessi}"
            return _Risposta(200, {"esito": 0, "token": self.attivo})
        if headers["Authorization"] != self.attivo:
            return _Risposta(401, {"esito": 1, "message": "Token non valido"})
        return _Risposta(200, {"esito": 0, "ticket": "TICKET-1"})


def _client(server, cache=None, secret="sid"):
    return PcfApiClient(server, "cid", secret, URL, cache)


async def test_senza_condivisione_il_secondo_client_viene_bloccato():
    """Il problema di partenza."""
    server = _Server()
    await _client(server).async_validate_credentials()
    with pytest.raises(PcfApiError, match="Request Rejected"):
        await _client(server).request_export(*GIORNI, [POD])


async def test_client_diversi_riusano_il_token():
    server, cache = _Server(), TokenCache()
    await _client(server, cache).async_validate_credentials()
    await _client(server, cache).async_validate_credentials()
    assert await _client(server, cache).request_export(*GIORNI, [POD]) == "TICKET-1"
    assert server.richieste_token == 1


async def test_client_concorrenti_chiedono_un_solo_token():
    server, cache = _Server(), TokenCache()
    await asyncio.gather(*(_client(server, cache).async_assicura_token() for _ in range(5)))
    assert server.richieste_token == 1


async def test_secret_diverso_non_passa_per_valido():
    server, cache = _Server(), TokenCache()
    await _client(server, cache).async_validate_credentials()
    server.attivo = None
    with pytest.raises(PcfAuthError):
        await _client(server, cache, secret="sbagliato").async_validate_credentials()


async def test_export_rinnova_una_volta_un_token_rifiutato():
    server, cache = _Server(), TokenCache()
    client = _client(server, cache)
    await client.async_assicura_token()
    server.attivo = None  # scaduto lato server prima del previsto
    assert await client.request_export(*GIORNI, [POD]) == "TICKET-1"
    assert server.richieste_token == 2


async def test_rifiuto_di_un_token_gia_sostituito_non_scarta_il_nuovo():
    server, cache = _Server(), TokenCache()
    client = _client(server, cache)
    await client.async_assicura_token()
    assert await client._get_token(rifiutato="TOKEN-VECCHIO") == "TOKEN-1"
    assert server.richieste_token == 1


async def test_vicino_alla_scadenza_aspetta_prima_di_rinnovare():
    server, cache = _Server(), TokenCache()
    server.attivo = "VECCHIO"
    cache._token[chiave_token(URL, "cid", "sid")] = TokenAttivo("VECCHIO", time.time() + 10)
    attese = []

    async def _sleep(secondi):
        if secondi:
            attese.append(secondi)
            server.attivo = None

    with patch.object(api_mod.asyncio, "sleep", _sleep):
        assert await _client(server, cache)._get_token() == "TOKEN-1"
    assert len(attese) == 1
    assert 10 <= attese[0] <= 11


@pytest.mark.parametrize("delta", [-1, 3600])
def test_scadenza_passata_o_impossibile(delta):
    """3600: l'orologio di sistema è tornato indietro."""
    assert TokenAttivo("T", time.time() + delta).residuo() == 0


async def test_config_flow_usa_un_solo_token(hass):
    server = _Server()
    with patch.object(config_flow_helpers, "async_get_clientsession", return_value=server):
        assert await config_flow_helpers.async_valida_credenziali(hass, "cid", "sid", URL) is None
        errore, verifica = await config_flow_helpers.async_valida_pod(
            hass, "cid", "sid", POD["pod"], POD["df"], URL
        )
    assert errore is None
    assert verifica[0] == "TICKET-1"
    assert server.richieste_token == 1


async def test_il_token_sopravvive_a_un_riavvio(hass, hass_storage):
    server = _Server()
    await _client(server, token_store.token_cache(hass)).async_assicura_token()

    salvato = hass_storage["contatore_letture.pcf_token"]["data"]
    # Le credenziali non finiscono nel file: la chiave è un hash.
    assert list(salvato) == [chiave_token(URL, "cid", "sid")]

    dopo_riavvio = token_store.TokenCachePersistente(hass)
    await _client(server, dopo_riavvio).request_export(*GIORNI, [POD])
    assert server.richieste_token == 1
