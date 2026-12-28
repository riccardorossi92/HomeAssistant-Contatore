# E-Distribuzione — protocollo (reverse engineering)

__Tutte le informazioni sotto sono state ottenute analizzando il traffico
dell'app E-Distribuzione reale (cattura HAR) e con test diretti contro le
API in produzione, non da documentazione ufficiale (che non esiste
pubblicamente per questo flusso).__<br>
__Usa queste informazioni responsabilmente.__

Il codice che implementa questo protocollo è in
`custom_components/contatore_letture/distributors/edistribuzione/`
(`auth.py` per il login, `api.py` per le chiamate dati).

## Foreword

Il backend è **Salesforce Experience Cloud** (login/OTP: OAuth2+PKCE via
Aura framework + scraping di pagine Visualforce) più un layer REST separato
su **MuleSoft/CloudHub** per i dati di misura (POD, letture, curva di
carico). Sono due sistemi diversi con convenzioni diverse (header, formati
di errore), collegati solo dal token OAuth ottenuto dal primo e usato come
Bearer sul secondo.

## Base URL e endpoint

```
SF_BASE = https://private.e-distribuzione.it/PortaleClienti

OAUTH_AUTHORIZE_URL = {SF_BASE}/services/oauth2/authorize
OAUTH_TOKEN_URL     = {SF_BASE}/services/oauth2/token
OAUTH_USERINFO_URL  = {SF_BASE}/services/oauth2/userinfo
AURA_ENDPOINT       = {SF_BASE}/s/sfsites/aura
LOGINFLOW_URL       = {SF_BASE}/loginflow/loginFlow.apexp

REDIRECT_URI = eneldist://redirect   (custom scheme dell'app mobile, mai
                                       seguito realmente: intercettiamo il
                                       code prima che ci si arrivi)

Backend dati (MuleSoft): xs-misura-p.de-c1.eu1.cloudhub.io/xs/misure/*
```

### Host alternativo senza antibot

La stessa org Salesforce risponde anche su `edistribuzione.my.site.com`, il
dominio canonico che Salesforce assegna alla community: stessi path, stesso
client OAuth, stesso login. `private.e-distribuzione.it` è invece dietro
Imperva (Incapsula), che da ottobre 2026 risponde ai client non-browser con
la pagina antibot (403 "Incapsula incident ID" o 200 "Pardon Our
Interruption") sia sull'authorize sia sul token endpoint (issue #8).

`auth.py` prova sempre prima il dominio personalizzato e, se riconosce la
pagina antibot, ripete login o refresh sull'host diretto, riscrivendo su di
esso anche gli URL che il server genera (Location, frontdoor, redirect JS,
action dei form) — altrimenti si tornerebbe sul dominio bloccato al primo
redirect. Il backend MuleSoft non è coinvolto.

Dal 13/10/2026 l'host diretto non serve più per il login: `loginUser` vi
risponde `KO: Errore Tecnico` (azione in stato SUCCESS, in pochi ms) mentre
il sito ufficiale, da browser, accetta di nuovo il login (HAR dell'app
dello stesso giorno). Il login automatico resta quindi bloccato su
entrambi gli host; lo sostituisce l'accesso dal browser (sotto).

## Accesso dal browser (dalla v0.10.0)

Il browser dell'utente supera il controllo di Imperva (esegue lo script e
ottiene il cookie `reese84`, come la webview dell'app nel HAR del
13/10/2026), il client dell'integrazione no. L'integrazione quindi non fa
il login: genera il link e riceve i token.

1. L'utente accede sul sito ufficiale da `{LOGIN_PAGE_URL}` (email,
   password, OTP) fino all'area clienti.
2. Nella stessa finestra apre `GET {OAUTH_AUTHORIZE_URL}` con
   `response_type=token` (flusso OAuth "user-agent", niente PKCE),
   `display=touch`, stesso `client_id`/`redirect_uri`/`scope` dell'app e
   uno `state` casuale. Senza `prompt=login`: il browser già collegato
   prosegue con quell'account e arriva subito al redirect.

   Servono due passaggi (scoperto da fabioscarparo, v0.8.3 e v0.8.4 del suo
   repository): con un browser non collegato l'authorize rimanda al login
   di `edistribuzione.my.site.com`, che risponde "Errore Tecnico"; e la
   pagina di login del dominio personalizzato con lo `startURL`
   dell'authorize, dopo l'OTP, finisce sulla home del portale ignorando lo
   `startURL`.
