"""Login Areti (areariservataclienti.areti.it) e contesto Aura.

Non è il login standard "Salesforce Community" (`POST .../s/login`): Areti
mette davanti al sito Lightning una vecchia pagina di login
Visualforce/JSF (`AretiLoginURL`). Tre passaggi, tutti verificati su
cattura reale il 04/09/2026 con credenziali vere - dettagli completi e
"perché" in documentation/protocols/areti-protocol.md, sezione "Login":

  1. GET AretiLoginURL -> HTML con 3 campi nascosti (ViewState/
     ViewStateVersion/ViewStateMAC) da rileggere ad ogni tentativo.
  2. POST AretiLoginURL?refURL=... con email/password + quei 3 campi ->
     header 'Location' con un URL contenente un ticket ('cshc=...').
     NESSUN passaggio OTP osservato in questa cattura.
  3. GET quell'URL (secur/frontdoor.jsp) -> imposta i cookie di sessione
     veri (sid, sid_Client, ...).

Da lì, GET della home (/s/) carica l'area riservata loggata: la pagina
porta fwuid, l'id 'loaded' e - offuscato in una chiave JSON letta al
contrario ("eikoocnekot" = "tokencookie") - il NOME di un cookie che
contiene il vero aura.token da mandare in ogni chiamata successiva
(api.py). Tutti e quattro (fwuid/loaded/token/i cookie di sessione) vanno
riletti ad ogni login: non sono hardcodabili (fwuid cambia ad ogni
release Salesforce, il nome del cookie-token non è garantito restare
'__Host-ERIC_PROD-<numero>').

Su alcuni account (osservato il 18/09/2026, non nella cattura originale
del 04/09/2026) la GET della home non porta subito alla pagina vera, ma
a due ponti in sequenza - un redirect JAVASCRIPT verso
loginflow/loginFlowOnly.apexp, poi una pagina "completa la procedura di
accesso" con un link verso loginflow/loginFlow.apexp?...&sparkID=
ARIA_MaintenanceFlow che risponde con un vero redirect HTTP 302 alla
home - gestiti da _async_segui_ponti_login, vedi il suo docstring.

Non essendoci un refresh_token (a differenza di E-Distribuzione), il
coordinator rifà login da zero ad ogni ciclo (una volta al giorno):
evita di dover gestire la scadenza della sessione a metà catena, al
prezzo di qualche richiesta in più che a questa cadenza è irrilevante.
"""
from __future__ import annotations

import logging
import re
import ssl
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from html import unescape as _unescape_html
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp

from .certificati import (
    async_recupera_intermedio,
    e_intermedio_mancante,
    intermedi_recuperati,
)
from .const import (
    BASE_URL,
    HOME_URL,
    HOST_LOGIN_AMMESSI,
    LOGIN_URL,
)

_LOGGER = logging.getLogger(__name__)

_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

# Azione del form della pagina "Aggiorna password" (vedi AretiPasswordDaCambiare).
_MARCATORE_CAMBIO_PASSWORD = "ARIA_ResetPasswordVF"

# Pagina di atterraggio dopo il login: qualunque pagina valida del
# portale va bene (verificato con questa), non deve necessariamente
# essere la home.
_REF_URL = f"{BASE_URL}/portaleareti/CommunitiesLanding"

