"""Config flow di contatore_letture.

Flusso:
  1. user / provincia / comune  -> cascata regione-provincia-comune (ISTAT)
  2. lookup ARERA live sul comune scelto -> individua il distributore
  3. choose_distributor / manual_select -> fallback se ARERA da' piu'
     risultati, fallisce, o restituisce un operatore non supportato
  4. distributor_info -> mostra cosa serve, in base al distributore
  5a. (kind="pcf", Duereti/Unareti) pcf_credentials -> pcf_add_pod (loop)
  5b. (kind="edistribuzione") edistribuzione_modalita -> caricamento
      manuale, accesso dal browser o login con password e OTP
  5c. (kind="puf", Edyna/V-Reti) puf_user -> puf_pod, stessi step per
      tutti i portali Terranova PUF, parametrizzati sul Portale del modulo

Il flow e' UNA SOLA classe (nessuna multi-inheritance tra distributori):
gli step del ramo "pcf" sono generici e dispatchano a runtime sul modulo
giusto (self._distributor_key) leggendolo da DISTRIBUTOR_REGISTRY - stesso
principio del "source plugin" di waste_collection_schedule, adattato ai
nostri 3 distributori invece che a centinaia.
"""
from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig
from homeassistant.util import dt as dt_util

from .arera_lookup import AreraLookupError, async_query_distributore
from .const import (
    CONF_CLIENT_ID,
    CONF_PODS,
    CONF_SECRET_ID,
    DOMAIN,
)
from .distributors import DISTRIBUTOR_REGISTRY, PIVA_TO_KEY
from .distributors.edistribuzione.const import (
    CONF_CLIENT_ID_OAUTH,
    CONF_ORA_RICHIESTA,
    CONF_ORARIO_RICHIESTA,
    OAUTH_CLIENT_ID,
    client_id_della_entry,
    orario_casuale,
    orario_da_opzioni,
)
from .distributors.pcf_common.config_flow_helpers import pod_gia_configurato
from .distributors.pcf_common.const import (
    CONF_PENDING_DATA_A,
    CONF_PENDING_DATA_DA,
    CONF_PENDING_IS_BACKFILL,
    CONF_PENDING_TICKET,
    FASE_AUTOMATICA,
)
from .istat_comuni import async_get_comuni_tree

_LOGGER = logging.getLogger(__name__)

# Codice POD elettrico: IT + codice distributore a 3 cifre + E + 8 caratteri
# (es. IT001E12345678, dove 001 e' E-Distribuzione).
_RE_POD = re.compile(r"^IT\d{3}E[0-9A-Z]{8}$")

STEP_POD_SCHEMA = vol.Schema(
    {
        vol.Required("pod"): str,
        vol.Required("df"): str,
    }
)

# Multilinea: si puo' incollare l'intera riga rossa della Console del browser,
# che contiene l'indirizzo eneldist://redirect insieme al messaggio d'errore.
STEP_EDISTRIBUZIONE_BROWSER_SCHEMA = vol.Schema(
    {
        vol.Required("redirect"): selector.TextSelector(
            selector.TextSelectorConfig(multiline=True)
        ),
    }
)

# Il codice OTP e' Optional (non Required) perche' lo stesso form serve anche
# a richiedere un nuovo codice senza averne uno da inserire: chi non ha
# ricevuto nulla spunta la casella e sottomette il form vuoto. La validazione
# "almeno uno dei due" e' fatta a mano negli step (vedi otp_mancante).
STEP_EDISTRIBUZIONE_OTP_SCHEMA = vol.Schema(
    {
        vol.Optional("otp", default=""): str,
        vol.Optional("richiedi_nuovo_codice", default=False): bool,
    }
)


# Testi degli avvisi dello step OTP. Stanno qui e non in translations/it.json
# perche' sono placeholder dinamici (quale dei tre casi si applica lo sa solo
# il codice) e questa integrazione ha una sola lingua; se un domani ne
# arrivasse un'altra, diventano tre chiavi di traduzione.
AVVISO_OTP_REINVIATO = (
    "Ho chiesto a E-Distribuzione un nuovo codice: controlla email e SMS. "
    "Usa l'ultimo arrivato."
)
AVVISO_OTP_INVIO_NON_CONFERMATO = (
    "Attenzione: E-Distribuzione non ha confermato l'invio del codice. Se non "
    "ti arriva nulla, chiudi le altre sessioni aperte (esci dall'app "
    "ufficiale e dal sito), poi spunta \"Richiedi un nuovo codice\" qui sotto "
    "e invia il form senza inserire nessun codice."
)
AVVISO_OTP_SOLO_DA_QUI = (
    "Il codice deve essere quello inviato da questa configurazione: un OTP "
    "generato sul sito o nell'app appartiene a un'altra sessione di login e "
    "verrebbe rifiutato."
)


def _etichetta_pod(pod_info: dict) -> str:
    """'IT001E12345678 - Via Roma 1, Milano (MI)' invece del solo
    codice POD nel selettore, cosi' si riconosce a colpo d'occhio quale
    immobile e' senza dover controllare altrove. Usata sia nel wizard
    iniziale (ContatoreLettureConfigFlow) sia nelle opzioni
    (ContatoreLettureOptionsFlow), stesso identico contesto in entrambe."""
    indirizzo = (
        f"{pod_info.get('PointOfMeasureStreetPrefix', '')} "
        f"{pod_info.get('PointOfMeasureStreet', '')} "
        f"{pod_info.get('PointOfMeasureStreetNumber', '')}, "
        f"{pod_info.get('PointOfMeasureMunicipality', '')} "
        f"({pod_info.get('PointOfMeasureProvince', '')})"
    ).strip()
    return f"{pod_info['IdPod']} - {indirizzo}"


def _schema_file_csv() -> vol.Schema:
    return vol.Schema({
        vol.Required("file"): selector.FileSelector(
            selector.FileSelectorConfig(accept=".csv,text/csv")
        )
    })


def _leggi_file_caricato(hass, file_id: str) -> bytes:
    """Contenuto di un file caricato con il FileSelector. Va eseguita in un
    executor: process_uploaded_file fa I/O sincrono e poi cancella il file
    temporaneo all'uscita dal blocco."""
    from homeassistant.components.file_upload import process_uploaded_file

    with process_uploaded_file(hass, file_id) as percorso:
        return percorso.read_bytes()


class ContatoreLettureConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow per contatore_letture."""

    VERSION = 1

    def __init__(self) -> None:
        # Stato del wizard ARERA
        self._tree: dict = {}
        self._regione: str | None = None
        self._provincia: str | None = None
        self._comune_name: str | None = None
        self._candidates: list[str] = []
        self._distributor_key: str | None = None
        # Stato del ramo "pcf" (Duereti/Unareti)
        self._client_id: str | None = None
        self._secret_id: str | None = None
        self._pods: list[dict] = []
        # (ticket, data_da, data_a) del job accodato dalla verifica del primo
        # POD: l'ultimo mese solare concluso. Salvato come pendente sulla
        # entry così il primo ciclo lo riprende invece di rifare l'export.
        self._ticket_verifica: tuple | None = None
        self._reauth_entry: config_entries.ConfigEntry | None = None
        # Stato del ramo E-Distribuzione
        self._edistribuzione_auth = None
        self._edistribuzione_session = None
        self._edistribuzione_access_token: str | None = None
        self._edistribuzione_refresh_token: str | None = None
        self._edistribuzione_pods: list[dict] = []
        # Link dell'accesso dal browser: generato una volta per flow e
        # ripresentato uguale dopo un errore, perche' lo state che contiene
        # e' quello che il redirect incollato deve riportare.
        self._edistribuzione_url_browser: str | None = None
        # Stato del ramo Areti
        self._areti_session = None
        self._areti_api = None
        self._areti_email: str | None = None
        self._areti_password: str | None = None
        self._areti_pods: list[str] = []
        # Stato del ramo Ireti
        self._ireti_session = None
        self._ireti_access_token: str | None = None
        self._ireti_username: str | None = None
        self._ireti_password: str | None = None
        self._ireti_pods: list[dict] = []
        # Stato del ramo SET Distribuzione
        self._set_session = None
        self._set_access_token: str | None = None
        self._set_email: str | None = None
        self._set_password: str | None = None
        self._set_pods: list[dict] = []
        # Stato del ramo PUF (Edyna, V-Reti)
        self._puf_session = None
        self._puf_api = None
        self._puf_username: str | None = None
        self._puf_password: str | None = None
        self._puf_pods: list[dict] = []

    # ------------------------------------------------------------------
    # Wizard ARERA: regione -> provincia -> comune -> lookup
    # ------------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        if not self._tree:
            self._tree = await async_get_comuni_tree(self.hass)

        if user_input is not None:
            self._regione = user_input["regione"]
            return await self.async_step_provincia()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required("regione"): SelectSelector(
                    SelectSelectorConfig(options=sorted(self._tree.keys()))
                )
            }),
        )

    async def async_step_provincia(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            self._provincia = user_input["provincia"]
            return await self.async_step_comune()

        province = sorted(self._tree[self._regione].keys())
        return self.async_show_form(
            step_id="provincia",
            data_schema=vol.Schema({
                vol.Required("provincia"): SelectSelector(
                    SelectSelectorConfig(options=province)
                )
            }),
        )

    async def async_step_comune(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            comune_name = user_input["comune"]
            self._comune_name = comune_name
            codes = self._tree[self._regione][self._provincia][comune_name]

            try:
                operatori = await async_query_distributore(
                    self.hass,
                    codes["codice_regione"],
                    codes["codice_provincia"],
                    codes["codice_comune"],
                )
            except AreraLookupError as exc:
                _LOGGER.warning("Lookup ARERA fallito per il comune '%s': %s", comune_name, exc)
                return await self.async_step_manual_select(lookup_failed=True)

            if not operatori:
                return await self.async_step_manual_select(lookup_failed=False)

            matched_keys = [
                PIVA_TO_KEY[o["piva"]] for o in operatori if o["piva"] in PIVA_TO_KEY
            ]

            if not matched_keys:
                return await self.async_step_manual_select(
                    unsupported_operator=operatori[0]["ragione_sociale"]
                )

            if len(matched_keys) > 1:
                self._candidates = matched_keys
                return await self.async_step_choose_distributor()

            self._distributor_key = matched_keys[0]
            return await self.async_step_distributor_info()

        comuni = sorted(self._tree[self._regione][self._provincia].keys())
        return self.async_show_form(
            step_id="comune",
            data_schema=vol.Schema({
                vol.Required("comune"): SelectSelector(
                    SelectSelectorConfig(options=comuni)
                )
            }),
        )

    async def async_step_choose_distributor(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            self._distributor_key = user_input["distributor"]
            return await self.async_step_distributor_info()

        return self.async_show_form(
            step_id="choose_distributor",
            data_schema=vol.Schema({
                vol.Required("distributor"): SelectSelector(
                    SelectSelectorConfig(options=[
                        {"value": k, "label": DISTRIBUTOR_REGISTRY[k]["display_name"]}
                        for k in self._candidates
                    ])
                )
            }),
        )

    async def async_step_manual_select(
        self,
        user_input: dict[str, Any] | None = None,
        lookup_failed: bool = False,
        unsupported_operator: str | None = None,
    ):
        if user_input is not None:
            self._distributor_key = user_input["distributor"]
            return await self.async_step_distributor_info()

        if unsupported_operator:
            description = (
                f"Il distributore rilevato da ARERA per {self._comune_name} e' "
                f"'{unsupported_operator}', non ancora supportato da questa "
                "integrazione. Se sai che il tuo comune e' comunque gestito da "
                "uno dei distributori supportati, selezionalo qui sotto."
            )
        elif lookup_failed:
            description = (
                "Non e' stato possibile contattare ARERA per determinare "
                "automaticamente il distributore. Seleziona manualmente."
            )
        else:
            description = (
                f"Nessun distributore elettrico trovato da ARERA per "
                f"{self._comune_name}. Seleziona manualmente."
            )

        return self.async_show_form(
            step_id="manual_select",
            data_schema=vol.Schema({
                vol.Required("distributor"): SelectSelector(
                    SelectSelectorConfig(options=[
                        {"value": k, "label": v["display_name"]}
                        for k, v in DISTRIBUTOR_REGISTRY.items()
                    ])
                )
            }),
            description_placeholders={"description": description},
        )

    async def async_step_distributor_info(self, user_input: dict[str, Any] | None = None):
        info = DISTRIBUTOR_REGISTRY[self._distributor_key]
        if info["kind"] == "edistribuzione":
            # Al posto dell'elenco dei requisiti, la scelta tra caricamento
            # manuale e scaricamento automatico: i requisiti cambiano.
            return await self.async_step_edistribuzione_modalita()

        if user_input is not None:
            if info["kind"] == "pcf":
                return await self.async_step_pcf_credentials()
            if info["kind"] == "areti":
                return await self.async_step_areti_user()
            if info["kind"] == "ireti":
                return await self.async_step_ireti_user()
            if info["kind"] == "setdistribuzione":
                return await self.async_step_setdistribuzione_user()
            if info["kind"] == "puf":
                return await self.async_step_puf_user()
            return await self.async_step_edistribuzione_user()

        return self.async_show_form(
            step_id="distributor_info",
            data_schema=vol.Schema({}),
            description_placeholders={
                "distributor": info["display_name"],
                "requirements": "\n".join(f"- {r}" for r in info["required_info"]),
            },
        )

    # ------------------------------------------------------------------
    # Ramo "pcf" (Duereti/Unareti): generico, dispatcha su self._distributor_key
    # ------------------------------------------------------------------

    def _pcf_module(self):
        return DISTRIBUTOR_REGISTRY[self._distributor_key]["module"]

    async def async_step_pcf_credentials(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        modulo = self._pcf_module()

        if user_input is not None:
            errore = await modulo.async_valida_credenziali(
                self.hass, user_input[CONF_CLIENT_ID], user_input[CONF_SECRET_ID]
            )
            if errore:
                errors["base"] = errore
            else:
                self._client_id = user_input[CONF_CLIENT_ID]
                self._secret_id = user_input[CONF_SECRET_ID]
                return await self.async_step_pcf_add_pod()

        return self.async_show_form(
            step_id="pcf_credentials",
            data_schema=vol.Schema({
                vol.Required(CONF_CLIENT_ID): str,
                vol.Required(CONF_SECRET_ID): str,
            }),
            errors=errors,
            description_placeholders={
                "distributor": modulo.DISPLAY_NAME,
                "guida": (
                    f"1. Accedi al Portale Clienti Finali (PCF): {modulo.PORTAL_URL}\n"
                    "2. Assicurati di avere almeno un'identificazione validata dal "
                    "backoffice sul tuo profilo (senza questo passaggio la richiesta "
                    "di abilitazione API non compare)\n"
                    "3. Vai in \"Area POD/PDR: Interruzioni, Misure e servizi\" e cerca "
                    "l'opzione per richiedere l'abilitazione all'uso delle API\n"
                    "4. Invia la richiesta e attendi l'accettazione\n"
                    "5. Una volta approvata, Client ID e Secret ID sono visibili nella "
                    "stessa pagina (e arrivano anche via email)"
                ),
            },
        )

    async def async_step_pcf_add_pod(self, user_input: dict[str, Any] | None = None):
        """Permette di aggiungere uno o piu' POD con relativo dato fiscale."""
        errors: dict[str, str] = {}
        conflitto: str | None = None
        modulo = self._pcf_module()

        if user_input is not None:
            conflitto = pod_gia_configurato(
                self.hass, user_input["pod"], pods_gia_in_flow=self._pods
            )
            if conflitto:
                errors["pod"] = "pod_duplicato"
            else:
                errore, verifica = await modulo.async_valida_pod(
                    self.hass, self._client_id, self._secret_id, user_input["pod"], user_input["df"]
                )
                if errore:
                    errors["pod"] = errore
                else:
                    self._pods.append({"pod": user_input["pod"], "df": user_input["df"]})
                    if verifica and not self._ticket_verifica:
                        self._ticket_verifica = verifica
                    if user_input.get("aggiungi_altro"):
                        return await self.async_step_pcf_add_pod()

                    dati = {
                        "distributor": self._distributor_key,
                        "comune": self._comune_name,
                        CONF_CLIENT_ID: self._client_id,
                        CONF_SECRET_ID: self._secret_id,
                        CONF_PODS: self._pods,
                    }
                    if self._ticket_verifica:
                        ticket, data_da, data_a = self._ticket_verifica
                        dati.update({
                            CONF_PENDING_TICKET: ticket,
                            CONF_PENDING_DATA_DA: data_da.isoformat(),
                            CONF_PENDING_DATA_A: data_a.isoformat(),
                            CONF_PENDING_IS_BACKFILL: FASE_AUTOMATICA,
                        })
                    return self.async_create_entry(
                        title=f"{modulo.DISPLAY_NAME} ({len(self._pods)} POD)",
                        data=dati,
                    )

        schema = STEP_POD_SCHEMA.extend({vol.Optional("aggiungi_altro", default=False): bool})
        return self.async_show_form(
            step_id="pcf_add_pod",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "distributor": modulo.DISPLAY_NAME,
                "pod_conflitto": conflitto or "",
            },
        )

    # ------------------------------------------------------------------
    # Ramo E-Distribuzione: login email/password -> OTP -> selezione POD
    # ------------------------------------------------------------------

    async def _async_edistribuzione_reinvia_otp(self) -> tuple[str | None, str | None]:
        """Richiede un nuovo OTP dentro la sessione di login corrente.

        Ritorna (chiave_errore, avviso) da passare al form: e' l'unico modo
        di ottenere un codice valido per Home Assistant quando il primo non
        arriva, perche' un OTP generato sul sito o nell'app appartiene a
        un'altra sessione di login e non puo' essere convalidato qui.
        """
        from .distributors.edistribuzione.auth import EdistribuzioneTroppeSessioni

        try:
            confermato = await self._edistribuzione_auth.async_resend_otp()
        except EdistribuzioneTroppeSessioni:
            _LOGGER.warning(
                "Reinvio OTP E-Distribuzione rifiutato: troppe sessioni aperte "
                "sull'account"
            )
            return "troppe_sessioni", None
        except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
            _LOGGER.exception("Reinvio del codice OTP E-Distribuzione fallito")
            return "cannot_connect", None
        return None, (
            AVVISO_OTP_REINVIATO if confermato else AVVISO_OTP_INVIO_NON_CONFERMATO
        )

    def _edistribuzione_form_otp(
        self, step_id: str, errors: dict[str, str], avviso: str
    ):
        """Il form del codice OTP, identico per il flusso iniziale e per il
        reauth: cambia solo lo step_id."""
        return self.async_show_form(
            step_id=step_id,
            data_schema=STEP_EDISTRIBUZIONE_OTP_SCHEMA,
            errors=errors,
            description_placeholders={"avviso": avviso},
        )

    async def _async_edistribuzione_otp_senza_codice(
        self, step_id: str, user_input: dict[str, Any], avviso: str
    ):
        """Gestisce i submit del form OTP che non portano un codice da
        convalidare: richiesta di un nuovo codice, o campo lasciato vuoto.

        Ritorna il form da mostrare, oppure None se c'e' un codice e si puo'
        procedere con async_submit_otp.
        """
        if user_input.get("richiedi_nuovo_codice"):
            errore, avviso_reinvio = await self._async_edistribuzione_reinvia_otp()
            return self._edistribuzione_form_otp(
                step_id,
                {"base": errore} if errore else {},
                avviso_reinvio or avviso,
            )
        if not user_input.get("otp"):
            return self._edistribuzione_form_otp(
                step_id, {"base": "otp_mancante"}, avviso
            )
        return None

    def _edistribuzione_avviso_iniziale(self) -> str:
        """Avviso da mostrare la prima volta che si arriva sul form OTP:
        segnala il caso in cui il portale non ha confermato l'invio del
        codice (sintomo dell'issue #2: l'utente aspetta un OTP che non
        arrivera' mai, senza che nulla glielo dica)."""
        if getattr(self._edistribuzione_auth, "otp_invio_confermato", None) is False:
            return AVVISO_OTP_INVIO_NON_CONFERMATO
        return AVVISO_OTP_SOLO_DA_QUI

    async def async_step_edistribuzione_modalita(
        self, user_input: dict[str, Any] | None = None
    ):
        """Accesso dal browser, caricamento manuale dei CSV del portale o
        login automatico con password e OTP.

        Finche' SCARICAMENTO_AUTOMATICO_DISPONIBILE e' False il login con
        password e OTP non compare nell'elenco: E-Distribuzione lo blocca e
        i selettori di Home Assistant non hanno opzioni disattivate."""
        from .distributors.edistribuzione.const import (
            CONF_MODALITA,
            MODALITA_AUTOMATICA,
            MODALITA_BROWSER,
            MODALITA_MANUALE,
            SCARICAMENTO_AUTOMATICO_DISPONIBILE,
        )

        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_MODALITA] == MODALITA_MANUALE:
                return await self.async_step_edistribuzione_manuale_pod()
            if user_input[CONF_MODALITA] == MODALITA_BROWSER:
                return await self.async_step_edistribuzione_browser()
            return await self.async_step_edistribuzione_user()

        opzioni = [
            {
                "value": MODALITA_BROWSER,
                "label": "Scaricamento automatico, accesso dal browser",
            },
            {"value": MODALITA_MANUALE, "label": "Caricamento manuale curve"},
        ]
        if SCARICAMENTO_AUTOMATICO_DISPONIBILE:
            opzioni.append(
                {
                    "value": MODALITA_AUTOMATICA,
                    "label": "Scaricamento automatico con password e OTP",
                }
            )
        return self.async_show_form(
            step_id="edistribuzione_modalita",
            data_schema=vol.Schema({
                vol.Required(CONF_MODALITA, default=MODALITA_BROWSER): SelectSelector(
                    SelectSelectorConfig(
                        options=opzioni,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }),
            errors=errors,
        )

    def _edistribuzione_form_browser(
        self, step_id: str, errors: dict[str, str], dettaglio: str = ""
    ):
        """Il form dell'accesso dal browser, uguale nel flusso iniziale e nel
        reauth. Due link: la pagina di login del portale e, una volta entrati,
        quello di autorizzazione (vedi prepara_url_accesso_browser), che
        resta lo stesso per tutto il flow (vedi _edistribuzione_url_browser)."""
        from .distributors.edistribuzione.auth import EdistribuzioneAuthClient
        from .distributors.edistribuzione.const import LOGIN_PAGE_URL

        if self._edistribuzione_url_browser is None:
            self._edistribuzione_auth = EdistribuzioneAuthClient(
                async_get_clientsession(self.hass)
            )
            self._edistribuzione_url_browser = (
                self._edistribuzione_auth.prepara_url_accesso_browser()
            )
        return self.async_show_form(
            step_id=step_id,
            data_schema=STEP_EDISTRIBUZIONE_BROWSER_SCHEMA,
            errors=errors,
            description_placeholders={
                "login_url": LOGIN_PAGE_URL,
                "url": self._edistribuzione_url_browser,
                "dettaglio": dettaglio,
            },
        )

    def _edistribuzione_token_da_browser(
        self, testo: str
    ) -> tuple[Any, str | None, str]:
        """(token, chiave_errore, dettaglio) dal testo incollato nel form."""
        from .distributors.edistribuzione.auth import (
            EdistribuzioneAppBloccata,
            EdistribuzioneParsingError,
            EdistribuzioneRedirectNonValido,
        )

        try:
            return self._edistribuzione_auth.token_da_redirect_browser(testo), None, ""
        except EdistribuzioneRedirectNonValido as err:
            return None, f"redirect_{err.motivo}", err.dettaglio
        except EdistribuzioneAppBloccata as err:
            return None, "app_bloccata", str(err)
        except EdistribuzioneParsingError:
            return None, "redirect_token_mancanti", ""

    async def async_step_edistribuzione_browser(
        self, user_input: dict[str, Any] | None = None
    ):
        """Accesso sul sito ufficiale dal browser dell'utente, che il blocco
        dell'accesso automatico non ferma: l'utente incolla l'indirizzo
        eneldist://redirect con cui il portale restituisce i token."""
        if user_input is None:
            return self._edistribuzione_form_browser("edistribuzione_browser", {})

        tokens, errore, dettaglio = self._edistribuzione_token_da_browser(
            user_input["redirect"]
        )
        if errore:
            return self._edistribuzione_form_browser(
                "edistribuzione_browser", {"base": errore}, dettaglio
            )
        self._edistribuzione_access_token = tokens.access_token
        self._edistribuzione_refresh_token = tokens.refresh_token
        return await self.async_step_edistribuzione_pod()

    async def async_step_edistribuzione_manuale_pod(
        self, user_input: dict[str, Any] | None = None
    ):
        """Modalita' manuale: basta il POD, i dati arrivano dai file caricati."""
        from .distributors.edistribuzione.const import (
            CONF_MODALITA,
            CONF_PODS,
            MODALITA_MANUALE,
        )

        errors: dict[str, str] = {}
        conflitto: str | None = None
        if user_input is not None:
            pod = user_input["pod"].strip().upper().replace(" ", "")
            conflitto = pod_gia_configurato(self.hass, pod)
            if not _RE_POD.match(pod):
                errors["pod"] = "pod_formato_non_valido"
            elif conflitto:
                errors["pod"] = "pod_duplicato"
            else:
                return self.async_create_entry(
                    title=f"E-Distribuzione {pod} (caricamento manuale)",
                    data={
                        "distributor": "edistribuzione",
                        "comune": self._comune_name,
                        CONF_MODALITA: MODALITA_MANUALE,
                        CONF_PODS: [pod],
                    },
                )

        return self.async_show_form(
            step_id="edistribuzione_manuale_pod",
            data_schema=vol.Schema({vol.Required("pod"): str}),
            errors=errors,
            description_placeholders={"pod_conflitto": conflitto or ""},
        )

    async def async_step_edistribuzione_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}

        if user_input is not None:
            from .distributors.edistribuzione.auth import (
                EdistribuzioneAuthClient,
                EdistribuzioneBloccoAntibot,
                EdistribuzioneErroreTecnico,
                EdistribuzioneInvalidCredentials,
                EdistribuzioneParsingError,
                EdistribuzioneTroppeSessioni,
            )

            # Dedicata (non la sessione condivisa async_get_clientsession):
            # questo login passa per una catena di redirect Salesforce che
            # dipende da un cookie di sessione impostato a meta' strada. La
            # sessione condivisa HA e' usata da tutte le integrazioni
            # dell'istanza e non garantisce che quel cookie venga
            # persistito/reinviato in modo affidabile per questo dominio -
            # il sintomo osservato e' un loop di redirect infinito
            # (aiohttp.TooManyRedirects) perche' il server continua a
            # ripresentare la pagina "imposta il cookie" non vedendolo mai
            # tornare indietro. Creata una sola volta e riusata tra i
            # retry di questo stesso flow, cosi' i cookie accumulati non
            # si perdono da un tentativo all'altro.
            if self._edistribuzione_session is None:
                self._edistribuzione_session = async_create_clientsession(self.hass)
            self._edistribuzione_auth = EdistribuzioneAuthClient(self._edistribuzione_session)

            try:
                await self._edistribuzione_auth.async_begin_login(
                    user_input["email"], user_input["password"]
                )
            except EdistribuzioneInvalidCredentials:
                errors["base"] = "invalid_auth_email"
            except EdistribuzioneTroppeSessioni:
                # Credenziali giuste, ma l'account ha troppe sessioni aperte:
                # nessun OTP viene inviato, quindi non ha senso proseguire
                # allo step successivo a chiederlo (issue #2).
                _LOGGER.warning(
                    "Login E-Distribuzione rifiutato: troppe sessioni aperte "
                    "sull'account"
                )
                errors["base"] = "troppe_sessioni"
            except EdistribuzioneBloccoAntibot:
                errors["base"] = "bloccato_antibot"
            except EdistribuzioneErroreTecnico:
                errors["base"] = "errore_tecnico_portale"
            except EdistribuzioneParsingError:
                _LOGGER.exception("Parsing della pagina di login E-Distribuzione fallito")
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - qualunque altro errore imprevisto
                # aiohttp.ClientError, timeout, risposta non-JSON dove ce ne
                # aspettavamo una, o qualunque altra cosa che auth.py non
                # incapsula nelle sue eccezioni dedicate: meglio mostrare un
                # errore nel form (e loggare il traceback completo per
                # capire cosa e' successo davvero) che far esplodere lo step
                # con lo "Unknown error occurred" generico di Home Assistant.
                _LOGGER.exception(
                    "Errore imprevisto durante il login E-Distribuzione"
                )
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_edistribuzione_otp()

        return self.async_show_form(
            step_id="edistribuzione_user",
            data_schema=vol.Schema({
                vol.Required("email"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
        )

    async def async_step_edistribuzione_otp(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        avviso = self._edistribuzione_avviso_iniziale()

        if user_input is not None:
            from .distributors.edistribuzione.auth import (
                EdistribuzioneInvalidOtp,
                EdistribuzioneParsingError,
                EdistribuzionePasswordScaduta,
                EdistribuzioneTroppeSessioni,
            )

            form_senza_codice = await self._async_edistribuzione_otp_senza_codice(
                "edistribuzione_otp", user_input, avviso
            )
            if form_senza_codice is not None:
                return form_senza_codice

            try:
                tokens = await self._edistribuzione_auth.async_submit_otp(user_input["otp"])
            except EdistribuzioneInvalidOtp:
                errors["base"] = "invalid_otp"
            except EdistribuzioneTroppeSessioni:
                errors["base"] = "troppe_sessioni"
            except EdistribuzionePasswordScaduta:
                # Password scaduta: il login non puo' completarsi finche'
                # non viene cambiata sul sito (issue #9). Abort e non
                # errore nel form, perche' l'OTP e' gia' stato consumato.
                _LOGGER.warning(
                    "Login E-Distribuzione: il portale chiede di cambiare la "
                    "password prima di completare l'accesso"
                )
                return self.async_abort(reason="edistribuzione_password_scaduta")
            except EdistribuzioneParsingError:
                # A questo punto l'OTP e' gia' stato accettato da Salesforce
                # (altrimenti avremmo preso EdistribuzioneInvalidOtp sopra):
                # il fallimento e' nel parsing di uno step successivo del
                # flusso, non nel codice inserito. Ririmostrare il form OTP
                # non aiuta - l'OTP e' monouso e il ViewState e' gia'
                # avanzato, quindi un retry con lo stesso codice fallirebbe
                # di nuovo allo stesso modo (confermato da segnalazioni con
                # più tentativi falliti di fila). Meglio abortire con un
                # messaggio chiaro, come gia' fatto per il fallimento del
                # recupero POD subito dopo.
                _LOGGER.exception("Parsing della pagina OTP E-Distribuzione fallito")
                return self.async_abort(reason="edistribuzione_otp_exchange_failed")
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception(
                    "Errore imprevisto durante lo scambio del codice OTP E-Distribuzione"
                )
                return self.async_abort(reason="edistribuzione_otp_exchange_failed")
            else:
                self._edistribuzione_access_token = tokens.access_token
                self._edistribuzione_refresh_token = tokens.refresh_token
                return await self.async_step_edistribuzione_pod()

        return self._edistribuzione_form_otp("edistribuzione_otp", errors, avviso)

    async def async_step_edistribuzione_pod(self, user_input: dict[str, Any] | None = None):
        from .distributors.edistribuzione.api import EdistribuzioneApiClient
        from .distributors.edistribuzione.const import CONF_PODS, CONF_REFRESH_TOKEN

        session = async_get_clientsession(self.hass)
        api = EdistribuzioneApiClient(session, self._edistribuzione_access_token)

        if not self._edistribuzione_pods:
            try:
                self._edistribuzione_pods = await api.async_get_supplies()
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                # Login e OTP sono gia' andati a buon fine qui: un OTP e'
                # utilizzabile una sola volta, quindi non ha senso far
                # ripresentare il form di questo step (un retry non
                # risolverebbe nulla senza rifare login+OTP da capo).
                # Meglio abortire con un messaggio chiaro che dire
                # esplicitamente di ricominciare, invece di un crash.
                _LOGGER.exception(
                    "Errore imprevisto nel recupero dei POD E-Distribuzione"
                )
                return self.async_abort(reason="edistribuzione_supplies_failed")

        def crea_entry(pods: list[str]):
            titolo = pods[0] if len(pods) == 1 else f"{len(pods)} POD"
            return self.async_create_entry(
                title=f"E-Distribuzione ({titolo})",
                data={
                    "distributor": "edistribuzione",
                    "comune": self._comune_name,
                    CONF_PODS: pods,
                    CONF_REFRESH_TOKEN: self._edistribuzione_refresh_token,
                    CONF_CLIENT_ID_OAUTH: OAUTH_CLIENT_ID,
                },
                # Orario casuale per installazione (vedi orario_casuale):
                # modificabile dalle opzioni.
                options={CONF_ORARIO_RICHIESTA: orario_casuale()},
            )

        if not self._edistribuzione_pods:
            return self.async_abort(reason="no_pods_found")

        # Con un solo POD sull'account non serve far scegliere: lo
        # selezioniamo subito, com'era anche prima di supportare più POD.
        if len(self._edistribuzione_pods) == 1:
            return crea_entry([self._edistribuzione_pods[0]["IdPod"]])

        if user_input is not None:
            scelti = user_input[CONF_PODS]
            if not scelti:
                return self.async_show_form(
                    step_id="edistribuzione_pod",
                    data_schema=self._schema_multi_pod(),
                    errors={"pods": "nessun_pod_selezionato"},
                )
            return crea_entry(scelti)

        return self.async_show_form(
            step_id="edistribuzione_pod",
            data_schema=self._schema_multi_pod(),
        )

    def _schema_multi_pod(self) -> vol.Schema:
        from .distributors.edistribuzione.const import CONF_PODS

        pod_ids = [p["IdPod"] for p in self._edistribuzione_pods]
        opzioni = [
            {"value": p["IdPod"], "label": _etichetta_pod(p)}
            for p in self._edistribuzione_pods
        ]
        return vol.Schema({
            vol.Required(CONF_PODS, default=pod_ids): selector.SelectSelector(
                selector.SelectSelectorConfig(options=opzioni, multiple=True)
            )
        })

    # ------------------------------------------------------------------
    # Ramo Areti: login email/password (nessun OTP osservato) -> aggiunta
    # POD a mano, uno alla volta (a differenza di E-Distribuzione, non e'
    # verificato un endpoint che elenchi "tutti i POD dell'account" - vedi
    # documentation/protocols/areti-protocol.md).
    # ------------------------------------------------------------------

    @callback
    def async_remove(self) -> None:
        """Il flow e' finito (o abbandonato): chiude la sessione Areti
        tenuta aperta tra gli step."""
        sessione, self._areti_session = self._areti_session, None
        if sessione is not None:
            from .distributors.areti.auth import async_chiudi_sessione

            self.hass.async_create_task(async_chiudi_sessione(sessione))

    async def async_step_areti_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}

        if user_input is not None:
            from .distributors.areti.auth import (
                AretiAuthClient,
                AretiInvalidCredentials,
                AretiParsingError,
                AretiPasswordDaCambiare,
                async_create_session,
            )

            # Sessione dedicata (non quella condivisa, e non tramite
            # async_create_clientsession: vedi async_create_session per il
            # perché) con l'intermedio DigiCert aggiunto (vedi "Gotcha TLS"
            # in areti-protocol.md) e una jar di cookie propria. Creata una
            # sola volta e riusata tra i retry di questo stesso flow.
            if self._areti_session is None:
                self._areti_session = await async_create_session(self.hass)
            auth = AretiAuthClient(self._areti_session)

            try:
                contesto = await auth.async_login(user_input["email"], user_input["password"])
            except AretiInvalidCredentials:
                errors["base"] = "invalid_auth_email"
            except AretiPasswordDaCambiare:
                errors["base"] = "areti_password_da_cambiare"
            except AretiParsingError:
                _LOGGER.exception("Parsing della pagina di login Areti fallito")
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception("Errore imprevisto durante il login Areti")
                errors["base"] = "cannot_connect"
            else:
                from .distributors.areti.api import AretiApiClient

                self._areti_email = user_input["email"]
                self._areti_password = user_input["password"]
                self._areti_api = AretiApiClient(self._areti_session, contesto)
                return await self.async_step_areti_add_pod()

        return self.async_show_form(
            step_id="areti_user",
            data_schema=vol.Schema({
                vol.Required("email"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
        )

    async def async_step_areti_add_pod(self, user_input: dict[str, Any] | None = None):
        """Aggiunge uno o più POD, uno alla volta - come pcf_add_pod, ma
        senza il campo 'df' (dato fiscale): getConfigurations lo risolve
        da solo per ogni POD dall'account già autenticato."""
        errors: dict[str, str] = {}
        conflitto: str | None = None

        if user_input is not None:
            pod = user_input["pod"].strip().upper()
            conflitto = pod_gia_configurato(self.hass, pod, pods_gia_in_flow=self._areti_pods)
            if conflitto:
                errors["pod"] = "pod_duplicato"
            else:
                from .distributors.areti.api import AretiApiError

                try:
                    await self._areti_api.async_get_configurations(pod)
                except AretiApiError:
                    errors["pod"] = "areti_pod_non_valido"
                except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                    _LOGGER.exception("Errore imprevisto verificando il POD Areti %s", pod)
                    errors["pod"] = "cannot_connect"
                else:
                    self._areti_pods.append(pod)
                    if user_input.get("aggiungi_altro"):
                        return await self.async_step_areti_add_pod()

                    from .distributors.areti.const import CONF_EMAIL, CONF_PASSWORD

                    titolo = self._areti_pods[0] if len(self._areti_pods) == 1 else f"{len(self._areti_pods)} POD"
                    return self.async_create_entry(
                        title=f"Areti ({titolo})",
                        data={
                            "distributor": "areti",
                            "comune": self._comune_name,
                            CONF_EMAIL: self._areti_email,
                            CONF_PASSWORD: self._areti_password,
                            CONF_PODS: self._areti_pods,
                        },
                    )

        return self.async_show_form(
            step_id="areti_add_pod",
            data_schema=vol.Schema({
                vol.Required("pod"): str,
                vol.Optional("aggiungi_altro", default=False): bool,
            }),
            errors=errors,
            description_placeholders={"pod_conflitto": conflitto or ""},
        )

    # ------------------------------------------------------------------
    # Reauth Areti: stesso login dell'onboarding, niente selezione POD
    # (la entry esistente ha già i suoi) - aggiorna email/password sulla
    # entry esistente. Nessun OTP, quindi un solo step (a differenza di
    # E-Distribuzione).
    # ------------------------------------------------------------------

    async def async_step_areti_reauth_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}

        if user_input is not None:
            from .distributors.areti.auth import (
                AretiAuthClient,
                AretiInvalidCredentials,
                AretiParsingError,
                AretiPasswordDaCambiare,
                async_chiudi_sessione,
                async_create_session,
            )
            from .distributors.areti.const import CONF_EMAIL, CONF_PASSWORD

            session = await async_create_session(self.hass)
            auth = AretiAuthClient(session)

            try:
                await auth.async_login(user_input["email"], user_input["password"])
            except AretiInvalidCredentials:
                errors["base"] = "invalid_auth_email"
            except AretiPasswordDaCambiare:
                errors["base"] = "areti_password_da_cambiare"
            except AretiParsingError:
                _LOGGER.exception("Parsing della pagina di login Areti fallito (reauth)")
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception("Errore imprevisto durante il login Areti (reauth)")
                errors["base"] = "cannot_connect"
            finally:
                await async_chiudi_sessione(session)

            if not errors:
                nuovi_dati = {
                    **self._reauth_entry.data,
                    CONF_EMAIL: user_input["email"],
                    CONF_PASSWORD: user_input["password"],
                }
                self.hass.config_entries.async_update_entry(self._reauth_entry, data=nuovi_dati)
                await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="areti_reauth_user",
            data_schema=vol.Schema({
                vol.Required("email"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
            description_placeholders={
                "pod_correnti": ", ".join(self._reauth_entry.data.get(CONF_PODS, []))
            },
        )

    # ------------------------------------------------------------------
    # Ramo Ireti: login username/password (nessun OTP osservato) -> POD
    # scoperti dall'account (come edistribuzione, non a mano come areti):
    # getbykeycloakusername + getallbyconsumerandcompany elencano i POD
    # gia' associati sul portale SmartPOD.
    # ------------------------------------------------------------------

    async def async_step_ireti_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}

        if user_input is not None:
            from .distributors.ireti.auth import (
                IretiAuthClient,
                IretiAuthError,
                IretiInvalidCredentials,
            )

            if self._ireti_session is None:
                self._ireti_session = async_create_clientsession(self.hass)
            auth = IretiAuthClient(self._ireti_session)

            try:
                access_token = await auth.async_login(user_input["username"], user_input["password"])
            except IretiInvalidCredentials:
                errors["base"] = "invalid_auth_username"
            except IretiAuthError:
                _LOGGER.exception("Login Ireti fallito")
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception("Errore imprevisto durante il login Ireti")
                errors["base"] = "cannot_connect"
            else:
                self._ireti_username = user_input["username"]
                self._ireti_password = user_input["password"]
                self._ireti_access_token = access_token
                return await self.async_step_ireti_pod()

        return self.async_show_form(
            step_id="ireti_user",
            data_schema=vol.Schema({
                vol.Required("username"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
        )

    async def async_step_ireti_pod(self, user_input: dict[str, Any] | None = None):
        from .distributors.ireti.api import IretiApiClient, IretiApiError
        from .distributors.ireti.const import CONF_PASSWORD, CONF_PODS, CONF_USERNAME

        api = IretiApiClient(self._ireti_session, self._ireti_access_token)

        if not self._ireti_pods:
            try:
                id_company = await api.async_get_company_id()
                consumer = await api.async_get_consumer(self._ireti_username)
                self._ireti_pods = await api.async_get_pods(consumer["idConsumer"], id_company)
            except (IretiApiError, KeyError):
                # Login gia' riuscito qui: un OTP non c'e' da rifare, ma un
                # retry di questo stesso step non risolverebbe nulla senza
                # rifare il login da capo - stesso principio del recupero
                # POD E-Distribuzione (async_step_edistribuzione_pod).
                _LOGGER.exception("Errore imprevisto nel recupero dei POD Ireti")
                return self.async_abort(reason="ireti_pods_failed")
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception("Errore imprevisto nel recupero dei POD Ireti")
                return self.async_abort(reason="ireti_pods_failed")

        pod_codes = [p["code"] for p in self._ireti_pods if p.get("code")]
        if not pod_codes:
            # E' proprio la situazione di partenza di questa integrazione
            # (issue di ricerca #6): un account SmartPOD senza nessun POD
            # associato. Non e' un errore dell'integrazione, va risolto
            # sul portale prima di poter continuare qui.
            return self.async_abort(reason="no_ireti_pods_associated")

        def crea_entry(pods: list[str]):
            titolo = pods[0] if len(pods) == 1 else f"{len(pods)} POD"
            return self.async_create_entry(
                title=f"Ireti ({titolo})",
                data={
                    "distributor": "ireti",
                    "comune": self._comune_name,
                    CONF_USERNAME: self._ireti_username,
                    CONF_PASSWORD: self._ireti_password,
                    CONF_PODS: pods,
                },
            )

        # Con un solo POD sull'account non serve far scegliere - come
        # edistribuzione.
        if len(pod_codes) == 1:
            return crea_entry(pod_codes)

        if user_input is not None:
            scelti = user_input[CONF_PODS]
            if not scelti:
                return self.async_show_form(
                    step_id="ireti_pod",
                    data_schema=self._schema_ireti_pod(),
                    errors={"pods": "nessun_pod_selezionato"},
                )
            return crea_entry(scelti)

        return self.async_show_form(step_id="ireti_pod", data_schema=self._schema_ireti_pod())

    def _schema_ireti_pod(self) -> vol.Schema:
        from .distributors.ireti.const import CONF_PODS

        pod_codes = [p["code"] for p in self._ireti_pods if p.get("code")]
        opzioni = [
            {
                "value": p["code"],
                "label": f"{p['code']} ({p['name']})" if p.get("name") else p["code"],
            }
            for p in self._ireti_pods
            if p.get("code")
        ]
        return vol.Schema({
            vol.Required(CONF_PODS, default=pod_codes): selector.SelectSelector(
                selector.SelectSelectorConfig(options=opzioni, multiple=True)
            )
        })

    # ------------------------------------------------------------------
    # Reauth Ireti: stesso login dell'onboarding, niente riselezione POD
    # (la entry esistente ha gia' i suoi) - aggiorna username/password
    # sulla entry esistente. Nessun OTP, quindi un solo step (come areti).
    # ------------------------------------------------------------------

    async def async_step_ireti_reauth_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}

        if user_input is not None:
            from .distributors.ireti.auth import (
                IretiAuthClient,
                IretiAuthError,
                IretiInvalidCredentials,
            )
            from .distributors.ireti.const import CONF_PASSWORD, CONF_USERNAME

            session = async_create_clientsession(self.hass)
            auth = IretiAuthClient(session)

            try:
                await auth.async_login(user_input["username"], user_input["password"])
            except IretiInvalidCredentials:
                errors["base"] = "invalid_auth_username"
            except IretiAuthError:
                _LOGGER.exception("Login Ireti fallito (reauth)")
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception("Errore imprevisto durante il login Ireti (reauth)")
                errors["base"] = "cannot_connect"
            else:
                nuovi_dati = {
                    **self._reauth_entry.data,
                    CONF_USERNAME: user_input["username"],
                    CONF_PASSWORD: user_input["password"],
                }
                self.hass.config_entries.async_update_entry(self._reauth_entry, data=nuovi_dati)
                await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="ireti_reauth_user",
            data_schema=vol.Schema({
                vol.Required("username"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
            description_placeholders={
                "pod_correnti": ", ".join(self._reauth_entry.data.get(CONF_PODS, []))
            },
        )

    # ------------------------------------------------------------------
    # Ramo SET Distribuzione: login email/password su Azure AD B2C (nessun
    # OTP) -> POD scoperti dall'account (profile/customer + utility/active),
    # come ireti.
    # ------------------------------------------------------------------

    def _nuova_sessione_set(self):
        from .distributors.setdistribuzione.auth import nuovo_cookie_jar

        return async_create_clientsession(self.hass, cookie_jar=nuovo_cookie_jar())

    async def _async_set_login(
        self, session, email: str, password: str
    ) -> tuple[str | None, str | None]:
        """(access_token, None) se il login riesce, (None, chiave d'errore)
        altrimenti. Condiviso da onboarding e reauth."""
        from .distributors.setdistribuzione.auth import (
            SetDistribuzioneAuthClient,
            SetDistribuzioneAuthError,
            SetDistribuzioneInvalidCredentials,
        )

        try:
            token = await SetDistribuzioneAuthClient(session).async_login(email, password)
        except SetDistribuzioneInvalidCredentials:
            return None, "invalid_auth_email"
        except SetDistribuzioneAuthError:
            _LOGGER.exception("Login SET Distribuzione fallito")
            return None, "cannot_connect"
        except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
            _LOGGER.exception("Errore imprevisto durante il login SET Distribuzione")
            return None, "cannot_connect"
        return token, None

    async def async_step_setdistribuzione_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}

        if user_input is not None:
            if self._set_session is None:
                self._set_session = self._nuova_sessione_set()
            token, errore = await self._async_set_login(
                self._set_session, user_input["email"], user_input["password"]
            )
            if errore:
                errors["base"] = errore
            else:
                self._set_email = user_input["email"]
                self._set_password = user_input["password"]
                self._set_access_token = token
                return await self.async_step_setdistribuzione_pod()

        return self.async_show_form(
            step_id="setdistribuzione_user",
            data_schema=vol.Schema({
                vol.Required("email"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
        )

    async def async_step_setdistribuzione_pod(self, user_input: dict[str, Any] | None = None):
        from .distributors.setdistribuzione.api import (
            SetDistribuzioneApiClient,
            SetDistribuzioneApiError,
        )
        from .distributors.setdistribuzione.const import (
            CONF_EMAIL,
            CONF_ORARIO_RICHIESTA,
            CONF_PASSWORD,
            CONF_PODS,
            orario_casuale,
        )

        if not self._set_pods:
            api = SetDistribuzioneApiClient(self._set_session, self._set_access_token)
            try:
                self._set_pods = await api.async_get_pod_account()
            except SetDistribuzioneApiError:
                _LOGGER.exception("Errore nel recupero dei POD SET Distribuzione")
                return self.async_abort(reason="setdistribuzione_pods_failed")
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception("Errore imprevisto nel recupero dei POD SET Distribuzione")
                return self.async_abort(reason="setdistribuzione_pods_failed")

        pod_codes = [p["pod"] for p in self._set_pods]
        if not pod_codes:
            # Account mySET registrato ma senza forniture (profilo
            # "Prospect", la situazione della prima cattura del 13/09/2026).
            return self.async_abort(reason="no_setdistribuzione_pods")

        def crea_entry(pods: list[str]):
            titolo = pods[0] if len(pods) == 1 else f"{len(pods)} POD"
            return self.async_create_entry(
                title=f"SET Distribuzione ({titolo})",
                data={
                    "distributor": "setdistribuzione",
                    "comune": self._comune_name,
                    CONF_EMAIL: self._set_email,
                    CONF_PASSWORD: self._set_password,
                    CONF_PODS: pods,
                },
                # Orario casuale per installazione, come edistribuzione.
                options={CONF_ORARIO_RICHIESTA: orario_casuale()},
            )

        if len(pod_codes) == 1:
            return crea_entry(pod_codes)

        if user_input is not None:
            scelti = user_input[CONF_PODS]
            if not scelti:
                return self.async_show_form(
                    step_id="setdistribuzione_pod",
                    data_schema=self._schema_setdistribuzione_pod(),
                    errors={"pods": "nessun_pod_selezionato"},
                )
            return crea_entry(scelti)

        return self.async_show_form(
            step_id="setdistribuzione_pod", data_schema=self._schema_setdistribuzione_pod()
        )

    def _schema_setdistribuzione_pod(self) -> vol.Schema:
        from .distributors.setdistribuzione.const import CONF_PODS

        opzioni = [
            {"value": p["pod"], "label": f"{p['pod']} ({p['nome']})" if p["nome"] else p["pod"]}
            for p in self._set_pods
        ]
        return vol.Schema({
            vol.Required(CONF_PODS, default=[p["pod"] for p in self._set_pods]): selector.SelectSelector(
                selector.SelectSelectorConfig(options=opzioni, multiple=True)
            )
        })

    async def async_step_setdistribuzione_reauth_user(
        self, user_input: dict[str, Any] | None = None
    ):
        """Reauth SET Distribuzione: stesso login dell'onboarding, niente
        riselezione POD - aggiorna email/password sulla entry esistente."""
        errors: dict[str, str] = {}

        if user_input is not None:
            from .distributors.setdistribuzione.const import CONF_EMAIL, CONF_PASSWORD

            _, errore = await self._async_set_login(
                self._nuova_sessione_set(), user_input["email"], user_input["password"]
            )
            if errore:
                errors["base"] = errore
            else:
                nuovi_dati = {
                    **self._reauth_entry.data,
                    CONF_EMAIL: user_input["email"],
                    CONF_PASSWORD: user_input["password"],
                }
                self.hass.config_entries.async_update_entry(self._reauth_entry, data=nuovi_dati)
                await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="setdistribuzione_reauth_user",
            data_schema=vol.Schema({
                vol.Required("email"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
            description_placeholders={
                "pod_correnti": ", ".join(self._reauth_entry.data.get(CONF_PODS, []))
            },
        )

    # ------------------------------------------------------------------
    # Ramo PUF (Edyna, V-Reti): login nome utente/password sul portale
    # Terranova PUF (nessun OTP) -> POD scoperti dalla griglia Utenze. Gli
    # step sono gli stessi per tutti i distributori su quel portale,
    # parametrizzati sul Portale del loro modulo (come i "pcf" su
    # _pcf_module). La sessione è un cookie, non un token: il client di
    # navigazione resta in self._puf_api finché il flow dura.
    # ------------------------------------------------------------------

    def _puf_portale(self):
        return DISTRIBUTOR_REGISTRY[self._distributor_key]["module"].PORTALE

    def _puf_placeholders(self) -> dict[str, str]:
        portale = self._puf_portale()
        return {
            "distributor": portale.nome,
            "portale": portale.host.removeprefix("https://"),
        }

    def _nuova_sessione_puf(self):
        from .distributors.puf_common.auth import nuovo_cookie_jar

        return async_create_clientsession(self.hass, cookie_jar=nuovo_cookie_jar())

    async def _async_puf_login(self, session, username: str, password: str):
        """(pagina, None) se il login riesce, (None, chiave d'errore)
        altrimenti. Condiviso da onboarding e reauth."""
        from .distributors.puf_common.auth import (
            PufAuthClient,
            PufAuthError,
            PufInvalidCredentials,
        )

        portale = self._puf_portale()
        try:
            pagina = await PufAuthClient(session, portale).async_login(username, password)
        except PufInvalidCredentials:
            return None, "invalid_auth_username"
        except PufAuthError:
            _LOGGER.exception("Login %s fallito", portale.nome)
            return None, "cannot_connect"
        except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
            _LOGGER.exception("Errore imprevisto durante il login %s", portale.nome)
            return None, "cannot_connect"
        return pagina, None

    async def async_step_puf_user(self, user_input: dict[str, Any] | None = None):
        from .distributors.puf_common.api import PufApiClient

        errors: dict[str, str] = {}

        if user_input is not None:
            if self._puf_session is None:
                self._puf_session = self._nuova_sessione_puf()
            pagina, errore = await self._async_puf_login(
                self._puf_session, user_input["username"], user_input["password"]
            )
            if errore:
                errors["base"] = errore
            else:
                self._puf_username = user_input["username"]
                self._puf_password = user_input["password"]
                self._puf_api = PufApiClient(self._puf_session, pagina, self._puf_portale())
                return await self.async_step_puf_pod()

        return self.async_show_form(
            step_id="puf_user",
            data_schema=vol.Schema({
                vol.Required("username"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
            description_placeholders=self._puf_placeholders(),
        )

    async def async_step_puf_pod(self, user_input: dict[str, Any] | None = None):
        from .distributors.puf_common.api import PufApiError
        from .distributors.puf_common.const import (
            CONF_ORARIO_RICHIESTA,
            CONF_PASSWORD,
            CONF_PODS,
            CONF_USERNAME,
            orario_casuale,
        )

        portale = self._puf_portale()
        if not self._puf_pods:
            try:
                self._puf_pods = await self._puf_api.async_get_pod_account()
            except PufApiError:
                _LOGGER.exception("Errore nel recupero dei POD %s", portale.nome)
                return self.async_abort(
                    reason="puf_pods_failed", description_placeholders=self._puf_placeholders()
                )
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception("Errore imprevisto nel recupero dei POD %s", portale.nome)
                return self.async_abort(
                    reason="puf_pods_failed", description_placeholders=self._puf_placeholders()
                )

        pod_codes = [p["pod"] for p in self._puf_pods]
        if not pod_codes:
            # Account registrato ma senza forniture elettriche di prelievo
            # (la situazione delle catture di login di Edyna e V-Reti).
            return self.async_abort(
                reason="no_puf_pods", description_placeholders=self._puf_placeholders()
            )

        def crea_entry(pods: list[str]):
            titolo = pods[0] if len(pods) == 1 else f"{len(pods)} POD"
            return self.async_create_entry(
                title=f"{portale.nome} ({titolo})",
                data={
                    "distributor": self._distributor_key,
                    "comune": self._comune_name,
                    CONF_USERNAME: self._puf_username,
                    CONF_PASSWORD: self._puf_password,
                    CONF_PODS: pods,
                },
                # Orario casuale per installazione, come gli altri distributori.
                options={CONF_ORARIO_RICHIESTA: orario_casuale()},
            )

        if len(pod_codes) == 1:
            return crea_entry(pod_codes)

        if user_input is not None:
            scelti = user_input[CONF_PODS]
            if not scelti:
                return self.async_show_form(
                    step_id="puf_pod",
                    data_schema=self._schema_puf_pod(),
                    errors={"pods": "nessun_pod_selezionato"},
                    description_placeholders=self._puf_placeholders(),
                )
            return crea_entry(scelti)

        return self.async_show_form(
            step_id="puf_pod",
            data_schema=self._schema_puf_pod(),
            description_placeholders=self._puf_placeholders(),
        )

    def _schema_puf_pod(self) -> vol.Schema:
        from .distributors.puf_common.const import CONF_PODS

        opzioni = [
            {"value": p["pod"], "label": f"{p['pod']} ({p['nome']})" if p["nome"] else p["pod"]}
            for p in self._puf_pods
        ]
        return vol.Schema({
            vol.Required(CONF_PODS, default=[p["pod"] for p in self._puf_pods]): selector.SelectSelector(
                selector.SelectSelectorConfig(options=opzioni, multiple=True)
            )
        })

    async def async_step_puf_reauth_user(self, user_input: dict[str, Any] | None = None):
        """Reauth PUF: stesso login dell'onboarding, niente riselezione POD -
        aggiorna nome utente e password sulla entry esistente."""
        errors: dict[str, str] = {}

        if user_input is not None:
            from .distributors.puf_common.const import CONF_PASSWORD, CONF_USERNAME

            _, errore = await self._async_puf_login(
                self._nuova_sessione_puf(), user_input["username"], user_input["password"]
            )
            if errore:
                errors["base"] = errore
            else:
                nuovi_dati = {
                    **self._reauth_entry.data,
                    CONF_USERNAME: user_input["username"],
                    CONF_PASSWORD: user_input["password"],
                }
                self.hass.config_entries.async_update_entry(self._reauth_entry, data=nuovi_dati)
                await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="puf_reauth_user",
            data_schema=vol.Schema({
                vol.Required("username"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
            description_placeholders={
                **self._puf_placeholders(),
                "pod_correnti": ", ".join(self._reauth_entry.data.get(CONF_PODS, [])),
            },
        )

    # ------------------------------------------------------------------
    # Reauth E-Distribuzione: stesso login+OTP dell'onboarding iniziale,
    # ma niente selezione POD (la entry esistente ha gia' i suoi) - alla
    # fine aggiorna il refresh_token sulla entry esistente invece di
    # crearne una nuova. Step separati da async_step_edistribuzione_user/
    # _otp (non riusati direttamente) per non dover far diramare quelli
    # tra "crea nuova entry" e "aggiorna quella esistente", che avrebbe
    # significato toccare codice gia' testato in produzione per aggiungere
    # un ramo usato raramente.
    # ------------------------------------------------------------------

    async def async_step_edistribuzione_reauth_user(
        self, user_input: dict[str, Any] | None = None
    ):
        errors: dict[str, str] = {}

        if user_input is not None:
            from .distributors.edistribuzione.auth import (
                EdistribuzioneAuthClient,
                EdistribuzioneBloccoAntibot,
                EdistribuzioneErroreTecnico,
                EdistribuzioneInvalidCredentials,
                EdistribuzioneParsingError,
                EdistribuzioneTroppeSessioni,
            )

            # Sessione dedicata e riusata tra i retry, come nel login
            # iniziale: vedi il commento in async_step_edistribuzione_user -
            # con la sessione condivisa di Home Assistant questa catena di
            # redirect Salesforce puo' andare in loop perche' il cookie di
            # sessione impostato a meta' strada non viene rimandato.
            if self._edistribuzione_session is None:
                self._edistribuzione_session = async_create_clientsession(self.hass)
            self._edistribuzione_auth = EdistribuzioneAuthClient(
                self._edistribuzione_session
            )

            try:
                await self._edistribuzione_auth.async_begin_login(
                    user_input["email"], user_input["password"]
                )
            except EdistribuzioneInvalidCredentials:
                errors["base"] = "invalid_auth_email"
            except EdistribuzioneTroppeSessioni:
                _LOGGER.warning(
                    "Login E-Distribuzione rifiutato (reauth): troppe sessioni "
                    "aperte sull'account"
                )
                errors["base"] = "troppe_sessioni"
            except EdistribuzioneBloccoAntibot:
                errors["base"] = "bloccato_antibot"
            except EdistribuzioneErroreTecnico:
                errors["base"] = "errore_tecnico_portale"
            except EdistribuzioneParsingError:
                _LOGGER.exception(
                    "Parsing della pagina di login E-Distribuzione fallito (reauth)"
                )
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception(
                    "Errore imprevisto durante il login E-Distribuzione (reauth)"
                )
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_edistribuzione_reauth_otp()

        return self.async_show_form(
            step_id="edistribuzione_reauth_user",
            data_schema=vol.Schema({
                vol.Required("email"): str,
                vol.Required("password"): str,
            }),
            errors=errors,
            description_placeholders={"pod_correnti": ", ".join(
                self._reauth_entry.data.get("pods", [])
            )},
        )

    async def async_step_edistribuzione_reauth_otp(
        self, user_input: dict[str, Any] | None = None
    ):
        errors: dict[str, str] = {}
        avviso = self._edistribuzione_avviso_iniziale()

        if user_input is not None:
            from .distributors.edistribuzione.auth import (
                EdistribuzioneInvalidOtp,
                EdistribuzioneParsingError,
                EdistribuzionePasswordScaduta,
                EdistribuzioneTroppeSessioni,
            )

            form_senza_codice = await self._async_edistribuzione_otp_senza_codice(
                "edistribuzione_reauth_otp", user_input, avviso
            )
            if form_senza_codice is not None:
                return form_senza_codice

            try:
                tokens = await self._edistribuzione_auth.async_submit_otp(user_input["otp"])
            except EdistribuzioneInvalidOtp:
                errors["base"] = "invalid_otp"
            except EdistribuzioneTroppeSessioni:
                errors["base"] = "troppe_sessioni"
            except EdistribuzionePasswordScaduta:
                # Password scaduta: il login non puo' completarsi finche'
                # non viene cambiata sul sito (issue #9). Abort e non
                # errore nel form, perche' l'OTP e' gia' stato consumato.
                _LOGGER.warning(
                    "Login E-Distribuzione: il portale chiede di cambiare la "
                    "password prima di completare l'accesso"
                )
                return self.async_abort(reason="edistribuzione_password_scaduta")
            except EdistribuzioneParsingError:
                # Vedi commento in async_step_edistribuzione_otp: l'OTP e'
                # gia' stato accettato, un retry sullo stesso form non
                # risolverebbe nulla.
                _LOGGER.exception(
                    "Parsing della pagina OTP E-Distribuzione fallito (reauth)"
                )
                return self.async_abort(reason="edistribuzione_otp_exchange_failed")
            except Exception:  # noqa: BLE001
                _LOGGER.exception(
                    "Errore imprevisto durante lo scambio del codice OTP E-Distribuzione (reauth)"
                )
                return self.async_abort(reason="edistribuzione_otp_exchange_failed")
            else:
                from .distributors.edistribuzione.const import CONF_REFRESH_TOKEN

                nuovi_dati = {
                    **self._reauth_entry.data,
                    CONF_REFRESH_TOKEN: tokens.refresh_token,
                    CONF_CLIENT_ID_OAUTH: OAUTH_CLIENT_ID,
                }
                self.hass.config_entries.async_update_entry(self._reauth_entry, data=nuovi_dati)
                await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self._edistribuzione_form_otp(
            "edistribuzione_reauth_otp", errors, avviso
        )

    async def async_step_edistribuzione_reauth(
        self, user_input: dict[str, Any] | None = None
    ):
        """Come riaccedere: dal browser (consigliato), o con password e OTP,
        offerto lo stesso per quando E-Distribuzione lo riaccettera'."""
        return self.async_show_menu(
            step_id="edistribuzione_reauth",
            menu_options=["edistribuzione_reauth_browser", "edistribuzione_reauth_user"],
            description_placeholders={
                "pod_correnti": ", ".join(self._reauth_entry.data.get(CONF_PODS, []))
            },
        )

    async def async_step_edistribuzione_reauth_browser(
        self, user_input: dict[str, Any] | None = None
    ):
        """Nuovo accesso dal browser per una entry esistente: aggiorna il
        refresh_token mantenendo POD, opzioni e storico.

        Il link non forza un nuovo login, quindi un browser gia' collegato al
        portale con un altro account darebbe i token di quell'account: prima
        di salvarli si controlla che vedano almeno uno dei POD della entry."""
        from .distributors.edistribuzione.api import EdistribuzioneApiClient
        from .distributors.edistribuzione.const import CONF_REFRESH_TOKEN

        step_id = "edistribuzione_reauth_browser"
        if user_input is None:
            return self._edistribuzione_form_browser(step_id, {})

        tokens, errore, dettaglio = self._edistribuzione_token_da_browser(
            user_input["redirect"]
        )
        if errore:
            return self._edistribuzione_form_browser(step_id, {"base": errore}, dettaglio)

        api = EdistribuzioneApiClient(async_get_clientsession(self.hass), tokens.access_token)
        try:
            forniture = await api.async_get_supplies()
        except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
            # I token sono validi per ore: lo stesso indirizzo si puo'
            # reincollare quando le API rispondono di nuovo.
            _LOGGER.exception("Recupero dei POD E-Distribuzione fallito (reauth dal browser)")
            return self._edistribuzione_form_browser(step_id, {"base": "cannot_connect"})

        pod_entry = set(self._reauth_entry.data.get(CONF_PODS, []))
        if pod_entry and not pod_entry & {p.get("IdPod") for p in forniture}:
            _LOGGER.warning(
                "Reauth E-Distribuzione dal browser: l'account non vede nessuno dei POD %s",
                ", ".join(sorted(pod_entry)),
            )
            return self._edistribuzione_form_browser(step_id, {"base": "altro_account"})

        self.hass.config_entries.async_update_entry(
            self._reauth_entry,
            data={
                **self._reauth_entry.data,
                CONF_REFRESH_TOKEN: tokens.refresh_token,
                CONF_CLIENT_ID_OAUTH: OAUTH_CLIENT_ID,
            },
        )
        await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
        return self.async_abort(reason="reauth_successful")

    # ------------------------------------------------------------------
    # Reauth (generico, dispatcha sul distributore della entry esistente)
    # ------------------------------------------------------------------

    async def async_step_reauth(self, entry_data: dict[str, Any]):
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        self._distributor_key = self._reauth_entry.data["distributor"]
        kind = DISTRIBUTOR_REGISTRY[self._distributor_key]["kind"]
        if kind == "pcf":
            return await self.async_step_reauth_confirm()
        if kind == "edistribuzione":
            return await self.async_step_edistribuzione_reauth()
        if kind == "areti":
            return await self.async_step_areti_reauth_user()
        if kind == "ireti":
            return await self.async_step_ireti_reauth_user()
        if kind == "setdistribuzione":
            return await self.async_step_setdistribuzione_reauth_user()
        if kind == "puf":
            return await self.async_step_puf_reauth_user()
        return self.async_abort(reason="reauth_not_supported")

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        modulo = self._pcf_module()

        if user_input is not None:
            errore = await modulo.async_valida_credenziali(
                self.hass, user_input[CONF_CLIENT_ID], user_input[CONF_SECRET_ID]
            )
            if errore:
                errors["base"] = errore
            else:
                nuovi_dati = {
                    **self._reauth_entry.data,
                    CONF_CLIENT_ID: user_input[CONF_CLIENT_ID],
                    CONF_SECRET_ID: user_input[CONF_SECRET_ID],
                }
                self.hass.config_entries.async_update_entry(self._reauth_entry, data=nuovi_dati)
                await self.hass.config_entries.async_reload(self._reauth_entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({
                vol.Required(CONF_CLIENT_ID): str,
                vol.Required(CONF_SECRET_ID): str,
            }),
            errors=errors,
            description_placeholders={
                "distributor": modulo.DISPLAY_NAME,
                "portal_url": modulo.PORTAL_URL,
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> ContatoreLettureOptionsFlow:
        return ContatoreLettureOptionsFlow()


class ContatoreLettureOptionsFlow(config_entries.OptionsFlow):
    """Aggiungi/rimuovi POD e imposta l'orario, dopo la configurazione iniziale.

    Generico: legge il distributore dalla config entry (self.config_entry.data)
    per sapere quale modulo usare per validare i POD. Per Ireti e SET
    Distribuzione (kind non ancora gestiti qui sotto) non offre nulla di
    specifico oggi: solo un abort chiaro.
    """

    def _modulo(self):
        distributor_key = self.config_entry.data["distributor"]
        return DISTRIBUTOR_REGISTRY[distributor_key]["module"]

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        distributor_key = self.config_entry.data["distributor"]
        kind = DISTRIBUTOR_REGISTRY[distributor_key]["kind"]
        if kind == "pcf":
            # Niente voce "orario": dal passaggio al modello a mese chiuso
            # (i dati si pubblicano a mese solare concluso, non a una certa
            # ora del giorno) non c'è più un orario di pubblicazione da
            # configurare per Duereti/Unareti.
            return self.async_show_menu(
                step_id="init",
                menu_options=["aggiungi_pod", "rimuovi_pod"],
            )
        if kind == "edistribuzione":
            from .distributors.edistribuzione.manuale import e_manuale

            if e_manuale(self.config_entry):
                # Nessun POD da aggiungere ne' orario: l'unica cosa da fare
                # su una entry manuale e' caricare un file.
                return await self.async_step_edistribuzione_importa_file()
            return self.async_show_menu(
                step_id="init",
                menu_options=[
                    "edistribuzione_aggiungi_pod",
                    "edistribuzione_rimuovi_pod",
                    "orario",
                ],
            )
        if kind == "areti":
            # Niente voce "orario": a differenza di PCF/E-Distribuzione non
            # sappiamo a che ora del giorno Areti pubblica un mese appena
            # chiuso (vedi const.py di areti), quindi non c'e' ancora una
            # base per renderlo configurabile.
            return self.async_show_menu(
                step_id="init",
                menu_options=["areti_aggiungi_pod", "areti_rimuovi_pod"],
            )
        return self.async_abort(reason="options_not_supported")

    async def async_step_edistribuzione_importa_file(
        self, user_input: dict[str, Any] | None = None
    ):
        """Carica un export CSV della curva dal portale E-Distribuzione."""
        from .distributors.edistribuzione.const import URL_CURVE_DI_CARICO
        from .distributors.edistribuzione.csv_curve import CsvCurveError

        errors: dict[str, str] = {}
        dettaglio = ""
        if user_input is not None:
            manuale = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
            if manuale is None:
                return self.async_abort(reason="voce_non_caricata")
            try:
                contenuto = await self.hass.async_add_executor_job(
                    _leggi_file_caricato, self.hass, user_input["file"]
                )
                curva = await manuale.async_importa_csv(contenuto)
            except CsvCurveError as err:
                errors["file"] = "csv_non_valido"
                dettaglio = str(err)
            except ValueError:
                # Da process_uploaded_file: file scaduto o caricamento non finito.
                errors["file"] = "file_non_disponibile"
            except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                _LOGGER.exception("Import del CSV E-Distribuzione fallito")
                errors["file"] = "import_fallito"
            else:
                return self.async_abort(
                    reason="csv_importato",
                    description_placeholders={
                        "giorni": str(len(curva.giorni)),
                        "data_da": curva.giorni[0].strftime("%d/%m/%Y"),
                        "data_a": curva.giorni[-1].strftime("%d/%m/%Y"),
                        "kwh": f"{curva.kwh_totali:.3f}".replace(".", ","),
                        "pod": manuale.pods[0],
                    },
                )

        return self.async_show_form(
            step_id="edistribuzione_importa_file",
            data_schema=_schema_file_csv(),
            errors=errors,
            description_placeholders={
                "pod": self.config_entry.data[CONF_PODS][0],
                "dettaglio": dettaglio,
                "url_curve": URL_CURVE_DI_CARICO,
            },
        )

    async def async_step_orario(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            orario = dt_util.parse_time(user_input[CONF_ORARIO_RICHIESTA])
            opzioni = {
                k: v for k, v in self.config_entry.options.items() if k != CONF_ORA_RICHIESTA
            }
            opzioni[CONF_ORARIO_RICHIESTA] = orario.strftime("%H:%M")
            return self.async_create_entry(title="", data=opzioni)

        attuale = self._orario_attuale()
        return self.async_show_form(
            step_id="orario",
            data_schema=vol.Schema({
                vol.Required(
                    CONF_ORARIO_RICHIESTA, default=f"{attuale}:00"
                ): selector.TimeSelector()
            }),
            description_placeholders={"orario_attuale": attuale},
        )

    def _orario_attuale(self) -> str:
        """Orario "HH:MM" salvato nelle opzioni, anche nel vecchio formato
        a sola ora; il coordinator ne salva sempre uno all'avvio, quindi
        il ripiego casuale serve solo per una entry mai avviata."""
        orario = orario_da_opzioni(self.config_entry.options)
        if orario is not None:
            return orario.strftime("%H:%M")
        return orario_casuale()

    async def async_step_aggiungi_pod(self, user_input: dict[str, Any] | None = None):
        pods = list(self.config_entry.data.get(CONF_PODS, []))
        errors: dict[str, str] = {}
        conflitto: str | None = None
        modulo = self._modulo()

        if user_input is not None:
            conflitto = pod_gia_configurato(
                self.hass,
                user_input["pod"],
                pods_gia_in_flow=pods,
                escludi_entry_id=self.config_entry.entry_id,
            )
            if conflitto:
                errors["pod"] = "pod_duplicato"
            else:
                # Il POD aggiunto dopo parte dal mese corrente (nessun
                # backfill automatico, come Areti): il ticket dell'ultimo
                # mese concluso qui non serve, lo storico si recupera a mano.
                errore, _verifica = await modulo.async_valida_pod(
                    self.hass,
                    self.config_entry.data[CONF_CLIENT_ID],
                    self.config_entry.data[CONF_SECRET_ID],
                    user_input["pod"],
                    user_input["df"],
                )
                if errore:
                    errors["pod"] = errore
                    return self.async_show_form(
                        step_id="aggiungi_pod",
                        data_schema=STEP_POD_SCHEMA,
                        errors=errors,
                        description_placeholders={
                            "pod_correnti": ", ".join(p["pod"] for p in pods) or "nessuno",
                            "pod_conflitto": "",
                        },
                    )
                pods.append({"pod": user_input["pod"], "df": user_input["df"]})
                new_data = {**self.config_entry.data, CONF_PODS: pods}
                self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
                await self.hass.config_entries.async_reload(self.config_entry.entry_id)
                return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="aggiungi_pod",
            data_schema=STEP_POD_SCHEMA,
            errors=errors,
            description_placeholders={
                "pod_correnti": ", ".join(p["pod"] for p in pods) or "nessuno",
                "pod_conflitto": conflitto or "",
            },
        )

    async def async_step_rimuovi_pod(self, user_input: dict[str, Any] | None = None):
        pods = list(self.config_entry.data.get(CONF_PODS, []))

        if not pods:
            return self.async_abort(reason="nessun_pod")

        if user_input is not None:
            da_rimuovere = set(user_input.get("pods_da_rimuovere", []))
            if len(da_rimuovere) >= len(pods):
                return self.async_show_form(
                    step_id="rimuovi_pod",
                    data_schema=self._schema_rimuovi(pods),
                    errors={"pods_da_rimuovere": "non_puoi_rimuoverli_tutti"},
                )
            pods_rimasti = [p for p in pods if p["pod"] not in da_rimuovere]
            new_data = {**self.config_entry.data, CONF_PODS: pods_rimasti}
            self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
            await self.hass.config_entries.async_reload(self.config_entry.entry_id)
            return self.async_create_entry(title="", data={})

        return self.async_show_form(step_id="rimuovi_pod", data_schema=self._schema_rimuovi(pods))

    @staticmethod
    def _schema_rimuovi(pods: list[dict]) -> vol.Schema:
        opzioni = [p["pod"] for p in pods]
        return vol.Schema({
            vol.Required("pods_da_rimuovere", default=[]): selector.SelectSelector(
                selector.SelectSelectorConfig(options=opzioni, multiple=True)
            )
        })

    # ------------------------------------------------------------------
    # E-Distribuzione: aggiungi/rimuovi POD
    #
    # A differenza di PCF, qui non serve un dato fiscale per POD (sono
    # tutti gia' sull'account autenticato): per aggiungerne uno nuovo
    # basta rifare il refresh del token e richiedere di nuovo l'elenco
    # POD dell'account, senza richiedere email/password/OTP di nuovo.
    # ------------------------------------------------------------------

    async def async_step_edistribuzione_aggiungi_pod(
        self, user_input: dict[str, Any] | None = None
    ):
        from .distributors.edistribuzione.api import EdistribuzioneApiClient
        from .distributors.edistribuzione.auth import EdistribuzioneAuthClient
        from .distributors.edistribuzione.const import CONF_PODS, CONF_REFRESH_TOKEN

        pods_attuali = list(self.config_entry.data.get(CONF_PODS, []))

        if user_input is not None:
            nuovi = user_input.get("pods_da_aggiungere", [])
            if not nuovi:
                return self.async_abort(reason="nessun_pod_selezionato")
            pods_finali = pods_attuali + [p for p in nuovi if p not in pods_attuali]
            new_data = {**self.config_entry.data, CONF_PODS: pods_finali}
            self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
            await self.hass.config_entries.async_reload(self.config_entry.entry_id)
            return self.async_create_entry(title="", data={})

        session = async_get_clientsession(self.hass)
        auth = EdistribuzioneAuthClient(session)
        try:
            tokens = await auth.async_refresh_access_token(
                self.config_entry.data[CONF_REFRESH_TOKEN],
                client_id_della_entry(self.config_entry.data),
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Refresh del token E-Distribuzione fallito nelle opzioni")
            return self.async_abort(reason="edistribuzione_refresh_failed")

        api = EdistribuzioneApiClient(session, tokens.access_token)
        try:
            tutti_pod = await api.async_get_supplies()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Recupero POD E-Distribuzione fallito nelle opzioni")
            return self.async_abort(reason="edistribuzione_supplies_failed")

        pods_disponibili = [p for p in tutti_pod if p["IdPod"] not in pods_attuali]
        if not pods_disponibili:
            return self.async_abort(reason="nessun_pod_da_aggiungere")

        opzioni = [{"value": p["IdPod"], "label": _etichetta_pod(p)} for p in pods_disponibili]

        return self.async_show_form(
            step_id="edistribuzione_aggiungi_pod",
            data_schema=vol.Schema({
                vol.Required("pods_da_aggiungere", default=[]): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=opzioni, multiple=True)
                )
            }),
            description_placeholders={
                "pod_correnti": ", ".join(pods_attuali) or "nessuno",
            },
        )

    async def async_step_edistribuzione_rimuovi_pod(
        self, user_input: dict[str, Any] | None = None
    ):
        from .distributors.edistribuzione.const import CONF_PODS

        pods = list(self.config_entry.data.get(CONF_PODS, []))
        if not pods:
            return self.async_abort(reason="nessun_pod")

        if user_input is not None:
            da_rimuovere = set(user_input.get("pods_da_rimuovere", []))
            if len(da_rimuovere) >= len(pods):
                return self.async_show_form(
                    step_id="edistribuzione_rimuovi_pod",
                    data_schema=self._schema_rimuovi_edistribuzione(pods),
                    errors={"pods_da_rimuovere": "non_puoi_rimuoverli_tutti"},
                )
            pods_rimasti = [p for p in pods if p not in da_rimuovere]
            new_data = {**self.config_entry.data, CONF_PODS: pods_rimasti}
            self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
            await self.hass.config_entries.async_reload(self.config_entry.entry_id)
            return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="edistribuzione_rimuovi_pod",
            data_schema=self._schema_rimuovi_edistribuzione(pods),
        )

    @staticmethod
    def _schema_rimuovi_edistribuzione(pods: list[str]) -> vol.Schema:
        return vol.Schema({
            vol.Required("pods_da_rimuovere", default=[]): selector.SelectSelector(
                selector.SelectSelectorConfig(options=pods, multiple=True)
            )
        })

    # ------------------------------------------------------------------
    # Areti: aggiungi/rimuovi POD
    #
    # A differenza di E-Distribuzione, non e' verificato un endpoint che
    # elenchi "tutti i POD dell'account": aggiungere un POD significa
    # digitarlo a mano e validarlo (come i PCF), non sceglierlo da un
    # elenco scoperto automaticamente.
    # ------------------------------------------------------------------

    async def async_step_areti_aggiungi_pod(self, user_input: dict[str, Any] | None = None):
        from .distributors.areti.api import AretiApiClient, AretiApiError
        from .distributors.areti.auth import (
            AretiAuthClient,
            AretiAuthError,
            AretiPasswordDaCambiare,
            async_chiudi_sessione,
            async_create_session,
        )
        from .distributors.areti.const import CONF_EMAIL, CONF_PASSWORD

        pods = list(self.config_entry.data.get(CONF_PODS, []))
        errors: dict[str, str] = {}
        conflitto: str | None = None

        if user_input is not None:
            pod = user_input["pod"].strip().upper()
            conflitto = pod_gia_configurato(
                self.hass, pod, pods_gia_in_flow=pods, escludi_entry_id=self.config_entry.entry_id
            )
            if conflitto:
                errors["pod"] = "pod_duplicato"
            else:
                session = await async_create_session(self.hass)
                auth = AretiAuthClient(session)
                try:
                    contesto = await auth.async_login(
                        self.config_entry.data[CONF_EMAIL], self.config_entry.data[CONF_PASSWORD]
                    )
                    api = AretiApiClient(session, contesto)
                    await api.async_get_configurations(pod)
                except AretiApiError:
                    errors["pod"] = "areti_pod_non_valido"
                except AretiPasswordDaCambiare:
                    return self.async_abort(reason="areti_password_da_cambiare")
                except AretiAuthError:
                    _LOGGER.exception("Login Areti fallito nelle opzioni (aggiungi POD)")
                    return self.async_abort(reason="areti_login_failed")
                except Exception:  # noqa: BLE001 - vedi commento in edistribuzione_user
                    _LOGGER.exception("Errore imprevisto verificando il POD Areti %s", pod)
                    errors["pod"] = "cannot_connect"
                finally:
                    await async_chiudi_sessione(session)

                if not errors:
                    pods.append(pod)
                    new_data = {**self.config_entry.data, CONF_PODS: pods}
                    self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
                    await self.hass.config_entries.async_reload(self.config_entry.entry_id)
                    return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="areti_aggiungi_pod",
            data_schema=vol.Schema({vol.Required("pod"): str}),
            errors=errors,
            description_placeholders={
                "pod_correnti": ", ".join(pods) or "nessuno",
                "pod_conflitto": conflitto or "",
            },
        )

    async def async_step_areti_rimuovi_pod(self, user_input: dict[str, Any] | None = None):
        from .distributors.areti.const import CONF_MESE_DA_IMPORTARE

        pods = list(self.config_entry.data.get(CONF_PODS, []))
        if not pods:
            return self.async_abort(reason="nessun_pod")

        if user_input is not None:
            da_rimuovere = set(user_input.get("pods_da_rimuovere", []))
            if len(da_rimuovere) >= len(pods):
                return self.async_show_form(
                    step_id="areti_rimuovi_pod",
                    data_schema=self._schema_rimuovi_edistribuzione(pods),
                    errors={"pods_da_rimuovere": "non_puoi_rimuoverli_tutti"},
                )
            pods_rimasti = [p for p in pods if p not in da_rimuovere]
            cursori = {
                pod: mese
                for pod, mese in self.config_entry.data.get(CONF_MESE_DA_IMPORTARE, {}).items()
                if pod in pods_rimasti
            }
            new_data = {
                **self.config_entry.data,
                CONF_PODS: pods_rimasti,
                CONF_MESE_DA_IMPORTARE: cursori,
            }
            self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
            await self.hass.config_entries.async_reload(self.config_entry.entry_id)
            return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="areti_rimuovi_pod",
            data_schema=self._schema_rimuovi_edistribuzione(pods),
        )