3. Il portale rimanda a
   `eneldist://redirect#access_token=…&refresh_token=…&instance_url=…&state=…`.
   Non con un redirect HTTP: l'authorize risponde 302 verso
   `RemoteAccessAuthorizationPage.apexp`, che risponde 200 con uno script
   (`handleRedirect('eneldist://…')`, `window.location.replace(…)`,
   `window.location.href = …`, l'indirizzo ripetuto tre volte tra apici;
   HAR di Safari del 24/11/2026). Un browser desktop non sa aprirlo:
   l'utente copia il testo della scheda Response di quella richiesta, o la
   riga di Chrome in Console (`Failed to launch 'eneldist://redirect#…'
   because the scheme does not have a registered handler.`), e lo incolla
   nel wizard.
4. `auth.token_da_redirect_browser` estrae l'indirizzo dal testo, controlla
   lo `state` e la presenza di `access_token` e `refresh_token`. I valori
   si decodificano con `unquote`, non come form: un `+` nel token è un più
   letterale.

Nessuna richiesta di token parte da Home Assistant: nel HAR del 13/10
anche lo scambio `code → token` dell'app nativa su
`private.e-distribuzione.it` riceveva la pagina di Imperva. Il refresh
successivo va su `edistribuzione.my.salesforce.com` (vedi Refresh). Nel
reauth il link non forza un nuovo login, quindi prima di salvare i token il
config flow controlla con `getSupplies` che l'account veda almeno uno dei
POD della configurazione.

Stesso approccio di maurobraggio/HomeAssistant-EDistribuzione e
fabioscarparo/HomeAssistant-EDistribuzione (v0.8.0), 13/10/2026.

### Client OAuth (novembre 2026)

L'app aggiornata (iOS 1.5.4, Android 1.5.8; `checkVersion` le impone con
`ForceUpdate: true`) usa un client nuovo, `OAUTH_CLIENT_ID` in `const.py`.
Verificato il 24/11/2026: HAR dell'app (login, scambio `code → token` su
`private.e-distribuzione.it` riuscito, `userinfo`, `getSupplies`) e accesso
dal browser con `response_type=token`, che restituisce `access_token` e
`refresh_token` senza la pagina "Consenti" mostrata dal client precedente
(issue #12). Lo scope restituito è `id api web refresh_token openid`.

Un `refresh_token` vale solo con il client che lo ha emesso: le entry
salvano il client in `client_id_oauth` e quelle create prima, che non ce
l'hanno, si rinnovano con `OAUTH_CLIENT_ID_PRECEDENTE` finché
E-Distribuzione lo accetta. Al primo nuovo accesso passano al client nuovo.

Nella stessa versione il portale carica `PED_RecaptchaBridge`
(reCAPTCHA Enterprise, legato a `PED_OtpSecurityConfig`): il 24/11 nessuna
richiesta del login lo inviava ancora (`loginUser` e i passi dell'OTP con
gli stessi parametri di prima). Al browser non cambia nulla; per un ritorno
al login automatico con password sarebbe un ostacolo in più.

## Flusso di login (email + password + OTP)

### 1. `GET {OAUTH_AUTHORIZE_URL}` (con PKCE)

Genera `code_verifier`/`code_challenge` (S256) e uno `state` casuale,
richiede la pagina di login.

> [!WARNING]
> **Loop di redirect infinito.** La catena di redirect da questo endpoint
> passa per un parametro `startURL` che contiene un URL annidato già
> percent-encoded. Lasciare che aiohttp segua i redirect da solo
> (`allow_redirects=True`) può entrare in un loop infinito
> (`TooManyRedirects`), a seconda di come la libreria ri-codifica l'URL già
> codificato ad ogni hop. **Fix**: seguire i redirect a mano con
> `encoded=True` sull'URL del prossimo hop (vedi
> `_get_following_redirects` in `auth.py`).

La pagina di login finale (Salesforce Experience Cloud / Aura) contiene un
blob JSON incorporato **percent-encoded nel path** di uno script di
bootstrap, non in una variabile JS in chiaro:

```
<script src="/PortaleClienti/s/sfsites/l/%7B%22mode%22%3A%22PROD%22
  %2C%22fwuid%22%3A%22<fwuid>%22%2C%22loaded%22%3A%7B%22APPLICATION%40
  markup%3A%2F%2Fsiteforce%3AloginApp2%22%3A%22<versione>%22%7D%7D/app.js">
```