# Il server di Areti manda in handshake TLS SOLO il proprio certificato,
# senza l'intermedio che completa la catena fino alla radice attendibile
# (verificato con 'openssl s_client -showcerts' il 04/09/2026, su tutti e
# 3 gli IP edge dietro cui gira il sito - sistematico, non un caso
# isolato). Un client "nudo" (verificato: un Python appena installato da
# python.org su macOS) fallisce con "unable to get local issuer
# certificate" nonostante il certificato del sito sia valido - non è un
# problema del client né un certificato non valido, è il server che non
# completa la catena. Stesso rischio in un ambiente Home Assistant
# minimale (es. container senza cache di intermedi). Fix: aggiungere
# esplicitamente l'intermedio mancante (pubblico, scaricato una tantum
# dall'URL "CA Issuers" del certificato stesso, cacerts.digicert.com) al
# contesto SSL della sessione dedicata Areti. Dettagli completi in
# documentation/protocols/areti-protocol.md, "Gotcha TLS".
_DIGICERT_G2_TLS_RSA_SHA256_2020_CA1 = """-----BEGIN CERTIFICATE-----
MIIEyDCCA7CgAwIBAgIQDPW9BitWAvR6uFAsI8zwZjANBgkqhkiG9w0BAQsFADBh
MQswCQYDVQQGEwJVUzEVMBMGA1UEChMMRGlnaUNlcnQgSW5jMRkwFwYDVQQLExB3
d3cuZGlnaWNlcnQuY29tMSAwHgYDVQQDExdEaWdpQ2VydCBHbG9iYWwgUm9vdCBH
MjAeFw0yMTAzMzAwMDAwMDBaFw0zMTAzMjkyMzU5NTlaMFkxCzAJBgNVBAYTAlVT
MRUwEwYDVQQKEwxEaWdpQ2VydCBJbmMxMzAxBgNVBAMTKkRpZ2lDZXJ0IEdsb2Jh
bCBHMiBUTFMgUlNBIFNIQTI1NiAyMDIwIENBMTCCASIwDQYJKoZIhvcNAQEBBQAD
ggEPADCCAQoCggEBAMz3EGJPprtjb+2QUlbFbSd7ehJWivH0+dbn4Y+9lavyYEEV
cNsSAPonCrVXOFt9slGTcZUOakGUWzUb+nv6u8W+JDD+Vu/E832X4xT1FE3LpxDy
FuqrIvAxIhFhaZAmunjZlx/jfWardUSVc8is/+9dCopZQ+GssjoP80j812s3wWPc
3kbW20X+fSP9kOhRBx5Ro1/tSUZUfyyIxfQTnJcVPAPooTncaQwywa8WV0yUR0J8
osicfebUTVSvQpmowQTCd5zWSOTOEeAqgJnwQ3DPP3Zr0UxJqyRewg2C/Uaoq2yT
zGJSQnWS+Jr6Xl6ysGHlHx+5fwmY6D36g39HaaECAwEAAaOCAYIwggF+MBIGA1Ud
EwEB/wQIMAYBAf8CAQAwHQYDVR0OBBYEFHSFgMBmx9833s+9KTeqAx2+7c0XMB8G
A1UdIwQYMBaAFE4iVCAYlebjbuYP+vq5Eu0GF485MA4GA1UdDwEB/wQEAwIBhjAd
BgNVHSUEFjAUBggrBgEFBQcDAQYIKwYBBQUHAwIwdgYIKwYBBQUHAQEEajBoMCQG
CCsGAQUFBzABhhhodHRwOi8vb2NzcC5kaWdpY2VydC5jb20wQAYIKwYBBQUHMAKG
NGh0dHA6Ly9jYWNlcnRzLmRpZ2ljZXJ0LmNvbS9EaWdpQ2VydEdsb2JhbFJvb3RH
Mi5jcnQwQgYDVR0fBDswOTA3oDWgM4YxaHR0cDovL2NybDMuZGlnaWNlcnQuY29t
L0RpZ2lDZXJ0R2xvYmFsUm9vdEcyLmNybDA9BgNVHSAENjA0MAsGCWCGSAGG/WwC
ATAHBgVngQwBATAIBgZngQwBAgEwCAYGZ4EMAQICMAgGBmeBDAECAzANBgkqhkiG
9w0BAQsFAAOCAQEAkPFwyyiXaZd8dP3A+iZ7U6utzWX9upwGnIrXWkOH7U1MVl+t
wcW1BSAuWdH/SvWgKtiwla3JLko716f2b4gp/DA/JIS7w7d7kwcsr4drdjPtAFVS
slme5LnQ89/nD/7d+MS5EHKBCQRfz5eeLjJ1js+aWNJXMX43AYGyZm0pGrFmCW3R
bpD0ufovARTFXFZkAdl9h6g4U5+LXUZtXMYnhIHUfoyMo5tS58aI7Dd8KvvwVVo4
chDYABPPTHPbqjc1qCmBaZx2vN4Ye5DUys/vZwP9BFohFrH/6j/f3IL16/RZkiMN
JCqVJUzKoZHm1Lesh3Sz8W2jmdv51b2EQJ8HmA==
-----END CERTIFICATE-----
"""

