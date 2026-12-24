# Sviluppo e test

Serve Python 3.13+ (`pytest-homeassistant-custom-component` tira dentro
Home Assistant, che non supporta più il 3.12). La CI gira su 3.13 e 3.14.

```bash
pip install -r requirements_test.txt
pip install -r requirements_test.txt -c "$(python -c 'import homeassistant, pathlib; print(pathlib.Path(homeassistant.__file__).parent / "package_constraints.txt")')"
pytest
```

Il secondo `pip install` riporta le dipendenze alle versioni che usa Home
Assistant: pip non legge da solo il suo file di vincoli, e senza i test possono
rompersi per pacchetti più nuovi che l'integrazione nemmeno usa.

Lint (stessa config della CI, `pyproject.toml`):

```bash
ruff check .
```

## Layout

```
tests/
  conftest.py                        # abilita l'integrazione custom (fixture hass)
  test_config_flow.py                # wizard ARERA + ramo PCF + ramo E-Distribuzione + opzioni + reauth
  test_arera_lookup.py               # parsing dell'HTML ARERA + errori di rete
  test_init_services.py              # helper delle azioni (_trova_coordinator, _risolvi_...)
  test_consumo_periodo.py            # sensori consumo mese/trimestre/anno (recorder simulato)
  recorder_reale/                    # recorder vero in memoria: lettura per giorno e sensori end-to-end
    conftest.py                        # fa partire recorder_mock prima di hass
  pcf_common/                        # Duereti / Unareti
    conftest.py                        # harness: FakePcfApi, make_pcf_coordinator, pcf_io
    test_api.py                         # non richiede HA
    test_api_errori.py                  # non richiede HA
    test_coordinator_dates.py           # funzioni di data isolate
    test_coordinator_coda.py            # coda giorni da riprovare (end-to-end sul coordinator)
    test_coordinator_fuso.py            # il "giorno atteso" segue il fuso di HA
    test_statistics.py                  # aggregazione oraria + cambio ora (DST)
  edistribuzione/
    conftest.py                        # harness: make_edist_coordinator
    test_auth.py                        # non richiede HA
    test_api.py                         # non richiede HA
    test_coordinator_coda.py            # coda per-POD
  ireti/
    conftest.py                        # harness: make_ireti_coordinator
    test_auth.py                        # non richiede HA
    test_api.py                         # non richiede HA
    test_statistics.py                  # aggregazione oraria (funzioni pure)
    test_coordinator.py                 # ciclo automatico, ripiego podType, recupera_storico
    test_coordinator_coda.py            # coda per-POD (stesso meccanismo di edistribuzione)
  setdistribuzione/
    dati_reali.py                       # risposte reali della cattura del 13/10/2026, anonimizzate
    test_auth.py                        # non richiede HA
    test_api.py                         # non richiede HA
    test_statistics.py                  # ore -> bucket UTC, giorni di cambio ora
    test_coordinator.py                 # giorni da chiedere, coda, recupera_storico
  puf_common/
    dati_reali.py                       # markup reale della cattura Edyna del 05/11/2026, anonimizzato
    test_parse.py                       # form, griglia Utenze, mesi, curva oraria (funzioni pure)
    test_auth.py                        # login a postback su sessione finta
    test_api.py                         # catena Utenze -> Curve -> mese su portale finto
    test_statistics.py                  # 25 colonne -> bucket UTC, giorni di cambio ora
    test_coordinator.py                 # quando chiedere, quali mesi, recupera_storico
    test_registro.py                    # P.IVA -> Edyna/V-Reti, URL dei due portali
```

## Test senza Home Assistant installato

`pcf_common/api.py`, `edistribuzione/auth.py`/`api.py`,
`ireti/auth.py`/`api.py` e `setdistribuzione/auth.py`/`api.py` non importano `homeassistant.*` (solo `aiohttp`
+ libreria standard). I relativi test li caricano direttamente, quindi
girano anche senza il pacchetto HA:

```bash
pytest tests/pcf_common/test_api.py tests/pcf_common/test_api_errori.py \
       tests/edistribuzione/test_auth.py tests/edistribuzione/test_api.py \
       tests/ireti/test_auth.py tests/ireti/test_api.py \
       tests/setdistribuzione/test_auth.py tests/setdistribuzione/test_api.py
```

Tutto il resto richiede `pytest-homeassistant-custom-component`.

Vedi anche [`scripts.md`](scripts.md) per gli strumenti da terminale che
non sono test automatici (richiedono credenziali reali digitate a mano)
ma servono allo stesso scopo di verifica.