Da qui si estraggono due valori necessari al passo successivo:
- `fwuid`: identificativo di build del framework Aura;
- `loaded`: mappa `{"APPLICATION@markup://siteforce:loginApp2": "<versione>"}`.

> [!WARNING]
> **`loaded` non può essere `{}` vuoto.** Se `aura.context` viene inviato
> con `loaded` vuoto invece del valore reale sopra, il server risponde con
> un generico `AuraClientInputException` ("Unexpected request input"),
> senza indicare la vera causa.

### 2. `POST {AURA_ENDPOINT}?r=2&other.PED_Login.loginUser=1`

Corpo (`application/x-www-form-urlencoded`):

```
message      = {"actions":[{"id":"1;a","descriptor":
                "apex://PED_LoginController/ACTION$loginUser",
                "callingDescriptor":"markup://c:PED_Login","params":
                {"username":"<email>","password":"<password>",
                "startUrl":"<vedi sotto>"}}]}
aura.context = {"mode":"PROD","fwuid":"<fwuid>","app":"siteforce:loginApp2",
                "loaded":<loaded>,"dn":[],"globals":{},"uad":true}
aura.pageURI = <path+query della pagina di login su cui si è atterrati>
aura.token   = null            (letterale, stringa "null" - vedi sotto)
```

Header aggiuntivi necessari: `X-SFDC-Page-Scope-Id` (UUID generato
client-side, mai fornito dal server — un client headless deve generarne
uno proprio), `Origin`, `Referer` (pagina di login), `Content-Type`
esplicito.

> [!WARNING]
> **`startUrl` deve contenere il token `source=...`.** Il valore corretto
> non è un path nudo (`/PortaleClienti/setup/secur/RemoteAccessAuthorizationPage.apexp`)
> ma il valore decodificato del parametro `startURL` della pagina su cui
> si è atterrati al passo 1 — contiene un token generato dal server al
> primo hop che il server pretende di riavere indietro per validare che
> il login appartenga allo stesso flusso di autorizzazione. Senza,
> stesso `AuraClientInputException` generico di cui sopra.

> [!NOTE]
> **`aura.token` è la stringa letterale `"null"`.** Non un token vero: il
> client invia proprio il testo `null`, e il server lo accetta per questa
> azione specifica (non c'è ancora una sessione autenticata da proteggere
> via CSRF a questo punto del flusso). Due ipotesi precedenti — un valore
> nel body HTML, poi un valore in un cookie `__Host-ERIC_PROD*` — erano
> entrambe sbagliate: quel cookie non compare mai in una sessione fresca.

> [!NOTE]
> La pagina di login carica anche una **reCAPTCHA invisibile** di Google.
> Non richiede gestione: una richiesta `loginUser` reale riuscita non
> include alcun parametro reCAPTCHA, quindi il server non la valida per
> questa azione specifica.

Risposta di successo: `{"actions":[{"state":"SUCCESS","returnValue":
"OK:https://.../secur/frontdoor.jsp?..."}]}`.

### 3. `GET <frontdoor.jsp da returnValue>`

Stabilisce il cookie di sessione `sid`. La risposta **non è il form
OTP**: è una pagina-ponte che fa un redirect **JavaScript**
(`window.location.replace(...)`), non un redirect HTTP — un browser lo
segue automaticamente, un client headless no.

> [!WARNING]
> **Il vero form OTP è dietro un redirect JS, non nella risposta di
> frontdoor.jsp.** Va estratto l'URL dentro `window.location.replace(...)`
> (assoluto e già correttamente percent-encoded, nessun problema di
> doppia codifica qui) e seguito con una GET esplicita.

### 4. `GET <url estratto dal redirect JS>` → form OTP (Visualforce)

Pagina Visualforce classica con campi hidden `com.salesforce.visualforce.ViewState`
/`ViewStateVersion`/`ViewStateMAC`/`ViewStateCSRF`, il campo `OTP_Input`, e
un campo doppio per `Richiedi_nuovo_OTP`.

> [!WARNING]
> **Due campi con lo stesso nome parziale.** `Richiedi_nuovo_OTP` compare
> come una checkbox visibile (`element___input____Richiedi_nuovo_OTP`) E
> come un campo nascosto che la specchia via `onclick` JS
> (`element___hidden____Richiedi_nuovo_OTP`) — è **quest'ultimo** che va
> sottomesso. Un'estrazione generica trova per prima la checkbox (appare
> prima nell'HTML): il server interpreta la sottomissione come
> un'ennesima richiesta di reinvio invece che una convalida del codice.