# Il 27/11/2026 Areti ha riemesso il certificato del sito sotto un
# intermedio diverso, e il server continua a non mandarlo (issue #38). Il
# G2 qui sopra resta: non costa nulla e copre un ritorno al vecchio.
_DIGICERT_G5_TLS_RSA4096_SHA384_2021_CA1 = """-----BEGIN CERTIFICATE-----
MIIGuzCCBKOgAwIBAgIQDmRY51TsnMe6yDIx1flNWDANBgkqhkiG9w0BAQwFADBN
MQswCQYDVQQGEwJVUzEXMBUGA1UEChMORGlnaUNlcnQsIEluYy4xJTAjBgNVBAMT
HERpZ2lDZXJ0IFRMUyBSU0E0MDk2IFJvb3QgRzUwHhcNMjEwNDE0MDAwMDAwWhcN
MzEwNDEzMjM1OTU5WjBYMQswCQYDVQQGEwJVUzEXMBUGA1UEChMORGlnaUNlcnQs
IEluYy4xMDAuBgNVBAMTJ0RpZ2lDZXJ0IEc1IFRMUyBSU0E0MDk2IFNIQTM4NCAy
MDIxIENBMTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAMnB9AAUezLy
ZIJWqclXdCRODlmfOnlRYNvE3OR/WaHipH5TnngNfRz4nT97RDaZx9Mc5Sdo9c/R
7N7juzv/5XSQIRYp488dRYQOuej2QkdfDKHDBunwqa7shUpm+2NXouQbQqNi3Tkf
NURyVFntX+tL014KdjNr0w5KZXAzCsHTie0ZPb9JMn4MQfzKcfHcLDtytiHxCE5M
OjEpm6O4YDQgEoPvBXTvjD/SQu4JM+f4jRhPWFzdssuTEcyGy9po/0h2xoCP/exh
e8EabVWhqSgz5UWAG1Wn1gLsFzQwR3fYy882OiRJ+uqisbi+QIsD5Dhgmxfo4Voo
vUcvairFFdDwQp7nTwPL1p5iZ6u2OuZS/HI0d1Yj5p9aYpi6nZR+S+iJD0hBqtSw
EHmmAFzGgTwDBJqHKzanwvsyiUeGP7lmd323M8ZcRKGvRBjH8Caa4vZpkcYaKGAV
K/gDUr5vEUAfs30r0NC8cQpPLaLfkA/+tJOvSpRPiPkHk/I7xMq1bJ4zcdlqZ6CC
5hw76litkmt2mFFCg0/JtApRQavIfoaEvwrqxwTxg29ZjvE2tWo8YhwPRf4mogjQ
XsbgXLksXThVv5oVjhzKrrydwU1KNbzmmZNRWesFGYhq/aUCEmpROkhvcHqj7233
6gjU8xeBTxbB1KZM3oT9R9JoH3CGYZmrAgMBAAGjggGKMIIBhjASBgNVHRMBAf8E
CDAGAQH/AgEAMB0GA1UdDgQWBBSuupQzuu83TQvXGO9K5KENvAe2czAfBgNVHSME
GDAWgBRRMxztNkCvF9MlzWlo8q9OIz6zQTAOBgNVHQ8BAf8EBAMCAYYwHQYDVR0l
BBYwFAYIKwYBBQUHAwEGCCsGAQUFBwMCMHoGCCsGAQUFBwEBBG4wbDAkBggrBgEF
BQcwAYYYaHR0cDovL29jc3AuZGlnaWNlcnQuY29tMEQGCCsGAQUFBzAChjhodHRw
Oi8vY2FjZXJ0cy5kaWdpY2VydC5jb20vRGlnaUNlcnRUTFNSU0E0MDk2Um9vdEc1
LmNydDBGBgNVHR8EPzA9MDugOaA3hjVodHRwOi8vY3JsMy5kaWdpY2VydC5jb20v
RGlnaUNlcnRUTFNSU0E0MDk2Um9vdEc1LmNybDA9BgNVHSAENjA0MAsGCWCGSAGG
/WwCATAHBgVngQwBATAIBgZngQwBAgEwCAYGZ4EMAQICMAgGBmeBDAECAzANBgkq
hkiG9w0BAQwFAAOCAgEAm5n6ds96TsvAgH4+P/HASmAPv4gJGTkgXjflouTbHJqx
FAOsExKNfs0G7BlrdqcFnIOcNR20t0hDvikyZvLT9yBAJYB3uAoYZP/7HIkdkjQB
1EfX2A9VLzEhAitWYnv4A1vwIVgI7nKaSTz2wGd0Be6cAu+4xxjKieCYAQduI14t
ebbHEapLulqRuvemZc/dAIeAVVrC01GKhPkGrb2iAXCRmZzo9IYh59l4u8K9LoHb
7Hf4Ff2uDUgIa1Zabg4wXjwYvoAhxPhRa/5lSn/tGCRg/JSpi3dF0Hry1EIueLL3
q3QfX4kjs6qTqWSHGL98sLjWDowRQWDAbgjylkGAVZBG4aqvlgEhKCLNtgzdN250
4XWLJbcCj1F1Bi+WoXSGlpm3x+1otDJgkSnCjXs0uRxrHsB8kWzMR+WpTROqsDVQ
/9+NAbtkLNFc6RdRHPBnvNrah8Z8tfKcGJrzjncmyBae1BdFhZ09keXQ+Zj5Fu/o
P8gHuJhmwIPsIE5tEs33q1BUXaP6vQU+v/lmvb6Vy2xj3U091m9cYSYt1xObnOLS
HeL48nhq1fIhJQfXWX2neiOmZxeVi+g0nZ9Ws7MpARDSTBsR8NBsWBBVcmTUKJhv
g/cqkTWFeprxB41VkxJc79K3VL8yo01JYIUfAiTwNecb6/mvBAV/yOzGCYSqff0=
-----END CERTIFICATE-----
"""


