"""Recupero verificato dell'intermedio TLS mancante del portale Areti.

Il server di Areti manda in handshake TLS solo il proprio certificato, senza
l'intermedio che lo collega a una radice attendibile (vedi auth.py, "Gotcha
TLS"). Gli intermedi DigiCert noti sono incorporati in auth.py, ma quando
Areti rinnova il certificato sotto un intermedio diverso (riemesso il 27
novembre 2026, letture ferme dal 2 dicembre, issue #38) le letture si
fermano finche' non esce una versione nuova.

Qui si fa quello che fanno i browser ("AIA fetching"), con queste regole:
- si parte solo se la verifica fallisce con "unable to get local issuer
  certificate": nel caso normale non cambia nulla e non c'e' nessuna
  richiesta in piu';
- l'indirizzo dell'intermedio ("CA Issuers") arriva da un certificato non
  ancora verificato, quindi si scarica solo da HOST_INTERMEDI_AMMESSI, senza
  seguire redirect, con timeout e limite di dimensione;
- l'intermedio scaricato non viene mai usato "a fiducia": prima si verifica
  l'intera catena (foglia + intermedio) fino a una radice dell'archivio
  certifi, per il nome del portale e come certificato server. Serve perche'
  da Python 3.13 qualunque certificato passato a load_verify_locations
  diventa un'ancora di fiducia (VERIFY_X509_PARTIAL_CHAIN);
- le radici vengono da certifi, la stessa fonte con cui Home Assistant
  costruisce i propri contesti SSL (homeassistant.util.ssl). get_ca_certs()
  non va bene: non elenca le radici caricate da capath;
- cryptography.x509.verification esiste dalla 42 e Home Assistant 2025.4
  (il minimo in hacs.json) fissa la 44.0.1; se per qualunque motivo non e'
  disponibile, il recupero semplicemente non parte.

Un cambio di CA (un intermedio non scaricabile da HOST_INTERMEDI_AMMESSI)
richiede ancora una nuova versione: va bene cosi'.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
import warnings
from urllib.parse import urlsplit

import aiohttp

from .const import BASE_URL

_LOGGER = logging.getLogger(__name__)

# Unico host da cui si scarica un intermedio. Se un giorno DigiCert li
# pubblica altrove, il log dice quale indirizzo e' stato rifiutato.
HOST_INTERMEDI_AMMESSI = ("cacerts.digicert.com",)

# Un intermedio pesa circa 1,5 KB: 16 KiB lasciano ampio margine.
MAX_BYTE_INTERMEDIO = 16 * 1024
TIMEOUT_SECONDI = 10

# Codici OpenSSL di "unable to get local issuer certificate" (20) e "unable
# to verify the first certificate" (21): l'intermedio manca.
_CODICI_INTERMEDIO_MANCANTE = (20, 21)

# PEM degli intermedi recuperati in questa esecuzione: i contesti SSL creati
# dopo li includono subito (vedi auth.build_ssl_context) senza riscaricarli.
# Si perdono al riavvio di Home Assistant, e il recupero si ripete.
_INTERMEDI_RECUPERATI: list[str] = []


def intermedi_recuperati() -> str:
    """PEM, concatenati, degli intermedi gia' recuperati e verificati."""
    return "".join(_INTERMEDI_RECUPERATI)


def e_intermedio_mancante(errore: BaseException) -> bool:
    """True se l'errore e' una verifica TLS fallita perche' manca
    l'intermedio, e quindi ha senso provare a recuperarlo."""
    if not isinstance(errore, aiohttp.ClientConnectorCertificateError):
        return False
    originale = getattr(errore, "certificate_error", None)
    return getattr(originale, "verify_code", None) in _CODICI_INTERMEDIO_MANCANTE


# --- radici ---------------------------------------------------------------


def _carica_radici() -> list:
    """Le radici attendibili, da certifi. Sincrona (legge da disco): va
    eseguita in un executor.

    Ogni certificato si legge da solo: nell'archivio ce n'e' uno con il
    numero di serie negativo, che le versioni recenti di cryptography
    segnalano e le future rifiuteranno. Un certificato illeggibile si salta,
    non deve far fallire tutto."""
    import certifi
    from cryptography import x509

    with open(certifi.where(), encoding="ascii") as f:
        testo = f.read()
    radici = []
    for blocco in testo.split("-----END CERTIFICATE-----"):
        inizio = blocco.find("-----BEGIN CERTIFICATE-----")
        if inizio < 0:
            continue
        pem = blocco[inizio:] + "-----END CERTIFICATE-----\n"
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                radici.append(x509.load_pem_x509_certificate(pem.encode("ascii")))
        except ValueError:
            continue
    return radici


# --- verifica -------------------------------------------------------------


def _nome(certificato) -> str:
    from cryptography import x509

    comuni = certificato.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    return comuni[0].value if comuni else certificato.subject.rfc4514_string()


def verifica_catena(foglia, intermedio, radici: list, host: str) -> None:
    """Solleva ValueError se foglia + intermedio non formano una catena valida
    fino a una delle radici, per `host` e come certificato server."""
    from cryptography import x509
    from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

    try:
        verificatore = (
            PolicyBuilder().store(Store(radici)).build_server_verifier(x509.DNSName(host))
        )
        verificatore.verify(foglia, [intermedio])
    except (VerificationError, ValueError) as err:
        raise ValueError(f"catena non verificabile: {err}") from err