### 5. `POST {LOGINFLOW_URL}` (trigger invio OTP)

> [!NOTE]
> L'URL effettivo viene estratto dal `<form action="...">` della pagina
> (di norma senza query string): `{LOGINFLOW_URL}` è solo il fallback
> usato se quell'estrazione fallisse, mai osservato in una cattura reale.

> [!NOTE]
> **Il codice OTP non parte da solo al caricamento della pagina.** Serve
> un primo submit del bottone (`nextAjax`), **senza** codice, per farlo
> davvero inviare via email/SMS. La risposta contiene testualmente
> "Abbiamo inviato un codice a 5 cifre al tuo indirizzo email" e include
> `ViewState`/CSRF **freschi**, da usare per il submit successivo (sembra
> ruotare ad ogni submit del form).

### 6. `POST {LOGINFLOW_URL}` (submit OTP)

Stessi campi del passo 5 più `OTP_Input` col codice e
`Richiedi_nuovo_OTP` (hidden) a `false`. Risposta di successo: un meta
tag `<meta name="Location" content="...">` con l'URL successivo
(percent-encoded), che porta infine a `eneldist://redirect?code=...&state=...`
— mai seguito realmente, il `code` (e `state`, per la validazione CSRF)
vengono estratti direttamente dal testo della risposta.

### 7. `POST {OAUTH_TOKEN_URL}` (scambio code → token)

`grant_type=authorization_code` con `code`, `code_verifier` (PKCE),
`client_id`, `redirect_uri`. Risposta: `access_token`/`refresh_token`
standard OAuth2.

### Refresh

`POST {OAUTH_TOKEN_URL}` con `grant_type=refresh_token`. Nessun OTP
coinvolto — il percorso normale per ogni avvio/rinnovo. Salesforce non
restituisce sempre un nuovo `refresh_token` (va gestita la rotazione solo
quando presente, non assunta ad ogni chiamata).

`invalid_grant` (token scaduto o revocato) solleva
`EdistribuzioneTokenNonValido`, che il coordinator trasforma in
`ConfigEntryAuthFailed`: Home Assistant avvia il reauth, che propone
l'accesso dal browser. Antibot e `app_blocked` invece restano
`UpdateFailed` e si riprova al ciclo successivo, perché un nuovo accesso
non li risolverebbe.