def build_ssl_context() -> ssl.SSLContext:
    """Contesto SSL con gli intermedi DigiCert mancanti aggiunti a quelli
    di sistema (load_verify_locations AGGIUNGE, non sostituisce quanto
    già caricato da create_default_context) - vedi il commento sopra.

    ssl.create_default_context() fa I/O bloccante (legge i certificati di
    sistema da disco): chiamarlo direttamente dentro l'event loop di Home
    Assistant viene segnalato come "blocking call" (osservato in
    produzione il 18/09/2026) - va sempre eseguito in un executor, vedi
    async_create_session sotto. Questa funzione resta sincrona apposta,
    così scripts/verify_areti_login.py (che non ha un event loop asyncio
    da rispettare) può continuare a chiamarla direttamente.
    """
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(
        cadata=_DIGICERT_G2_TLS_RSA_SHA256_2020_CA1
        + _DIGICERT_G5_TLS_RSA4096_SHA384_2021_CA1
        # Intermedi recuperati e verificati in questa esecuzione (vedi
        # certificati.py): una sessione nuova non deve riscaricarli.
        + intermedi_recuperati()
    )
    return ctx


# Listener di arresto registrato per ogni sessione, per poterlo rimuovere
# quando la sessione viene chiusa prima dello spegnimento di Home Assistant.
_LISTENER_ARRESTO: weakref.WeakKeyDictionary[aiohttp.ClientSession, Callable[[], None]] = (
    weakref.WeakKeyDictionary()
)


