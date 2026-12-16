# Script disponibili

Script in `scripts/`, tutti attivamente in uso.

## `scripts/update_istat_snapshot.py`

Rigenera `custom_components/contatore_letture/data/istat_comuni_snapshot.json`
(fallback usato quando il fetch live dei comuni ISTAT non è disponibile a
runtime) dalla stessa sorgente usata dall'integrazione. Lanciato in
automatico dalla GitHub Action `.github/workflows/update-istat-snapshot.yml`
il primo di ogni mese (o a mano da "Actions" su GitHub): apre una PR solo
se lo snapshot è davvero cambiato.

## `scripts/verify_edistribuzione_login.py`

Testa da terminale il login E-Distribuzione reale (email/password → OTP →
recupero POD → curva di carico), senza passare da Home Assistant — molto
più veloce per iterare durante il debug che riconfigurare l'integrazione
ad ogni tentativo. Importa direttamente `auth.py`/`api.py` (che non
dipendono da Home Assistant), bypassando i punti della gerarchia di
pacchetti che lo richiederebbero.

Funzionalità:
- **Login completo**: email/password → OTP → elenco POD → curva di
  carico per un intervallo di date a scelta (utile anche per testare se
  l'endpoint supporta davvero un range o lo tronca).
- **Test del solo refresh**: dopo un login riuscito, salva il
  `refresh_token` in `edistribuzione_refresh_token.txt` (file locale,
  escluso da git — non va mai committato). Al lancio successivo, offre di
  testare solo `async_refresh_access_token` con quel token salvato, senza
  rifare email/password/OTP — il modo pratico per verificare
  periodicamente se il refresh continua a funzionare nel tempo (cosa non
  testabile in un colpo solo come il login).
- **Confronto con la lettura ufficiale**: dopo aver recuperato la curva
  di carico, permette di confrontarne il totale con il delta di due
  letture ufficiali consecutive per lo stesso periodo (`async_get_reading`)
  — è così che è stata confermata l'assunzione "val = kWh per intervallo"
  in `edistribuzione/statistics.py` (vedi `protocols/edistribuzione-protocol.md`).

Non è un test automatico (richiede credenziali reali digitate a mano): per
quello vedi `tests/edistribuzione/`.

## `scripts/raccogli_dati_ireti.py`

Per chi ha una fornitura **Ireti** e vuole aiutare a implementarne il
supporto (non ancora disponibile). Fa login, legge l'anagrafica, estrae
gli endpoint dal bundle JavaScript dell'app e prova quelli di misura,
salvando un report **anonimizzato** (`ireti_report.json`) da allegare a
una issue. Non invia nulla: scrive solo un file locale.

Dettagli e stato della ricerca in
[`ireti-protocol.md`](protocols/ireti-protocol.md).

## `scripts/verify_areti_login.py`

Testa da terminale il login **Areti** (email/password → ticket-exchange
`frontdoor.jsp` → sessione Lightning) e il recupero della curva di
carico a 15 minuti per un mese scelto, implementando da zero il
protocollo documentato in [`areti-protocol.md`](protocols/areti-protocol.md) - non
importa `distributors/areti/` (a differenza di
`verify_edistribuzione_login.py`, che importa `auth.py`/`api.py` reali),
per restare utilizzabile anche per verificare che il protocollo non sia
cambiato lato Areti/Salesforce indipendentemente dal codice
dell'integrazione.

Alla fine salva la risposta completa in `areti_misure_debug.json` (file
locale, escluso da git — contiene POD, codice fiscale e consumi reali,
non va mai condiviso senza ripulirlo prima).

Non è un test automatico (richiede credenziali reali digitate a mano):
utile per iterare più velocemente di quanto permetta la UI di Home
Assistant, e come primo controllo se il login smette di funzionare in
produzione.

## `scripts/verify_areti_sessione.py`

Misura cosa risponde **Areti** quando la sessione non è più valida: il
punto aperto "comportamento a sessione scaduta" di
[`areti-protocol.md`](protocols/areti-protocol.md). L'integrazione non lo
incontra da sola, perché fa un login nuovo a ogni giro; per vederlo bisogna
aspettare.

Fa il login (riusa le funzioni di `verify_areti_login.py`), poi ripete a
intervalli crescenti dal login (di default 1, 2, 5, 10, 15, 30, 45 e 60
minuti, quindi dura un'ora) una chiamata leggera, `getConfigurations` sul
tuo POD. Per ogni prova registra stato HTTP, eventuale redirect, tipo di
contenuto, stato dell'azione Aura, un estratto del corpo e se i cookie
`sid` e del token sono ancora nella sessione. Alla prima prova che non va
rilegge la home (`/s/`) e ripete la chiamata, per capire se basta un token
nuovo o serve un nuovo login, poi si ferma.

```bash
python3 scripts/verify_areti_sessione.py                      # intervalli di default
python3 scripts/verify_areti_sessione.py --intervalli 60      # una sola prova, a 60 minuti
```

Ogni chiamata può rinnovare la scadenza per inattività del server: con un
solo intervallo lungo si misura la durata di una sessione davvero inattiva.

Scrive `areti_sessione_report.json` (file locale, escluso da git). Non
contiene password, token, valori dei cookie, email né codice POD, ma
contiene estratti di risposte del portale: controllalo prima di
condividerlo. Richiede `requests` e, come lo script di login, credenziali
reali digitate a mano.

## `scripts/controlla_catena_areti.py`

Controlla che il portale **Areti** si verifichi con gli intermedi TLS
incorporati nell'integrazione. Il server manda solo il proprio certificato,
quindi quando Areti lo rinnova sotto un intermedio diverso le letture si
fermano finché non esce una versione nuova (issue #38): vedi "Gotcha TLS" in
[`areti-protocol.md`](protocols/areti-protocol.md).

Usa gli stessi moduli dell'integrazione (`build_ssl_context` e il recupero
verificato di `certificati.py`), caricati senza Home Assistant. Non serve
nessun account: è solo una connessione TLS al portale.

```bash
pip install aiohttp cryptography certifi
python3 scripts/controlla_catena_areti.py
```

Scrive un rapporto in Markdown e esce con:

- **0**: il portale si verifica con gli intermedi incorporati;
- **3**: manca un intermedio. Il rapporto dice se il recupero automatico
  riesce, quale intermedio includere (nome, impronta SHA-256 e PEM) e se le
  letture sono ferme;
- **2**: un altro problema (rete, portale non raggiungibile, certificato
  scaduto o per un altro nome), che non dipende dalla catena;
- **1**: errore dello script stesso (un'eccezione non gestita, per esempio
  dipendenze mancanti): è il codice di Python, e non apre nessuna issue.

Lo lancia ogni giorno il workflow
[`areti-certificato.yml`](../.github/workflows/areti-certificato.yml): con
esito 3 apre una issue con l'etichetta `areti-certificato` (una sola alla
volta) e, quando l'esito torna 0, la chiude da sola. Il risultato vale solo da
un ambiente senza intercettazione del TLS: dietro un antivirus con scansione
HTTPS o un proxy lo script vede il loro certificato e non quello di Areti.

## `scripts/verify_setdistribuzione_login.py`

Testa da terminale il login **SET Distribuzione** (Azure AD B2C), l'elenco
delle forniture elettriche dell'account e le ore di un giorno a scelta
(predefinito: ieri). Come `verify_edistribuzione_login.py` importa
`auth.py`/`api.py` reali dell'integrazione, quindi verifica il codice che
gira in Home Assistant.

L'output è fatto per essere incollato in una issue: POD e contratto
compaiono mascherati, codice fiscale e nomi mai. Utile anche per misurare
a che ora viene pubblicato il giorno precedente (vedi
[`set-distribuzione-protocol.md`](protocols/set-distribuzione-protocol.md)).

Richiede solo `aiohttp` (`pip install aiohttp`).

## `scripts/verify_puf_login.py`

Testa da terminale un portale **Terranova PUF** (`--distributore edyna` o
`--distributore vreti`): login, griglia Utenze, POD elettrici di prelievo e
la curva oraria di un mese (`--mese AAAA-MM`, predefinito: il mese scorso).
Importa `auth.py`/`api.py`/`parse.py` reali di `distributors/puf_common/`, e
legge host e percorso del portale dal modulo sottile del distributore, quindi
verifica il codice che gira in Home Assistant. Il portale è lento: un mese
può chiedere più di un minuto.

L'output è fatto per essere incollato in una issue: i POD compaiono
mascherati. Con `--salva-html CARTELLA` salva anche le pagine attraversate,
utili per capire dove si ferma la catena: contengono POD, nome e indirizzo,
quindi **non vanno pubblicate**.

Richiede `aiohttp` e `beautifulsoup4` (`pip install aiohttp beautifulsoup4`).
