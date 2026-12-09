"""DataUpdateCoordinator per SET Distribuzione.

Design (il "perché" in documentation/protocols/set-distribuzione-protocol.md):

  - La curva con i quarti d'ora si chiede un giorno per richiesta
    (consumption con 'month' e 'day'). Ogni ciclo chiede il giorno atteso
    (oggi - RITARDO_DATI_GIORNI), se non è già nelle statistiche, più i
    giorni rimasti in coda. Stessa coda per-POD di edistribuzione/ireti: i
    giorni ricevuti escono, quelli mancanti o incompleti entrano e vengono
    riprovati, abbandonati con un avviso dopo ABBANDONO_CODA_DOPO_GIORNI.

  - Orario della richiesta scelto a caso per installazione tra le 18 e le
    22 (come edistribuzione tra le 16 e le 20), salvato nelle opzioni. Il
    primo ciclo dopo la configurazione chiede subito ieri, per verificare
    login e POD; da lì in poi si chiede solo dopo l'orario.

  - Il login (B2C, 4 richieste) si fa solo quando c'è una curva da chiedere.
    Nessun token conservato (refresh_token da 24 ore non
    rinnovabile, vedi const.py). Credenziali non valide sollevano
    ConfigEntryAuthFailed (HA avvia il reauth).

  - fiscalCode, profilo e contractId necessari ai path si rileggono dopo
    ogni login (2 richieste): un cambio di contratto sullo stesso POD non
    richiede di riconfigurare l'integrazione.

  - Immissione (A2), come E-Distribuzione: solo sui POD con impianto, per
    gli stessi giorni del prelievo, senza coda propria. Il portale non ha
    un campo "impianto" nelle forniture: un POD ne ha uno se nell'anno
    (o nel precedente) c'è un mese di immissione misurato, non stimato e
    maggiore di zero. Si controlla una volta al giorno, nei cicli che
    fanno già il login. Dopo un riavvio, finché quel controllo non è stato
    fatto, valgono come "con impianto" i POD che hanno già una serie di
    immissione importata: altrimenti i sensori resterebbero non
    disponibili fino al ciclo serale.

  - Nel primo ciclo serale con login confronta i totali dei singoli giorni
    SET con le statistiche locali. Riscarica solo le curve discordanti e le salva
    solo se complete, non stimate e coerenti con il totale SET.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from math import isfinite

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from ...const import DOMAIN
from ...consumo_periodo import leggi_consumi_giornalieri
from ...statistics_common import sanitize_statistic_id
from .api import SetDistribuzioneApiClient, SetDistribuzioneApiError
from .auth import (
    SetDistribuzioneAuthClient,
    SetDistribuzioneAuthError,
    SetDistribuzioneInvalidCredentials,
    nuovo_cookie_jar,
)
from .const import (
    ABBANDONO_CODA_DOPO_GIORNI,
    CONF_DATA_INSTALLAZIONE,
    CONF_EMAIL,
    CONF_GIORNI_DA_RIPROVARE,
    CONF_ORARIO_RICHIESTA,
    CONF_PASSWORD,
    CONF_PODS,
    CONF_ULTIMA_RIVERIFICA,
    DEFAULT_UPDATE_INTERVAL_MINUTES,
    GIORNI_RIVERIFICA,
    GRANDEZZA_IMMISSIONE,
    GRANDEZZA_PRELIEVO,
    MAX_GIORNI_IN_CODA,
    MAX_GIORNI_RECUPERO_STORICO,
    RITARDO_DATI_GIORNI,
    orario_casuale,
    orario_da_opzioni,
)
from .statistics import (
    async_esiste_immissione,
    async_get_ultima_data_disponibile,
    async_import_ore,
    ore_del_giorno,
)

_LOGGER = logging.getLogger(__name__)

# recupera_storico scrive le statistiche a blocchi di questa dimensione
# invece che una volta per giorno: ogni scrittura rilegge e riscrive
# l'intera serie del POD (statistics_common).
_GIORNI_PER_BLOCCO_RECUPERO = 31


def _giorni_nel_periodo(data_da: date, data_a: date) -> list[date]:
    """Elenco dei giorni compresi nell'intervallo, estremi inclusi."""
    giorni, cursore = [], data_da
    while cursore <= data_a:
        giorni.append(cursore)
        cursore += timedelta(days=1)
    return giorni