# Contesto SSL di ogni sessione creata qui: serve a estenderlo se il login
# scopre che manca un intermedio (vedi AretiAuthClient.async_login).
_CONTESTI_SSL: weakref.WeakKeyDictionary[aiohttp.ClientSession, ssl.SSLContext] = (
    weakref.WeakKeyDictionary()
)


async def async_create_session(hass: Any) -> aiohttp.ClientSession:
    """Sessione aiohttp dedicata con gli intermedi DigiCert aggiunti.

    NON tramite homeassistant.helpers.aiohttp_client.async_create_clientsession:
    quell'helper costruisce sempre il proprio connector internamente (da
    verify_ssl/family/ssl_cipher) e non accetta un connector personalizzato
    - passarne uno tramite kwargs finisce due volte su
    aiohttp.ClientSession(), "got multiple values for keyword argument
    'connector'" (errore reale osservato in produzione il 18/09/2026, non
    un'ipotesi). Va costruita a mano.

    Come contropartita, la chiusura automatica che quell'helper offre
    (auto_cleanup) va replicata qui a mano: chiude la sessione da sola
    all'arresto di Home Assistant.
    """
    ssl_context = await hass.async_add_executor_job(build_ssl_context)
    session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ssl_context))
    _CONTESTI_SSL[session] = ssl_context

    async def _chiudi_alla_chiusura_di_hass(_event: Any) -> None:
        _LISTENER_ARRESTO.pop(session, None)
        await session.close()

    _LISTENER_ARRESTO[session] = hass.bus.async_listen_once(
        "homeassistant_stop", _chiudi_alla_chiusura_di_hass
    )
    return session


async def async_chiudi_sessione(session: aiohttp.ClientSession) -> None:
    """Chiude una sessione creata da async_create_session e ne toglie il
    listener di arresto: senza, ogni sessione chiusa prima dello spegnimento
    di Home Assistant (una al giorno per il login del coordinator) lascerebbe
    un listener registrato fino allo stop."""
    rimuovi_listener = _LISTENER_ARRESTO.pop(session, None)
    if rimuovi_listener is not None:
        rimuovi_listener()
    await session.close()


class AretiAuthError(Exception):
    """Errore generico di autenticazione."""


class AretiInvalidCredentials(AretiAuthError):
    """Email o password rifiutate.

    Confermato su cattura reale il 18/09/2026 (due tentativi falliti):
    risposta 200 (partial Ajax4jsf, non l'header 'Location' del login
    riuscito) con il messaggio d'errore dentro <div
    class="messageText">Email o password non valida.</div> - estratto da
    _estrai_messaggio_errore_login. Nessun OTP in nessuno dei tentativi
    falliti osservati (e nemmeno in quelli riusciti): il login Areti non
    ha OTP, punto.
    """


class AretiPasswordDaCambiare(AretiAuthError):
    """Il login riesce ma Areti impone prima di cambiare la password.

    Osservato su un account reale il 05/11/2026: dopo il login, la catena
    di redirect (loginFlowOnly -> ARIA_MaintenanceFlow) non porta alla home
    Lightning ma alla pagina "Aggiorna password", un form su
    /portaleareti/ARIA_ResetPasswordVF. Finche' la password non viene
    cambiata dal sito non c'e' nessun fwuid ne' aura.token, quindi nessuna
    chiamata dati puo' funzionare.
    """


class AretiParsingError(AretiAuthError):
    """La pagina scaricata non conteneva quello che ci aspettavamo.

    Causa più probabile: Areti ha cambiato qualcosa nel markup del
    portale (pagina di login Visualforce, o la home Lightning). Vedi
    documentation/protocols/areti-protocol.md per una cattura HAR di riferimento
    con cui confrontare una nuova.
    """


class AretiHostNonAmmesso(AretiParsingError):
    """Il portale ha indicato un indirizzo fuori dai domini attesi (o non
    https) durante il login: non lo si segue."""


