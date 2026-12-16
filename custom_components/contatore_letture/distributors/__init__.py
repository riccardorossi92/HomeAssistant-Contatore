"""Registry centrale dei distributori supportati da contatore_letture.

Duereti, Unareti, RetiPiù e RE.V.V. condividono la stessa libreria
(pcf_common) ma restano moduli distinti (duereti.py, unareti.py, retipiu.py,
revv.py): se
domani uno dei due diverge, si cambia solo il suo modulo. E-Distribuzione
e' un pacchetto a se' (protocollo OAuth2+PKCE/OTP via Salesforce,
completamente diverso da PCF) - vedi distributors/edistribuzione/. Areti
e' un altro pacchetto a se' ancora (sessione a cookie su un portale
Salesforce diverso, nessun OTP, cursore mensile invece di coda
giornaliera) - vedi distributors/areti/. Ireti e' un quarto pacchetto
a se' (REST + Bearer token Keycloak, nessun OTP, POD scoperti
dall'account come edistribuzione, finestra scorrevole invece di
coda/cursore) - vedi distributors/ireti/. SET Distribuzione e' un quinto
pacchetto (login Azure AD B2C con PKCE, nessun OTP, POD scoperti
dall'account, coda giornaliera come edistribuzione) - vedi
distributors/setdistribuzione/. Edyna e V-Reti condividono una sesta
libreria (puf_common: portale Terranova PUF ASP.NET WebForms, login con nome
utente e password, nessun OTP, dati letti dall'HTML a postback, un mese per
volta) ma restano moduli distinti (edyna.py, vreti.py), come i PCF.
"""
from __future__ import annotations

from . import (
    areti,
    duereti,
    edistribuzione,
    edyna,
    ireti,
    retipiu,
    revv,
    setdistribuzione,
    unareti,
    vreti,
)

# "kind" distingue il tipo di flow che il distributore usa nel config flow:
# "pcf" ha credenziali client_id/secret_id + lista POD (Duereti/Unareti/RetiPiù/RE.V.V.,
# stesso schema condiviso), "edistribuzione" ha login email/password + OTP
# + selezione POD tra quelli dell'account, "areti" ha login email/password
# (nessun OTP osservato) + POD inseriti a mano (nessun elenco "tutti i POD
# dell'account" verificato, a differenza di edistribuzione), "ireti" ha
# login username/password (nessun OTP) + POD scoperti dall'account (come
# edistribuzione, non inseriti a mano come areti), "setdistribuzione" ha
# login email/password su Azure AD B2C (nessun OTP) + POD scoperti
# dall'account, come ireti. "puf" ha login username/password sul portale
# Terranova PUF (nessun OTP) + POD scoperti dalla griglia Utenze, stesso
# schema per tutti i distributori su quel portale (Edyna, V-Reti).
DISTRIBUTOR_REGISTRY: dict[str, dict] = {
    "duereti": {
        "display_name": duereti.DISPLAY_NAME,
        "piva": duereti.PIVA,
        "kind": "pcf",
        "module": duereti,
        "required_info": duereti.REQUIRED_INFO,
    },
    "unareti": {
        "display_name": unareti.DISPLAY_NAME,
        "piva": unareti.PIVA,
        "kind": "pcf",
        "module": unareti,
        "required_info": unareti.REQUIRED_INFO,
    },
    "retipiu": {
        "display_name": retipiu.DISPLAY_NAME,
        "piva": retipiu.PIVA,
        "kind": "pcf",
        "module": retipiu,
        "required_info": retipiu.REQUIRED_INFO,
    },
    "revv": {
        "display_name": revv.DISPLAY_NAME,
        "piva": revv.PIVA,
        "kind": "pcf",
        "module": revv,
        "required_info": revv.REQUIRED_INFO,
    },
    "edistribuzione": {
        "display_name": edistribuzione.DISPLAY_NAME,
        "piva": edistribuzione.PIVA,
        "kind": "edistribuzione",
        "module": edistribuzione,
        "required_info": [
            "Email e password dell'area clienti E-Distribuzione",
            "Codice OTP (ricevuto via email o SMS al momento dell'accesso)",
        ],
    },
    "areti": {
        "display_name": areti.DISPLAY_NAME,
        "piva": areti.PIVA,
        "kind": "areti",
        "module": areti,
        "required_info": [
            "Email e password dell'area clienti Areti (areariservataclienti.areti.it)",
            "Codice POD per ciascun punto di prelievo",
        ],
    },
    "ireti": {
        "display_name": ireti.DISPLAY_NAME,
        "piva": ireti.PIVA,
        "kind": "ireti",
        "module": ireti,
        "required_info": [
            "Username e password dell'area clienti SmartPOD (smartpod.ireti.it)",
            "Almeno un POD già associato al tuo account sul portale "
            "(Aggiungi POD, se non l'hai ancora fatto)",
        ],
    },
    "setdistribuzione": {
        "display_name": setdistribuzione.DISPLAY_NAME,
        "piva": setdistribuzione.PIVA,
        "kind": "setdistribuzione",
        "module": setdistribuzione,
        "required_info": [
            "Email e password dell'area riservata mySET (myset.setdistribuzione.it)",
            "Almeno una fornitura elettrica attiva visibile nel tuo account mySET",
        ],
    },
    "edyna": {
        "display_name": edyna.DISPLAY_NAME,
        "piva": edyna.PIVA,
        "kind": "puf",
        "module": edyna,
        "required_info": edyna.REQUIRED_INFO,
    },
    "vreti": {
        "display_name": vreti.DISPLAY_NAME,
        "piva": vreti.PIVA,
        "kind": "puf",
        "module": vreti,
        "required_info": vreti.REQUIRED_INFO,
    },
}

# Mappa inversa P.IVA -> chiave interna, usata dal config_flow per
# interpretare l'esito della query ARERA.
PIVA_TO_KEY: dict[str, str] = {
    info["piva"]: key for key, info in DISTRIBUTOR_REGISTRY.items() if info["piva"]
}
