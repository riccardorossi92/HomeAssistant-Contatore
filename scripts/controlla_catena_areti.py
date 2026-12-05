#!/usr/bin/env python3
"""Controlla che il portale Areti si verifichi con gli intermedi TLS che
l'integrazione ha incorporati (distributors/areti/auth.py).

Il server di Areti manda in handshake solo il proprio certificato: quando lo
rinnovano sotto un intermedio diverso le letture si fermano finche' non esce
una versione nuova (issue #38). Questo controllo lo scopre prima degli
utenti. Lo lancia ogni giorno il workflow areti-certificato.yml; a mano:

    pip install aiohttp cryptography certifi
    python3 scripts/controlla_catena_areti.py

Usa gli stessi moduli dell'integrazione (build_ssl_context, recupero
verificato dell'intermedio), caricati senza Home Assistant, e scrive su
stdout un rapporto in Markdown (e' il testo della issue che apre il
workflow). Codici di uscita:

    0  il portale si verifica con gli intermedi incorporati
    3  manca un intermedio (unable to get local issuer certificate): serve
       una nuova versione; il rapporto dice anche se il recupero automatico
       riesce e quale intermedio includere
    2  un altro problema (rete, portale non raggiungibile, certificato
       scaduto o per un altro nome...): non e' la catena, e non apre issue

L'1 non e' usato di proposito: e' l'uscita di Python per un'eccezione non
gestita (dipendenze mancanti, errore dello script) e non deve essere scambiato
per un intermedio mancante.

Dietro un antivirus o un proxy che intercetta il TLS il controllo vede il
loro certificato e non quello di Areti: il risultato vale solo da un
ambiente senza intercettazione, come i runner di GitHub.
"""
from __future__ import annotations

import asyncio
import importlib.util
import ssl
import sys
import types
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

ARETI_DIR = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "contatore_letture"
    / "distributors"
    / "areti"
)
TIMEOUT_SECONDI = 20

ESITO_OK = 0
ESITO_ALTRO_PROBLEMA = 2
# Non 1: e' l'uscita di Python per un'eccezione non gestita.
ESITO_INTERMEDIO_MANCANTE = 3


def carica_moduli():
    """Carica const.py, certificati.py e auth.py di Areti come mini-pacchetto,
    senza eseguire i __init__.py reali (che richiedono Home Assistant)."""
    nome_pacchetto = "areti_standalone"
    pacchetto = types.ModuleType(nome_pacchetto)
    pacchetto.__path__ = [str(ARETI_DIR)]
    sys.modules[nome_pacchetto] = pacchetto

    def carica(nome: str):
        spec = importlib.util.spec_from_file_location(
            f"{nome_pacchetto}.{nome}", ARETI_DIR / f"{nome}.py"
        )
        modulo = importlib.util.module_from_spec(spec)
        sys.modules[f"{nome_pacchetto}.{nome}"] = modulo
        spec.loader.exec_module(modulo)
        return modulo

    carica("const")
    certificati = carica("certificati")
    auth = carica("auth")
    return auth, certificati


async def connetti(host: str, porta: int, contesto: ssl.SSLContext) -> bytes:
    """Connessione TLS VERIFICATA con `contesto`; ritorna il certificato del
    portale (DER). Solleva ssl.SSLCertVerificationError se non si verifica."""
    lettore, scrittore = await asyncio.wait_for(
        asyncio.open_connection(host, porta, ssl=contesto, server_hostname=host),
        TIMEOUT_SECONDI,
    )
    try:
        return scrittore.get_extra_info("ssl_object").getpeercert(binary_form=True)
    finally:
        scrittore.close()


def _data(momento: datetime) -> str:
    return momento.astimezone(UTC).strftime("%d/%m/%Y")


def _riga_foglia(foglia) -> str:
    return (
        f"- Certificato del portale: emesso da `{foglia.issuer.rfc4514_string()}`, "
        f"valido dal {_data(foglia.not_valid_before_utc)} al {_data(foglia.not_valid_after_utc)}."
    )


async def controlla(auth, certificati, host: str, porta: int = 443) -> tuple[int, str]:
    """Ritorna (codice di uscita, rapporto in Markdown)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    contesto = auth.build_ssl_context()
    try:
        der = await connetti(host, porta, contesto)
    except ssl.SSLCertVerificationError as err:
        if getattr(err, "verify_code", None) not in certificati._CODICI_INTERMEDIO_MANCANTE:
            return ESITO_ALTRO_PROBLEMA, (
                f"Il portale `{host}` non si verifica per un motivo che non e' un "
                f"intermedio mancante: {err.verify_message or err}."
            )
        errore = err
    except (OSError, TimeoutError) as err:
        return ESITO_ALTRO_PROBLEMA, f"Connessione a `{host}` non riuscita: {err!r}."
    else:
        foglia = x509.load_der_x509_certificate(der)
        return ESITO_OK, (
            f"Il portale `{host}` si verifica con gli intermedi incorporati.\n\n"
            + _riga_foglia(foglia)
        )

    # Manca un intermedio: si prova il recupero automatico, per dire se
    # l'integrazione si e' gia' arrangiata e quale intermedio includere.
    righe = [
        f"Il portale `{host}` **non si verifica** con gli intermedi incorporati in "
        "`distributors/areti/auth.py`: " + (errore.verify_message or str(errore)) + ".",
        "",
    ]
    try:
        foglia = await certificati._leggi_foglia(host, porta)
        righe.append(_riga_foglia(foglia))
    except (OSError, TimeoutError, ValueError) as err:
        righe.append(f"- Certificato del portale non leggibile: {err!r}.")
    recuperato = await certificati.async_recupera_intermedio(contesto)
    if not recuperato:
        righe += [
            "- **Il recupero automatico non e' riuscito**: l'integrazione non riesce a "
            "connettersi al portale. Servono una nuova versione con l'intermedio "
            "(vedi il log di questo controllo per il motivo).",
        ]
        return ESITO_INTERMEDIO_MANCANTE, "\n".join(righe)

    pem = certificati.intermedi_recuperati()
    intermedio = x509.load_pem_x509_certificate(pem.encode("ascii"))
    impronta = intermedio.fingerprint(hashes.SHA256()).hex()
    nome = certificati._nome(intermedio)
    try:
        await connetti(host, porta, contesto)
        stato = (
            "- Con il recupero automatico l'integrazione **si connette comunque**: "
            "le letture non sono ferme, ma ogni riavvio di Home Assistant lo ripete."
        )
    except (ssl.SSLError, OSError, TimeoutError):
        stato = (
            "- Anche dopo il recupero automatico il portale **non si verifica**: "
            "le letture sono ferme."
        )
    righe += [
        stato,
        f"- Intermedio da includere in `auth.py`: `{nome}` (sha256 `{impronta}`).",
        "",
        "```",
        pem.strip(),
        "```",
        "",
        "Dopo averlo incluso (come `_DIGICERT_...` accanto a G2 e G5, e in "
        "`build_ssl_context`) il controllo torna verde e questa issue si chiude da sola.",
    ]
    return ESITO_INTERMEDIO_MANCANTE, "\n".join(righe)


def main() -> int:
    auth, certificati = carica_moduli()
    parti = urlsplit(sys.modules["areti_standalone.const"].BASE_URL)
    codice, rapporto = asyncio.run(
        controlla(auth, certificati, parti.hostname or "", parti.port or 443)
    )
    print(rapporto)
    return codice


if __name__ == "__main__":
    sys.exit(main())