def _host_ammesso(host: str) -> bool:
    """True se l'host e' in HOST_LOGIN_AMMESSI, o ne e' un sottodominio per
    le voci che iniziano con "."."""
    return any(
        host.endswith(voce) if voce.startswith(".") else host == voce
        for voce in HOST_LOGIN_AMMESSI
    )


def _verifica_host(url: str, passo: str) -> None:
    """Alza AretiHostNonAmmesso se l'URL non e' https su un host di
    HOST_LOGIN_AMMESSI. Log ed errore dicono quale host e a che passo del
    login (vedi edistribuzione/auth.py); nel messaggio solo schema e host,
    perche' il resto dell'URL puo' contenere il ticket di sessione."""
    parti = urlsplit(url)
    schema = parti.scheme.lower()
    host = (parti.hostname or "").lower()
    if schema == "https" and _host_ammesso(host):
        return
    if not schema:
        motivo = "e' un indirizzo relativo, non previsto a questo passo"
    elif schema != "https":
        motivo = "non usa https"
    else:
        motivo = "non e' tra quelli ammessi"
    messaggio = (
        f"Accesso Areti interrotto al passo \"{passo}\": il portale ha indicato "
        f"{schema}://{host}, che {motivo}. Se e' un host legittimo del portale va "
        "aggiunto a HOST_LOGIN_AMMESSI in distributors/areti/const.py."
    )
    _LOGGER.error(messaggio)
    raise AretiHostNonAmmesso(messaggio)


@dataclass
class AretiAuraContext:
    """Tutto il necessario per chiamare l'endpoint Aura (api.py) dopo un
    login riuscito."""

    fwuid: str
    loaded_app_id: str
    token: str


def _estrai_campo_hidden(html: str, nome_campo: str) -> str:
    """Estrae il 'value' di un <input type="hidden" name="..."> dalla
    pagina di login Visualforce/JSF. Non assume un ordine fisso degli
    attributi, solo che 'value' segua 'name' nello stesso tag."""
    match = re.search(rf'name="{re.escape(nome_campo)}"[^>]*\bvalue="([^"]*)"', html)
    if not match:
        raise AretiParsingError(
            f"Campo '{nome_campo}' non trovato nella pagina di login - la "
            "struttura è probabilmente cambiata rispetto a quanto "
            "documentato in documentation/protocols/areti-protocol.md."
        )
    return match.group(1)