def _aggiorna_ultimo_giorno(
    dati_pod: dict, suffisso: str, giorno: date, kwh: float
) -> None:
    """Aggiorna 'ultimo giorno' (importato/immesso) solo in avanti.

    Un recupero di storico vecchio, o un giorno in coda arrivato in ritardo,
    non deve far tornare indietro i sensori diagnostici."""
    chiave_giorno = f"ultimo_giorno_{suffisso}"
    precedente = dati_pod.get(chiave_giorno)
    if precedente is not None and giorno.isoformat() < precedente:
        return
    dati_pod[chiave_giorno] = giorno.isoformat()
    dati_pod[f"kwh_ultimo_giorno_{suffisso}"] = kwh


class SetDistribuzioneCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} (SET Distribuzione)",
            update_interval=timedelta(minutes=DEFAULT_UPDATE_INTERVAL_MINUTES),
            config_entry=entry,
        )
        self.entry = entry
        self.pods: list[str] = list(entry.data[CONF_PODS])
        # Sessione con cookie jar proprio, non quotato: vedi nuovo_cookie_jar.
        self._session = async_create_clientsession(hass, cookie_jar=nuovo_cookie_jar())
        self._auth = SetDistribuzioneAuthClient(self._session)
        self._orario_ripiego: time | None = None
        # POD con impianto, riletti al più una volta al giorno (in memoria).
        self._pod_con_impianto: set[str] = set()
        self._pod_con_impianto_del: date | None = None
        # Dopo un riavvio l'elenco in memoria è vuoto e il controllo sul
        # portale arriva solo al primo ciclo con login: si parte dalla serie
        # di immissione già importata, se c'è (vedi _async_impianti_noti).
        self._impianti_da_statistiche_letti = False
        self._lock_importazione = asyncio.Lock()
        self._assicura_orario_richiesta()

    def _assicura_orario_richiesta(self) -> None:
        """Entry senza orario: ne sceglie uno casuale e lo salva nelle
        opzioni, così resta lo stesso ai riavvii (come edistribuzione)."""
        if CONF_ORARIO_RICHIESTA in self.entry.options:
            return
        orario = orario_casuale()
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_ORARIO_RICHIESTA: orario}
        )
        _LOGGER.info("Orario della richiesta giornaliera scelto a caso: %s", orario)

    @property
    def _orario_richiesta(self) -> time:
        """Orario (locale) da cui chiedere il giorno precedente."""
        orario = orario_da_opzioni(self.entry.options)
        if orario is not None:
            return orario
        # Valore rovinato: uno casuale per questo avvio, senza salvarlo.
        if self._orario_ripiego is None:
            self._orario_ripiego = time.fromisoformat(orario_casuale())
            _LOGGER.warning(
                "Orario richiesta non valido nelle opzioni (%r): uso le %s",
                self.entry.options.get(CONF_ORARIO_RICHIESTA),
                self._orario_ripiego.strftime("%H:%M"),
            )
        return self._orario_ripiego

    def _e_ora_di_chiedere(self) -> bool:
        """Al primo avvio subito (verifica login e POD), poi solo dopo
        l'orario della richiesta."""
        if not self.entry.data.get(CONF_DATA_INSTALLAZIONE):
            self.hass.config_entries.async_update_entry(
                self.entry,
                data={
                    **self.entry.data,
                    CONF_DATA_INSTALLAZIONE: dt_util.now().date().isoformat(),
                },
            )
            _LOGGER.info(
                "Primo avvio: richiedo subito il giorno precedente per verificare login "
                "e POD. Da domani le richieste partiranno dopo le %s; per lo storico "
                "usa l'azione contatore_letture.recupera_storico.",
                self._orario_richiesta.strftime("%H:%M"),
            )
            return True
        return dt_util.now().time() >= self._orario_richiesta

    async def _async_login(self) -> SetDistribuzioneApiClient:
        try:
            access_token = await self._auth.async_login(
                self.entry.data[CONF_EMAIL], self.entry.data[CONF_PASSWORD]
            )
        except SetDistribuzioneInvalidCredentials as err:
            raise ConfigEntryAuthFailed(f"Credenziali SET Distribuzione non valide: {err}") from err
        except SetDistribuzioneAuthError as err:
            raise UpdateFailed(f"Login SET Distribuzione fallito: {err}") from err
        return SetDistribuzioneApiClient(self._session, access_token)

    @staticmethod
    async def _async_riferimenti(api: SetDistribuzioneApiClient) -> dict[str, dict[str, str]]:
        try:
            return {p["pod"]: p for p in await api.async_get_pod_account()}
        except SetDistribuzioneApiError as err:
            raise UpdateFailed(f"Errore leggendo le forniture SET Distribuzione: {err}") from err

    @staticmethod
    async def _async_scarica_giorno(
        api: SetDistribuzioneApiClient, rif: dict[str, str], giorno: date,
        *, solo_non_stimate: bool = False, **kwargs,
    ) -> dict[datetime, float] | None:
        consumi = await api.async_get_consumi_giorno(
            rif["fiscal_code"], rif["profile"], rif["contract_id"], rif["pod"], giorno, **kwargs
        )
        return ore_del_giorno(consumi, giorno, solo_non_stimate=solo_non_stimate)

    async def _async_impianti_noti(self) -> set[str]:
        """POD con una serie di immissione già importata.

        Serve dopo un riavvio: il riconoscimento vero e proprio richiede un
        login, che avviene solo nel ciclo serale. Senza questo, fino ad
        allora i sensori di immissione resterebbero non disponibili anche se
        i dati ci sono (visti il 24/11/2026 dopo un riavvio mattutino)."""
        return {
            pod for pod in self.pods if await async_esiste_immissione(self.hass, pod)
        }

    async def _async_aggiorna_impianti(
        self, api: SetDistribuzioneApiClient, riferimenti: dict[str, dict[str, str]]
    ) -> set[str]:
        """POD per cui chiedere anche l'immissione. Riletti una volta al
        giorno; se la richiesta fallisce resta l'ultimo elenco noto e si
        riprova al login successivo."""
        oggi = dt_util.now().date()
        if self._pod_con_impianto_del == oggi:
            return self._pod_con_impianto
        con_impianto: set[str] = set()
        for pod in self.pods:
            rif = riferimenti.get(pod)
            if rif is None:
                continue
            try:
                for anno in (oggi.year, oggi.year - 1):
                    mesi = await api.async_get_mesi_anno(
                        rif["fiscal_code"], rif["profile"], rif["contract_id"], pod, anno,
                        GRANDEZZA_IMMISSIONE,
                    )
                    if any(not m.get("estimated") and (m.get("total") or 0) > 0 for m in mesi):
                        con_impianto.add(pod)
                        break
            except SetDistribuzioneApiError as err:
                _LOGGER.warning(
                    "Impossibile sapere se il POD %s immette energia, per ora non chiedo "
                    "l'immissione: %s", pod, err,
                )
                return self._pod_con_impianto
        self._pod_con_impianto = con_impianto
        self._pod_con_impianto_del = oggi
        return con_impianto

    async def _async_importa_immissione(
        self, api: SetDistribuzioneApiClient, rif: dict[str, str], giorni: list[date]
    ) -> tuple[date, float] | None:
        """Importa l'immissione dei giorni già ricevuti per il prelievo.

        Non tocca la coda e non fa fallire l'aggiornamento: un errore è solo
        un warning (come E-Distribuzione). Restituisce (ultimo giorno
        ricevuto, kWh di quel giorno), o None se non è arrivato nulla."""
        pod = rif["pod"]
        ricevuti: dict[date, dict[datetime, float]] = {}
        for giorno in giorni:
            try:
                ore = await self._async_scarica_giorno(
                    api, rif, giorno, grandezza=GRANDEZZA_IMMISSIONE
                )
            except SetDistribuzioneApiError as err:
                _LOGGER.warning(
                    "POD %s: errore recuperando l'immissione del %s: %s", pod, giorno, err
                )
                continue
            if ore is not None:
                ricevuti[giorno] = ore
        if not ricevuti:
            return None
        ore_tutte: dict[datetime, float] = {}
        for ore_giorno in ricevuti.values():
            ore_tutte.update(ore_giorno)
        await async_import_ore(self.hass, pod, ore_tutte, immissione=True)
        ultimo = max(ricevuti)
        return ultimo, sum(ricevuti[ultimo].values())

    # ------------------------------------------------------------------
    # Coda dei giorni da riprovare, PER POD (stesso meccanismo di
    # edistribuzione/ireti - vedi edistribuzione/coordinator.py per i
    # commenti estesi sul formato, qui non duplicati).
    # ------------------------------------------------------------------

    def _leggi_code(self) -> dict[str, dict[str, date]]:
        grezzo = self.entry.data.get(CONF_GIORNI_DA_RIPROVARE) or {}
        oggi = dt_util.now().date()

        def _con_date(coda: dict) -> dict[str, date]:
            risultato: dict[str, date] = {}
            for giorno, valore in coda.items():
                try:
                    risultato[giorno] = date.fromisoformat(valore)
                except (TypeError, ValueError):
                    risultato[giorno] = oggi
            return risultato

        return {pod: _con_date(coda) for pod, coda in grezzo.items()}

    def _scrivi_code(self, code: dict[str, dict[str, date]]) -> None:
        oggi = dt_util.now().date()
        pulite: dict[str, dict[str, str]] = {}
        for pod, coda in code.items():
            pulita = {
                giorno: da
                for giorno, da in coda.items()
                if (oggi - da).days < ABBANDONO_CODA_DOPO_GIORNI
            }
            abbandonati = set(coda) - set(pulita)
            if abbandonati:
                _LOGGER.warning(
                    "POD %s: giorni abbandonati dopo %d giorni in coda senza dati da "
                    "SET Distribuzione: %s. Se servono, richiedili con l'azione "
                    "contatore_letture.recupera_storico.",
                    pod,
                    ABBANDONO_CODA_DOPO_GIORNI,
                    ", ".join(sorted(abbandonati)),
                )

            if len(pulita) > MAX_GIORNI_IN_CODA:
                tenuti = sorted(pulita, reverse=True)[:MAX_GIORNI_IN_CODA]
                scartati = set(pulita) - set(tenuti)
                _LOGGER.warning(
                    "POD %s: coda dei giorni da riprovare oltre %d elementi: scarto i "
                    "più vecchi (%s)",
                    pod,
                    MAX_GIORNI_IN_CODA,
                    ", ".join(sorted(scartati)),
                )
                pulita = {g: pulita[g] for g in tenuti}

            if pulita:
                pulite[pod] = {g: da.isoformat() for g, da in pulita.items()}

        if pulite != self.entry.data.get(CONF_GIORNI_DA_RIPROVARE):
            self.hass.config_entries.async_update_entry(
                self.entry,
                data={**self.entry.data, CONF_GIORNI_DA_RIPROVARE: pulite},
            )

    def _accoda_giorno(self, pod: str, giorno: date) -> None:
        code = self._leggi_code()
        coda = code.setdefault(pod, {})
        chiave = giorno.isoformat()
        if chiave in coda:
            _LOGGER.info(
                "POD %s: giorno %s ancora senza dati da SET Distribuzione, in coda da "
                "%d giorni (max %d)",
                pod,
                chiave,
                (dt_util.now().date() - coda[chiave]).days,
                ABBANDONO_CODA_DOPO_GIORNI,
            )
        else:
            coda[chiave] = dt_util.now().date()
            _LOGGER.info(
                "POD %s: giorno %s senza dati da SET Distribuzione, messo in coda per "
                "riprovare (max %d giorni)",
                pod,
                chiave,
                ABBANDONO_CODA_DOPO_GIORNI,
            )
        self._scrivi_code(code)

    def _rimuovi_dalla_coda(self, pod: str, giorni: list[date]) -> None:
        code = self._leggi_code()
        coda = code.get(pod, {})
        rimossi = [g.isoformat() for g in giorni if g.isoformat() in coda]
        if not rimossi:
            return
        for chiave in rimossi:
            del coda[chiave]
        _LOGGER.info("POD %s: dati ricevuti per %s, rimossi dalla coda", pod, ", ".join(rimossi))
        self._scrivi_code(code)

    async def _giorni_da_chiedere(self, pod: str) -> list[date]:
        """Giorni da chiedere in questo ciclo: quelli in coda più il giorno
        atteso, se non è già nelle statistiche. Una lista vuota non
        avvia un login: la riverifica può comunque usare quello di un altro POD."""
        atteso = dt_util.now().date() - timedelta(days=RITARDO_DATI_GIORNI)
        coda = self._leggi_code().get(pod, {})
        giorni = {date.fromisoformat(g) for g in coda if date.fromisoformat(g) < atteso}

        ultima_disponibile = await async_get_ultima_data_disponibile(self.hass, pod)
        if not ultima_disponibile or ultima_disponibile < atteso:
            giorni.add(atteso)
        return sorted(giorni)

    # ------------------------------------------------------------------
    # Ciclo di polling automatico
    # ------------------------------------------------------------------

    async def _async_update_data(self) -> dict:
        async with self._lock_importazione:
            return await self._async_aggiorna_dati()

    async def _async_aggiorna_dati(self) -> dict:
        if not self._impianti_da_statistiche_letti:
            self._impianti_da_statistiche_letti = True
            self._pod_con_impianto = await self._async_impianti_noti()
        if self._e_ora_di_chiedere():
            richieste = {pod: await self._giorni_da_chiedere(pod) for pod in self.pods}
        else:
            richieste = {pod: [] for pod in self.pods}
        serve_login = any(richieste.values())
        adesso = dt_util.now()
        oggi = adesso.date().isoformat()
        riverifica = (
            serve_login
            and adesso.time() >= self._orario_richiesta
            and self.entry.data.get(CONF_ULTIMA_RIVERIFICA) != oggi
        )
        riferimenti: dict[str, dict[str, str]] = {}
        api = None
        if serve_login:
            api = await self._async_login()
            riferimenti = await self._async_riferimenti(api)
            await self._async_aggiorna_impianti(api, riferimenti)

        precedenti = (self.data or {}).get("by_pod", {})
        by_pod: dict[str, dict] = {}
        for pod in self.pods:
            giorni = richieste[pod]
            dati_pod = dict(precedenti.get(pod) or {
                "ultimo_giorno_importato": None,
                "kwh_ultimo_giorno_importato": None,
                "ultimo_giorno_immesso": None,
                "kwh_ultimo_giorno_immesso": None,
            })

            rif = riferimenti.get(pod)
            if giorni:
                if rif is None:
                    for giorno in giorni:
                        self._accoda_giorno(pod, giorno)
                    raise UpdateFailed(
                        f"Il POD {pod} non risulta più tra le forniture elettriche "
                        "dell'account mySET"
                    )

                ricevuti: dict[date, dict[datetime, float]] = {}
                for giorno in giorni:
                    try:
                        ore = await self._async_scarica_giorno(api, rif, giorno)
                    except SetDistribuzioneApiError as err:
                        # Prima di uscire si salva quello che è arrivato e si
                        # accoda il resto, così nessun giorno va perso.
                        await self._async_salva(pod, ricevuti, giorni)
                        raise UpdateFailed(
                            f"Errore recuperando i consumi SET Distribuzione del {giorno} "
                            f"per il POD {pod}: {err}"
                        ) from err
                    if ore is not None:
                        ricevuti[giorno] = ore

                await self._async_salva(pod, ricevuti, giorni)
                if ricevuti:
                    ultimo = max(ricevuti)
                    _aggiorna_ultimo_giorno(
                        dati_pod, "importato", ultimo, sum(ricevuti[ultimo].values())
                    )
                    if pod in self._pod_con_impianto:
                        immissione = await self._async_importa_immissione(
                            api, rif, sorted(ricevuti)
                        )
                        if immissione is not None:
                            _aggiorna_ultimo_giorno(dati_pod, "immesso", *immissione)

            if riverifica and rif is not None:
                atteso = adesso.date() - timedelta(days=RITARDO_DATI_GIORNI)
                await self._async_riverifica_serie(api, rif, atteso, dati_pod)
                if pod in self._pod_con_impianto:
                    await self._async_riverifica_serie(
                        api, rif, atteso, dati_pod, immissione=True
                    )

            dati_pod["con_impianto"] = pod in self._pod_con_impianto
            ultima_data_disponibile = await async_get_ultima_data_disponibile(self.hass, pod)
            dati_pod["ultima_data_disponibile"] = (
                ultima_data_disponibile.isoformat() if ultima_data_disponibile else None
            )
            by_pod[pod] = dati_pod

        if riverifica:
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_ULTIMA_RIVERIFICA: oggi}
            )
        return {"by_pod": by_pod}

    async def _async_riverifica_serie(
        self, api: SetDistribuzioneApiClient, rif: dict[str, str], atteso: date,
        dati_pod: dict, *, immissione: bool = False,
    ) -> None:
        """Confronta fino a 30 giorni a partire dal primo giorno previsto."""
        pod = rif["pod"]
        grandezza = GRANDEZZA_IMMISSIONE if immissione else GRANDEZZA_PRELIEVO
        tipo = "immissione" if immissione else "energia"
        dal = atteso - timedelta(days=GIORNI_RIVERIFICA - 1)
        installazione = self.entry.data.get(CONF_DATA_INSTALLAZIONE)
        if installazione:
            primo_atteso = date.fromisoformat(installazione) - timedelta(days=RITARDO_DATI_GIORNI)
            dal = max(dal, primo_atteso)
        mesi = dict.fromkeys(giorno.replace(day=1) for giorno in _giorni_nel_periodo(dal, atteso))
        try:
            locali = await leggi_consumi_giornalieri(self.hass, sanitize_statistic_id(pod, tipo), dal)
        except Exception:  # noqa: BLE001 - la riverifica non blocca l'import ordinario
            _LOGGER.warning("Riverifica SET %s: lettura statistiche non riuscita", grandezza, exc_info=True)
            return

        discordanti: dict[date, float] = {}
        for mese in mesi:
            try:
                totali = await api.async_get_giorni_mese(
                    rif["fiscal_code"], rif["profile"], rif["contract_id"], pod, mese, grandezza
                )
            except (SetDistribuzioneApiError, TimeoutError):
                _LOGGER.warning("Riverifica SET %s: totali di %s non disponibili", grandezza, mese)
                continue
            if totali and not any(type(riga.get("estimated")) is bool for riga in totali):
                _LOGGER.warning(
                    "Riverifica SET %s: campo estimated assente o non valido per %s",
                    grandezza, mese,
                )
            for riga in totali:
                numero = riga.get("day")
                totale = riga.get("total")
                if (
                    type(numero) is not int or not 1 <= numero <= 31
                    or type(totale) not in (float, int) or not isfinite(totale)
                    or riga.get("estimated") is not False
                ):
                    continue
                giorno = mese + timedelta(days=numero - 1)
                if giorno.month == mese.month and dal <= giorno <= atteso and (
                    giorno not in locali or round(locali[giorno], 3) != round(totale, 3)
                ):
                    discordanti[giorno] = totale

        corretti: dict[date, dict[datetime, float]] = {}
        for giorno in sorted(discordanti, key=lambda g: (locali.get(g, 0) != 0, g)):
            try:
                ore = await self._async_scarica_giorno(
                    api, rif, giorno, grandezza=grandezza, solo_non_stimate=True
                )
            except (SetDistribuzioneApiError, TimeoutError):
                _LOGGER.warning("Riverifica SET %s: curva del %s non disponibile", grandezza, giorno)
                continue
            if ore and round(sum(ore.values()), 3) == round(discordanti[giorno], 3):
                corretti[giorno] = ore
            else:
                _LOGGER.debug("Riverifica SET %s: curva del %s non confermata", grandezza, giorno)

        if not corretti:
            return
        ore_corrette: dict[datetime, float] = {}
        for ore in corretti.values():
            ore_corrette.update(ore)
        try:
            await async_import_ore(self.hass, pod, ore_corrette, immissione=immissione)
        except Exception:  # noqa: BLE001 - la riverifica non blocca l'import ordinario
            _LOGGER.warning("Riverifica SET %s: salvataggio non riuscito", grandezza, exc_info=True)
            return
        if not immissione:
            self._rimuovi_dalla_coda(pod, sorted(corretti))
        ultimo = max(corretti)
        if ultimo >= max(locali, default=ultimo):
            _aggiorna_ultimo_giorno(
                dati_pod, "immesso" if immissione else "importato",
                ultimo, sum(corretti[ultimo].values()),
            )
        _LOGGER.info(
            "Riverifica SET %s, POD %s: aggiornati %s",
            grandezza, pod, ", ".join(g.isoformat() for g in sorted(corretti)),
        )

    async def _async_salva(
        self, pod: str, ricevuti: dict[date, dict[datetime, float]], richiesti: list[date]
    ) -> None:
        """Importa i giorni ricevuti e aggiorna la coda: escono quelli
        arrivati, entrano i richiesti che non lo sono."""
        ore: dict[datetime, float] = {}
        for ore_giorno in ricevuti.values():
            ore.update(ore_giorno)
        if ore:
            await async_import_ore(self.hass, pod, ore)
        self._rimuovi_dalla_coda(pod, sorted(ricevuti))
        for giorno in richiesti:
            if giorno not in ricevuti:
                self._accoda_giorno(pod, giorno)

    # ------------------------------------------------------------------
    # Recupero storico manuale (azione contatore_letture.recupera_storico)
    # ------------------------------------------------------------------

    async def async_recupera_storico(
        self, data_da: date, data_a: date, pod: str | None = None
    ) -> None:
        """Esegue il recupero senza sovrapporre le scritture al ciclo automatico."""
        async with self._lock_importazione:
            await self._async_recupera_storico(data_da, data_a, pod)

    async def _async_recupera_storico(
        self, data_da: date, data_a: date, pod: str | None,
    ) -> None:
        """Recupera e importa la curva oraria per [data_da, data_a], per
        tutti i POD della entry o solo per 'pod'. Una richiesta per giorno,
        statistiche scritte a blocchi di _GIORNI_PER_BLOCCO_RECUPERO giorni.
        I giorni recuperati escono anche dalla coda del ciclo automatico.

        Solleva HomeAssistantError se al termine non è stato importato
        nessun giorno (stesso contratto degli altri distributori, issue #4).
        """
        if pod is not None and pod not in self.pods:
            raise ServiceValidationError(
                f"Il POD '{pod}' non è configurato su questa istanza. "
                f"POD configurati: {', '.join(self.pods)}"
            )
        pod_da_recuperare = [pod] if pod else list(self.pods)

        if data_da > data_a:
            raise ServiceValidationError(
                f"La data di inizio ({data_da}) è successiva a quella di fine ({data_a})."
            )

        giorni_totali = (data_a - data_da).days + 1
        if giorni_totali > MAX_GIORNI_RECUPERO_STORICO:
            raise ServiceValidationError(
                f"Intervallo di {giorni_totali} giorni troppo ampio per una singola "
                f"richiesta (limite di cortesia: {MAX_GIORNI_RECUPERO_STORICO} giorni, "
                "una richiesta al portale per ogni giorno). Ripeti l'azione su periodi "
                "più corti."
            )

        api = await self._async_login()
        riferimenti = await self._async_riferimenti(api)
        con_impianto = await self._async_aggiorna_impianti(api, riferimenti)
        giorni = _giorni_nel_periodo(data_da, data_a)
        blocchi = [
            giorni[i:i + _GIORNI_PER_BLOCCO_RECUPERO]
            for i in range(0, len(giorni), _GIORNI_PER_BLOCCO_RECUPERO)
        ]

        _LOGGER.info(
            "Recupero storico SET Distribuzione avviato: %s - %s (%d giorni, POD: %s)",
            data_da, data_a, giorni_totali, ", ".join(pod_da_recuperare),
        )

        fallimenti: list[str] = []
        giorni_importati = 0
        dati = dict(self.data or {})
        by_pod = {pod: dict(valori) for pod, valori in dati.get("by_pod", {}).items()}

        for pod_corrente in pod_da_recuperare:
            rif = riferimenti.get(pod_corrente)
            if rif is None:
                fallimenti.append(
                    f"{pod_corrente}: non risulta tra le forniture elettriche dell'account"
                )
                continue

            trovati = 0
            dati_pod = by_pod.setdefault(pod_corrente, {})
            dati_pod["con_impianto"] = pod_corrente in con_impianto
            for blocco in blocchi:
                ricevuti: dict[date, dict[datetime, float]] = {}
                for giorno in blocco:
                    try:
                        ore = await self._async_scarica_giorno(api, rif, giorno)
                    except SetDistribuzioneApiError as err:
                        _LOGGER.warning("POD %s: errore recuperando il %s: %s", pod_corrente, giorno, err)
                        fallimenti.append(f"{pod_corrente}/{giorno}: {err}")
                        continue
                    if ore is not None:
                        ricevuti[giorno] = ore

                if ricevuti:
                    ore_blocco: dict[datetime, float] = {}
                    for ore_giorno in ricevuti.values():
                        ore_blocco.update(ore_giorno)
                    await async_import_ore(self.hass, pod_corrente, ore_blocco)
                    self._rimuovi_dalla_coda(pod_corrente, sorted(ricevuti))
                    ultimo = max(ricevuti)
                    _aggiorna_ultimo_giorno(
                        dati_pod, "importato", ultimo, sum(ricevuti[ultimo].values())
                    )
                    if pod_corrente in con_impianto:
                        immesso = await self._async_importa_immissione(api, rif, sorted(ricevuti))
                        if immesso is not None:
                            _aggiorna_ultimo_giorno(dati_pod, "immesso", *immesso)
                trovati += len(ricevuti)

            giorni_importati += trovati
            _LOGGER.info(
                "POD %s: recupero storico completato, %d giorni trovati nel periodo %s - %s",
                pod_corrente, trovati, data_da, data_a,
            )
            if trovati == 0:
                fallimenti.append(f"{pod_corrente}: nessun giorno disponibile nel periodo richiesto")

        if giorni_importati == 0:
            raise HomeAssistantError(
                f"Nessun dato importato per il periodo {data_da} - {data_a}. "
                + "; ".join(fallimenti)
            )

        # Il recupero scrive solo statistiche e non passa dal giro automatico:
        # senza questo avviso i sensori calcolati dalle statistiche (consumo
        # del mese precedente, del trimestre, dell'anno) restano al valore di
        # prima fino al giro successivo.
        dati["by_pod"] = by_pod
        self.async_set_updated_data(dati)
