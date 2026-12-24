# Architettura

```
contatore_letture/
  config_flow.py         # orchestratore: wizard ARERA + step "pcf"/"edistribuzione"/"areti"/"ireti"/"setdistribuzione"/"puf" + reauth + options
  __init__.py             # setup/unload, dispatch per distributore, servizi condivisi
  sensor.py                # dispatch verso il modulo del distributore
  consumo_periodo.py        # sensori consumo mese corrente/mese precedente/trimestre/anno (uguali per tutti i distributori)
  istat_comuni.py           # elenco comuni: fetch live + fallback snapshot
  istat_transform.py         # trasformazione pura lista->albero (usata da istat_comuni.py e scripts/)
  arera_lookup.py              # query live ARERA (comune -> distributore)
  distributors/
    __init__.py               # registry: DISTRIBUTOR_REGISTRY, PIVA_TO_KEY
    duereti.py                 # BASE_URL/DISPLAY_NAME/PIVA Duereti (sottile)
    unareti.py                  # BASE_URL/DISPLAY_NAME/PIVA Unareti (sottile)
    retipiu.py                  # BASE_URL/DISPLAY_NAME/PIVA RetiPiù (sottile)
    revv.py                     # BASE_URL/DISPLAY_NAME/PIVA Reti Valtellina Valchiavenna (sottile)
    edyna.py                    # Portale/DISPLAY_NAME/PIVA Edyna (sottile, su puf_common)
    vreti.py                    # Portale/DISPLAY_NAME/PIVA V-Reti (sottile, su puf_common)
    pcf_common/                   # libreria condivisa Duereti/Unareti/RetiPiù/RE.V.V.
      api.py                       # client requestToken/requestExport/requestResult
      token_cache.py               # token attivo condiviso tra i client (no import da homeassistant)
      token_store.py               # la stessa cache salvata in .storage
      coordinator.py                 # cursore mensile per POD (mese chiuso), retry ticket
      date_utils.py                   # helper di mese puri (no import da homeassistant)
      statistics.py                   # import external statistics + gestione DST
      sensor.py                        # entità diagnostiche (parametrizzate su display_name)
      config_flow_helpers.py            # validazione credenziali/POD condivisa
      const.py                            # costanti di protocollo condivise
    edistribuzione/                # pacchetto a sé, protocollo OAuth2+PKCE+OTP
      auth.py                       # login Salesforce (email/password -> OTP -> token)
      api.py                         # client REST (getSupplies, reading, curve di carico)
      coordinator.py                  # polling multi-POD, coda per POD, recupera_storico
      sensor.py                        # entità diagnostiche per POD (ultima data disponibile, consumo giorno)
      statistics.py                     # import external statistics (curva di carico)
      const.py                           # costanti di protocollo + schedulazione
    areti/                          # pacchetto a sé, sessione a cookie su Salesforce Aura, nessun OTP
      auth.py                       # login Visualforce/JSF -> frontdoor.jsp -> contesto Aura
      api.py                         # client Aura (getConfigurations, getMisurazioni)
      coordinator.py                  # cursore mensile persistito per POD (non coda/ritardo)
      sensor.py                        # entità diagnostiche per POD (ultima data disponibile, consumo mese)
      statistics.py                     # import external statistics (curva di carico a 15 min)
      const.py                           # costanti di protocollo
    ireti/                          # pacchetto a se', REST + Bearer token Keycloak, nessun OTP
      auth.py                       # login password grant diretto (Keycloak)
      api.py                         # client REST (company/consumer/pods/history/measures-loadprofiles)
      coordinator.py                  # finestra scorrevole (no cursore/coda), login rifatto ogni ciclo
      sensor.py                        # entita' diagnostiche per POD (ultima data disponibile, consumo giorno)
      statistics.py                     # import external statistics (curva di carico a 15 min)
      const.py                            # costanti di protocollo
    setdistribuzione/               # pacchetto a se', Azure AD B2C + PKCE, nessun OTP
      auth.py                       # login B2C (authorize -> SelfAsserted -> confirmed -> token)
      api.py                         # client REST (profile/customer, utility/active, consumption)
      coordinator.py                  # coda per POD, un giorno per richiesta, login solo se serve
      sensor.py                        # entita' diagnostiche per POD (ultima data disponibile, consumo giorno)
      statistics.py                     # import external statistics (curva oraria)
      const.py                            # costanti di protocollo
    puf_common/                     # libreria condivisa Edyna/V-Reti: portale Terranova PUF (WebForms), nessun OTP
      auth.py                       # login UpdatePanel (nome utente) -> cookie -> secondo postback
      parse.py                       # funzioni pure sull'HTML: form, griglia Utenze, mesi, curva oraria
      api.py                          # navigazione a postback Utenze -> Curve -> anno -> mese
      coordinator.py                   # una lettura al giorno, mese per mese, senza coda di retry
      sensor.py                         # entita' diagnostiche per POD (ultima data disponibile, consumo giorno)
      statistics.py                      # import external statistics (25 colonne orarie, cambio ora)
      const.py                            # costanti di protocollo + Portale (host e percorso dell'istanza)
```

Ogni distributore (o gruppo di distributori che condividono un
protocollo, come Duereti/Unareti) vive nel proprio pacchetto sotto
`distributors/`, con la stessa forma: `api.py` (client HTTP), `auth.py`
se serve un login separato dalle sole credenziali API,
`coordinator.py` (polling + logica di retry), `sensor.py` (entità
diagnostiche; ognuno aggiunge anche i sensori di `consumo_periodo.py`), `statistics.py` (import delle curve nella Energy
Dashboard), `const.py`. Il resto del pacchetto (`config_flow.py`,
`__init__.py`, `sensor.py` in cima) fa da orchestratore comune, senza
logica specifica di un singolo distributore al suo interno — quella
vive tutta dentro il pacchetto del distributore.

Per i dettagli specifici di ciascun protocollo, vedi
[`pcf-protocol.md`](protocols/pcf-protocol.md) (Duereti/Unareti),
[`edistribuzione-protocol.md`](protocols/edistribuzione-protocol.md),
[`areti-protocol.md`](protocols/areti-protocol.md),
[`ireti-protocol.md`](protocols/ireti-protocol.md) e
[`set-distribuzione-protocol.md`](protocols/set-distribuzione-protocol.md),
[`terranova-puf.md`](protocols/terranova-puf.md) (Edyna/V-Reti),
[`edyna-protocol.md`](protocols/edyna-protocol.md) e
[`v-reti-protocol.md`](protocols/v-reti-protocol.md).

## Prima di usarlo su un'installazione reale

Consigliato: un primo giro di test manuale del wizard end-to-end
(regione → provincia → comune → lookup ARERA → credenziali → POD) prima
di fare affidamento sui servizi `recupera_ticket`/`recupera_storico`.