class AretiAuthClient:
    """Esegue login + costruisce il contesto Aura su una sessione data.

    La sessione (con la sua jar di cookie) è responsabilità del
    chiamante: va creata con build_ssl_context() (vedi sopra) e riusata
    per tutte le chiamate Aura successive (api.py), perché i cookie di
    sessione (sid, sid_Client, il cookie-token) vivono lì, non in questo
    client.
    """

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    async def async_login(self, email: str, password: str) -> AretiAuraContext:
        """Esegue l'intera catena di login e ritorna il contesto Aura.

        Se la connessione fallisce perche' manca l'intermedio TLS del portale
        (certificato rinnovato sotto un intermedio che il server non invia),
        prova a recuperarlo in modo verificato (vedi certificati.py) e
        riprova UNA volta. L'errore arriva alla prima richiesta, prima di
        inviare qualunque cosa, quindi ripetere il login e' sicuro."""
        try:
            return await self._async_login(email, password)
        except aiohttp.ClientConnectorCertificateError as err:
            contesto = _CONTESTI_SSL.get(self._session)
            if (
                contesto is None
                or not e_intermedio_mancante(err)
                or not await async_recupera_intermedio(contesto)
            ):
                raise
        return await self._async_login(email, password)

    async def _async_login(self, email: str, password: str) -> AretiAuraContext:
        headers = {"User-Agent": _USER_AGENT}

        async with self._session.get(LOGIN_URL, headers=headers) as resp:
            resp.raise_for_status()
            login_page_html = await resp.text()

        view_state = _estrai_campo_hidden(login_page_html, "com.salesforce.visualforce.ViewState")
        view_state_version = _estrai_campo_hidden(
            login_page_html, "com.salesforce.visualforce.ViewStateVersion"
        )
        view_state_mac = _estrai_campo_hidden(login_page_html, "com.salesforce.visualforce.ViewStateMAC")

        dati = {
            "AJAXREQUEST": "_viewRoot",
            "loginPage:loginForm": "loginPage:loginForm",
            "loginPage:loginForm:login-email": email,
            "loginPage:loginForm:login-password": password,
            "com.salesforce.visualforce.ViewState": view_state,
            "com.salesforce.visualforce.ViewStateVersion": view_state_version,
            "com.salesforce.visualforce.ViewStateMAC": view_state_mac,
            "loginPage:loginForm:j_id3": "loginPage:loginForm:j_id3",
        }
        login_headers = {
            **headers,
            "Origin": BASE_URL,
            "Referer": LOGIN_URL,
        }
        async with self._session.post(
            f"{LOGIN_URL}?refURL={quote(_REF_URL, safe='')}",
            data=dati,
            headers=login_headers,
            allow_redirects=False,
        ) as resp:
            location = resp.headers.get("Location")
            corpo = await resp.text()

        if not location:
            # Credenziali errate confermate su cattura reale il 18/09/2026:
            # risposta 200 (risposta parziale Ajax4jsf, non l'header
            # 'Location' del passo successivo), con il messaggio d'errore
            # dentro <div class="messageText">Email o password non
            # valida.</div>. Nessun OTP in nessuno dei tentativi falliti
            # osservati.
            raise AretiInvalidCredentials(
                _estrai_messaggio_errore_login(corpo)
                or "Login rifiutato: nessun header 'Location' nella risposta."
            )

        _verifica_host(location, "redirect dopo le credenziali")
        async with self._session.get(
            location, headers={**headers, "Referer": LOGIN_URL}
        ) as resp:
            resp.raise_for_status()

        if not self._session.cookie_jar.filter_cookies(BASE_URL).get("sid"):
            raise AretiAuthError(
                "Il ticket-exchange (frontdoor.jsp) non ha impostato il cookie "
                "'sid': il login potrebbe non essere davvero riuscito nonostante "
                "l'header Location fosse presente."
            )

        return await self._async_carica_contesto_aura()

    async def _async_carica_contesto_aura(self) -> AretiAuraContext:
        """Rilegge fwuid + il nome (offuscato) del cookie-token dalla home
        loggata. Vedi il docstring del modulo per il trucco
        'eikoocnekot' = 'tokencookie' al contrario."""
        headers = {"User-Agent": _USER_AGENT, "Referer": LOGIN_URL}
        async with self._session.get(HOME_URL, headers=headers) as resp:
            resp.raise_for_status()
            html = await resp.text()
            url_attuale = str(resp.url)

        html = await self._async_segui_ponti_login(headers, html, url_attuale)

        if _MARCATORE_CAMBIO_PASSWORD in html and '"fwuid"' not in html:
            raise AretiPasswordDaCambiare(
                "Areti chiede di cambiare la password prima di dare accesso ai dati."
            )

        fwuid = _estrai_fwuid(html)
        loaded_app_id = _estrai_loaded_app_id(html)
        nome_cookie_token = _estrai_nome_cookie_token(html)

        cookie_token = self._session.cookie_jar.filter_cookies(BASE_URL).get(nome_cookie_token)
        if cookie_token is None:
            raise AretiAuthError(
                f"Il cookie '{nome_cookie_token}' (che dovrebbe portare aura.token) "
                "non è presente nella sessione dopo il caricamento della home."
            )

        return AretiAuraContext(fwuid=fwuid, loaded_app_id=loaded_app_id, token=cookie_token.value)

    async def _async_segui_ponti_login(
        self, headers: dict, html: str, url_attuale: str, max_hop: int = 5
    ) -> str:
        """Segue due ponti opzionali osservati tra il login e la vera home
        Lightning, nessuno dei due un redirect HTTP puro (altrimenti
        aiohttp li seguirebbe da solo senza bisogno di questo metodo):

        1. Redirect in JAVASCRIPT (window.location.replace/href) verso
           loginflow/loginFlowOnly.apexp.
        2. Da lì, una pagina "è necessario completare la procedura di
           accesso" con un link verso
           loginflow/loginFlow.apexp?...&sparkID=ARIA_MaintenanceFlow -
           un GET che risponde con un vero redirect HTTP 302 dritto alla
           home (verificato su cattura reale il 18/09/2026: nessun form
           da compilare), quindi aiohttp segue da solo quest'ultimo hop.

        Osservati per la prima volta il 18/09/2026 su un account reale
        con POD, non nelle catture del 04/09/2026 che hanno fondato il
        modulo - probabile passaggio "di manutenzione" (nome del flow:
        ARIA_MaintenanceFlow) legato all'account, non garantito
        ricomparire per tutti gli account né restare così semplice
        (senza form) in futuro: se un giorno la pagina raggiunta e' un
        vero form da compilare, questo metodo si fermera' qui e
        _estrai_fwuid solleverà AretiParsingError su quella pagina - da
        gestire quando/se si presenta.

        Ritorna l'HTML della pagina finale, o quello ricevuto in
        ingresso se non trova nessuno dei due pattern (caso comune:
        login diretto senza passaggi extra, come nelle catture originali).
        """
        for _ in range(max_hop):
            match = re.search(r"window\.location\.replace\('([^']+)'\)", html)
            if not match:
                match = re.search(r"window\.location\.href\s*=\s*'([^']+)'", html)
            if not match:
                match = re.search(r'href="([^"]*loginflow/loginFlow\.apexp[^"]*)"', html)
            if not match:
                return html
            prossimo_url = _unescape_html(match.group(1))
            _verifica_host(prossimo_url, "pagina-ponte dopo il login")
            _LOGGER.debug("Login Areti: seguo il ponte verso %s", prossimo_url)
            async with self._session.get(
                prossimo_url, headers={**headers, "Referer": url_attuale}
            ) as resp:
                resp.raise_for_status()
                html = await resp.text()
                url_attuale = str(resp.url)
        return html