def url_intermedio(foglia) -> str:
    """Indirizzo "CA Issuers" del certificato, se punta a un host ammesso.
    Solleva ValueError altrimenti. Nel messaggio solo schema e host."""
    from cryptography import x509
    from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

    try:
        accesso = foglia.extensions.get_extension_for_oid(
            ExtensionOID.AUTHORITY_INFORMATION_ACCESS
        ).value
    except x509.ExtensionNotFound as err:
        raise ValueError("il certificato non indica dove trovare l'intermedio") from err
    rifiutati = []
    for voce in accesso:
        if voce.access_method != AuthorityInformationAccessOID.CA_ISSUERS:
            continue
        if not isinstance(voce.access_location, x509.UniformResourceIdentifier):
            continue
        url = voce.access_location.value
        parti = urlsplit(url)
        if parti.scheme in ("http", "https") and (parti.hostname or "").lower() in HOST_INTERMEDI_AMMESSI:
            return url
        rifiutati.append(f"{parti.scheme}://{(parti.hostname or '').lower()}")
    raise ValueError(
        "l'intermedio non e' scaricabile da un host ammesso "
        f"({', '.join(HOST_INTERMEDI_AMMESSI)}); indicati: {', '.join(rifiutati) or 'nessuno'}"
    )


def _leggi_certificato(dati: bytes):
    """Certificato X.509 in DER o PEM (cacerts.digicert.com serve DER)."""
    from cryptography import x509

    try:
        if b"-----BEGIN CERTIFICATE-----" in dati:
            return x509.load_pem_x509_certificate(dati)
        return x509.load_der_x509_certificate(dati)
    except ValueError as err:
        raise ValueError("il file scaricato non e' un certificato") from err


# --- rete ------------------------------------------------------------------


async def _leggi_foglia(host: str, porta: int = 443):
    """Certificato presentato dal portale. La connessione NON verifica il
    certificato (e' proprio quello che non si riesce a verificare) e non
    invia nulla: serve solo a leggerlo. Verra' controllato dopo, con la
    catena."""
    from cryptography import x509

    contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    contesto.check_hostname = False
    contesto.verify_mode = ssl.CERT_NONE
    lettore, scrittore = await asyncio.wait_for(
        asyncio.open_connection(host, porta, ssl=contesto, server_hostname=host),
        TIMEOUT_SECONDI,
    )
    try:
        oggetto_ssl = scrittore.get_extra_info("ssl_object")
        der = oggetto_ssl.getpeercert(binary_form=True) if oggetto_ssl else None
    finally:
        scrittore.close()
    if not der:
        raise ValueError("il portale non ha presentato nessun certificato")
    return x509.load_der_x509_certificate(der)


async def scarica_intermedio(url: str) -> bytes:
    """Scarica l'intermedio: host ammesso (ricontrollato qui), nessun
    redirect, timeout e limite di dimensione. Solleva ValueError o
    aiohttp.ClientError."""
    parti = urlsplit(url)
    if (parti.hostname or "").lower() not in HOST_INTERMEDI_AMMESSI:
        raise ValueError("host non ammesso per il download dell'intermedio")
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDI)
    async with aiohttp.ClientSession(timeout=timeout) as sessione:  # noqa: SIM117
        async with sessione.get(url, allow_redirects=False) as risposta:
            if risposta.status != 200:
                raise ValueError(f"il download ha risposto HTTP {risposta.status}")
            dichiarata = risposta.content_length
            if dichiarata is not None and dichiarata > MAX_BYTE_INTERMEDIO:
                raise ValueError("il file dell'intermedio e' troppo grande")
            dati = bytearray()
            async for pezzo in risposta.content.iter_chunked(4096):
                dati += pezzo
                if len(dati) > MAX_BYTE_INTERMEDIO:
                    raise ValueError("il file dell'intermedio e' troppo grande")
    return bytes(dati)


# --- orchestrazione ----------------------------------------------------------


async def async_recupera_intermedio(contesto: ssl.SSLContext) -> bool:
    """Prova a recuperare e verificare l'intermedio mancante del portale e,
    se riesce, lo aggiunge a `contesto` (che sara' quello della sessione) e
    all'elenco in memoria. Ritorna True se il contesto e' stato esteso."""
    parti = urlsplit(BASE_URL)
    host = parti.hostname or ""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.x509 import verification  # noqa: F401

        foglia = await _leggi_foglia(host, parti.port or 443)
        url = url_intermedio(foglia)
        intermedio = _leggi_certificato(await scarica_intermedio(url))
        radici = await asyncio.get_running_loop().run_in_executor(None, _carica_radici)
        verifica_catena(foglia, intermedio, radici, host)
        pem = intermedio.public_bytes(serialization.Encoding.PEM).decode("ascii")
        impronta = intermedio.fingerprint(hashes.SHA256()).hex()
    except ImportError:
        _LOGGER.warning(
            "Intermedio TLS di Areti mancante, ma questa versione di cryptography non "
            "sa verificare le catene: serve una nuova versione dell'integrazione"
        )
        return False
    except (OSError, TimeoutError, ValueError, aiohttp.ClientError) as err:
        _LOGGER.warning(
            "Intermedio TLS di Areti mancante e non recuperabile in modo sicuro (%s): "
            "serve una nuova versione dell'integrazione",
            err,
        )
        return False

    if pem not in _INTERMEDI_RECUPERATI:
        _INTERMEDI_RECUPERATI.append(pem)
    contesto.load_verify_locations(cadata=pem)
    _LOGGER.warning(
        "Il portale Areti non invia l'intermedio TLS: recuperato da %s e verificato fino "
        "a una radice attendibile (%s, sha256 %s). Segnalalo, cosi' lo si include nella "
        "prossima versione",
        urlsplit(url).hostname,
        _nome(intermedio),
        impronta,
    )
    return True