Eccezione: le voci ancora sul client OAuth precedente
(`OAUTH_CLIENT_ID_PRECEDENTE`, create prima della 0.17.2). Se il token
endpoint rifiuta il client (`invalid_client_id`, `invalid_client`:
`EdistribuzioneClientNonValido`) o risponde `app_blocked`, il coordinator
chiede un nuovo accesso (`ConfigEntryAuthFailed`): il reauth usa il client
nuovo e lo salva nella voce. Con il client attuale `invalid_client` resta
`UpdateFailed` (un nuovo accesso userebbe lo stesso client: serve una
versione aggiornata dell'integrazione) e `app_blocked` si riprova come
sopra.

## API dati (MuleSoft)

Header comuni: `Authorization: Bearer <access_token>`, `Method_User: <nome
metodo>` (varia per endpoint).

- **`POST /xs/misure/getSupplies`**: elenco POD dell'account. Richiede un
  corpo JSON vero (`json={}`), non solo il `Content-Type` dichiarato senza
  corpo — altrimenti risponde `500` generico ("Generic Error") invece di
  un errore di validazione chiaro. Con solo `Content-Type` mancante del
  tutto, risponde `415 Unsupported Media Type`.
- **`GET /xs/misure/reading`**: letture ufficiali cumulative per fascia
  (`publishedSlots`, magnitude `EA`/`ER`, `slotId` T1-T6) + picchi di
  potenza (`publishedPowerPeaks`, magnitude `POT`). Le fasce non attive
  sul contratto hanno `"value": null` (chiave presente, valore nullo — un
  `.get("value", 0)` non lo intercetta, serve gestirlo esplicitamente).
- **`GET /xs/misure/querydailyloadprofile`**: curva di carico. Accetta
  `rangeDateFrom`/`rangeDateTo` **davvero come intervallo**, non solo
  ripetendo lo stesso giorno due volte — confermato funzionante fino a
  181 giorni (~6 mesi) in un'unica risposta, cambio ora legale di marzo
  incluso e gestito correttamente lato server (vedi sotto). Un `404` su
  questo endpoint per una data recente è probabile significhi "dato non
  ancora pubblicato", non un errore — trattato dal client come
  equivalente a una risposta vuota, non come eccezione fatale.

> [!NOTE]
> **`recupera_storico` sfrutta questo intervallo vero**: una sola
> richiesta per l'intero periodo, non un ciclo giorno per giorno. I limiti
> sono quelli delle Condizioni Generali dei servizi E-Distribuzione
> (servizio "Curve di carico" dell'app): curva consultabile "per il periodo
> scelto (max 18 mesi; 6 mesi per volta)". L'integrazione accetta quindi al
> massimo 6 mesi per richiesta (`MAX_MESI_PER_RICHIESTA`) e una data di
> inizio non anteriore a 18 mesi fa (`MAX_MESI_STORICO`); il range più
> lungo testato (181 giorni) ha funzionato in un'unica risposta. Scegliendo il dispositivo di un singolo POD invece del
> dispositivo "Account" nel selettore dell'azione, il recupero si limita
> a quel solo POD.

### Struttura della risposta di `querydailyloadprofile`

```json
{
  "data": [
    {
      "readings": {
        "energyType": "A1",
        "sampleDate": "20260801",
        "sampleValues": [{"id": "1", "val": "0.359"}, "...", {"id": "96", "val": "0.020"}]
      },
      "sampleFrequency": 15,
      "timeType": "CONS",
      "initialSample": "2026-07-31T22:00:00.000+00:00"
    }
  ]
}
```

- Un elemento per giorno richiesto, 96 campioni da 15 minuti ciascuno.
- `initialSample` è il timestamp **UTC assoluto e completo** del campione
  `id=1`: il timestamp di ogni campione si ottiene sommando
  `(id-1) * sampleFrequency` minuti — nessuna interpretazione di flag per
  il cambio ora richiesta (a differenza del CSV Duereti/Unareti, vedi
  `pcf-protocol.md`). Verificato che il server sposta correttamente
  l'offset di `initialSample` nel giorno esatto del cambio ora legale di
  marzo, senza bisogno di logica dedicata lato client.
- **Confermato con dati reali** (21/08/2026): `val` è energia in kWh per
  intervallo, non potenza media in kW. Verificato confrontando il totale
  della curva per un mese intero con il delta di due letture ufficiali
  consecutive: 134.925 kWh in entrambi i casi, combacianti fino alla
  terza cifra decimale.
- `timeType` osservato: sempre `"CONS"`. Confermato su impianto reale con
  fotovoltaico (ottobre 2026, issue #13) che anche per POD con impianto di
  produzione (`HasPlant: true` sul POD di scambio e `MeteringPointType: M2` sul
  POD di produzione) l'endpoint restituisce sempre `"CONS"`. L'unica discriminante
  tra prelievo e immissione/produzione è `energyType`, che riflette la grandezza
  richiesta (`"A1"` per energia attiva prelevata, `"A2"` per energia attiva immessa/prodotta).

### Immissione e produzione (A2)

Confermato da un impianto fotovoltaico in scambio sul posto con due POD
(issue #13). `magnitude` accetta `A1` (energia prelevata) e `A2` (energia
immessa); `energyType` nella risposta riporta la grandezza richiesta.

| POD | `getSupplies` | `A1` | `A2` |
|---|---|---|---|
| scambio (`MeteringPointType: "M1"`) | `HasPlant: true` | prelievo da rete | immissione in rete |
| produzione (`"M2"`, `POD_Scambio` rimanda al POD di scambio) | `HasPlant` assente | solo lo standby notturno dell'inverter (~0,05 kWh/giorno) | produzione solare |

L'integrazione importa `A1` in `<pod>_energia` e `A2` in `<pod>_immissione`
per tutti i POD, senza distinguere il POD di produzione dal prefisso. `A2` si
chiede solo se `HasPlant` non è `false` (cioè `true` o assente), così chi non
ha impianto non fa richieste in più; `getSupplies` si rilegge una volta al
giorno e non viene salvato nella config entry, perché contiene codice
fiscale e indirizzo. Il prelievo (`A1`) decide la coda dei giorni da
riprovare: l'immissione non la tocca, e un errore su `A2` è solo un warning.
Se `energyType` non coincide con la grandezza richiesta la curva viene
scartata, per non scrivere un consumo nella serie dell'immissione se il
server ignorasse il parametro.

## Caricamento manuale del CSV (dalla v0.9.0)

Alternativa al login automatico, bloccato dall'antibot da ottobre 2026
(issue #11): l'utente esporta la curva dal portale, pagina
[Curve di carico](https://private.e-distribuzione.it/PortaleClienti/s/curvedicarico),
e la carica dalle opzioni di una config entry in modalità `manuale`
(`data["modalita"] == "manuale"`, solo `pods`, nessun token). Parser in
`distributors/edistribuzione/csv_curve.py`, entry in `manuale.py`.

Formato, da un export reale di agosto 2026 (`ExportData_agosto.csv`):

```
Giorno;00:00-00:15;00:15-00:30;...;23:45-00:00
"01/08/2026";"0,359";"0,358";...;"0,02";
```

- separatore `;`, valori tra virgolette con la virgola decimale, data
  GG/MM/AAAA, `;` finale su ogni riga, fine riga LF, nessun BOM;
- 96 colonne di quarti d'ora in ora italiana; il POD non è nel file;
- valori in **kWh per quarto d'ora**: il 01/08/2026 coincide con la
  risposta API dello stesso giorno (0,359 il primo valore, 0,020
  l'ultimo), già verificata contro le letture ufficiali; totale di agosto
  347,271 kWh;
- il portale esporta un mese per file, negli ultimi 18 mesi, fino a ieri
  (il giorno in corso compare con le celle vuote). Il parser non ha limiti
  sul numero di giorni.

I dati vanno nella stessa statistica del download automatico
(`async_import_ore` in `statistics.py`): un periodo ricaricato sovrascrive
quello precedente.

**Giorni del cambio ora**, verificati su export reali di marzo 2026 e
ottobre 2025. Le colonne sono sempre l'ora dell'orologio:
- **23 ore** (29/03/2026): una riga, con `"0"` nelle colonne 02:00-03:00
  che quel giorno non esistono. Vengono ignorate.
- **25 ore** (26/10/2025): **due righe con la stessa data**. La prima ha i
  valori 00:00-03:00 in ora legale e poi zeri; la seconda zeri fino alle
  02:00 e poi i valori 02:00-24:00 in ora solare. Si prendono 12 quarti
  d'ora dalla prima e 88 dalla seconda: 100 in tutto, nessuna ora persa.

Su marzo 2026 (743 ore, 5,537 kWh), ottobre 2025 (745 ore, 36,563 kWh) e
agosto 2026 (744 ore, 347,271 kWh) il totale importato coincide con la
somma dei valori del file.

## Limitazioni note / domande ancora aperte

- **Ritardo di pubblicazione dati**: non documentato ufficialmente.
  Osservazioni reali (21/08/2026): alle 00:01-01:00 il giorno
  immediatamente precedente non è ancora disponibile (`404`), quello di 2
  giorni prima sì; alle 18:00 dello stesso giorno il giorno precedente
  risulta invece già disponibile. Coerente con un ritardo di un giorno
  (stesso comportamento noto di Duereti/Unareti), ma su un numero di
  osservazioni molto minore. Il coordinator usa una coda di retry che
  rende il meccanismo robusto indipendentemente dal ritardo reale.
  L'orario della richiesta giornaliera è scelto a caso per installazione
  tra le 13:00 e le 17:00 (`orario_casuale()` in `const.py`), così le
  installazioni non interrogano il portale tutte insieme. Il dato del giorno
  prima è stato visto disponibile poco dopo le 12:00 e non poco prima
  (issue #45, un solo utente, 27-28/12/2026). Un orario impostato a mano
  dalle opzioni vince su quello casuale.
- **Refresh token nel tempo**: un primo test a poche ore di distanza dal
  login originale ha confermato che funziona e che il token non ruota ad
  ogni uso. Non ancora testato su settimane/mesi.
- Tutto il parsing HTML/regex sopra resta **best-effort**: se Enel cambia
  qualcosa lato loro (già successo più volte durante lo sviluppo — vedi
  la cronologia dei commit di `auth.py`), è probabile che si rompa di
  nuovo. `scripts/verify_edistribuzione_login.py` è lo strumento più
  rapido per verificare se il login funziona ancora, senza passare da
  Home Assistant.