def _estrai_fwuid(html: str) -> str:
    """Id di build del framework Aura, cambia a ogni release Salesforce -
    va riletto ad ogni sessione, mai hardcodato."""
    match = re.search(r'"fwuid":"([^"]+)"', html)
    if not match:
        raise AretiParsingError("fwuid non trovato nella home (/s/) - pagina cambiata?")
    return match.group(1)


def _estrai_loaded_app_id(html: str) -> str:
    match = re.search(r'"APPLICATION@markup://siteforce:communityApp":"([^"]+)"', html)
    if not match:
        raise AretiParsingError("Id applicazione ('loaded') non trovato nella home.")
    return match.group(1)


def _estrai_nome_cookie_token(html: str) -> str:
    """Il nome del campo JSON è offuscato ('eikoocnekot' = 'tokencookie'
    letto al contrario, trucco noto di Aura): il suo VALORE è il nome del
    cookie che porta il vero aura.token, non un id fisso."""
    match = re.search(r'"eikoocnekot":"([^"]+)"', html)
    if not match:
        raise AretiParsingError("Nome del cookie-token non trovato nella home.")
    return match.group(1)


def _estrai_messaggio_errore_login(html: str) -> str | None:
    """Messaggio d'errore del login Visualforce/JSF, se presente.

    Confermato su cattura reale il 18/09/2026 (credenziali sbagliate):
    <span id="loginPage:loginForm:messageId"><div
    class="messageText">Email o password non valida.</div></span>.
    Ritorna None se non trovato (risposta di forma diversa da quella
    osservata - il chiamante ricade su un messaggio generico)."""
    match = re.search(r'class="messageText">([^<]+)<', html)
    if not match:
        return None
    return match.group(1).strip()
