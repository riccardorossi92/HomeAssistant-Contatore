# V-Reti — supportato (stesso codice di Edyna)

**V-Reti S.p.A.** (ex Megareti, nata dall'integrazione con Servizi a Rete —
gruppo **AGSM AIM**) — distributore di energia elettrica (e gas) nei
Comuni di **Verona**, **Vicenza** e **Grezzana**. P.IVA `03178060236`
(fonte: registro imprese). **Supportato** da `distributors/vreti.py`, modulo
sottile sulla libreria condivisa `distributors/puf_common/` (la stessa di
[Edyna](edyna-protocol.md)): cambiano solo host e percorso del portale.

Cronologia:

- 14/09/2026: prima cattura HAR — login completo (credenziali, **senza
  2FA**), ma da un account **in attesa di validazione**, quindi senza dati.
- 15-16/12/2026: prova dal vivo con un account validato e un POD elettrico
  di prelievo (vedi [Prova dal vivo](#prova-dal-vivo-15-16122026)): il codice
  di Edyna, puntato sul portale V-Reti, ha percorso l'intera catena e letto un
  mese intero di curve orarie senza modifiche.
- 16/12/2026: rilasciato in v0.19.0 e provato dal contributore in un Home
  Assistant reale, con lo stesso account: a suo dire funziona correttamente.

## Quadro generale

> [!NOTE]
> L'URL da solo bastava già a riconoscere lo stesso **prodotto Terranova**
> ("PUF" / "EPUF" / "EIPPUF", vedi la nota in
> [deval-protocol.md](deval-protocol.md#quadro-generale)) già confermato
> per Edyna e Deval: stessa estensione pagina `.tws`, stesso schema di
> path `/EPUF/<app>/it-IT/<token>/Page/*.tws`, stesso endpoint unico di
> navigazione `Single.tws` passato come `ReturnUrl`. Qui l'app si chiama
> `PUF` (invece di `EPUF` per Deval o `EIPPUF` per Edyna). Il token di
> sessione nel path è assegnato per sessione, non fisso: `Default` nella
> prima segnalazione (pagina di login non ancora avviata), `D1E` nella
> cattura reale — coerente con `DJY`/`dD4` di Deval/Edyna, token opachi
> diversi ad ogni istanza.
>
> Una ricerca web conferma inoltre che lo stesso PUF (stesso schema di
> URL e stesso manuale di registrazione, PDF quasi identico a quello di
> Deval) è usato anche da altri distributori gas non ancora rilevanti per
> questo repository (Apretigas Nord, Reti di Voghera): è un prodotto
> Terranova riusato da diversi distributori locali indipendenti, non solo
> dal gruppo Alperia (Edyna) e da Deval.

Come Edyna, **non è una SPA**: è ASP.NET WebForms, `ScriptResource.axd`/
`WebResource.axd` standard, tutta la navigazione (login, menu, pagine)
passa da `Single.tws` via postback (`__doPostBack`), stato lato server
tenuto insieme da viewstate + token di sessione nel path.

## Login — verificato con cattura reale (14/09/2026)

A differenza di **Deval**, qui il login **non delega** a un sottodominio
di autenticazione esterno e **non è stato osservato alcun 2FA**: è un
singolo `POST` ASP.NET UpdatePanel standard, direttamente verso
`https://snc.v-reti.it/EPUF/PUF/it-IT/<token>/Page/Login.tws?ReturnUrl=...`
(header `X-MicrosoftAjax: Delta=true`, `X-Requested-With: XMLHttpRequest`),
con i campi `ctl00$ctl00$body$body$cLogin$txtUser` /
`ctl00$ctl00$body$body$cLogin$txtPassword` oltre ai soliti
`__VIEWSTATE`/`__EVENTVALIDATION`/`__PREVIOUSPAGE` e
`__EVENTTARGET=ctl00$ctl00$body$body$cLogin$btnLogin`.

La risposta a quel POST include direttamente un `Set-Cookie` per un
cookie di sessione con **nome a forma di GUID** (non un nome cookie
ASP.NET standard tipo `ASP.NET_SessionId`) e valore esadecimale lungo —
niente JWT di handoff come per Deval, niente redirect verso un altro
host: il cookie basta a mantenere la sessione. Il browser prosegue poi
con una `GET` diretta su `Single.tws` (stesso token di sessione nel
path), che restituisce la pagina applicativa.

Quella pagina esegue **un secondo postback automatico** al caricamento
(`__EVENTTARGET=body_ctl00_SecondPostback`, innescato lato client, non
un click utente) verso lo stesso `Single.tws`: è la risposta di questo
secondo postback a contenere il contenuto vero — messaggio di stato
account e menu completo.

> [!NOTE]
> Cattura fatta con l'export HAR di **Safari/WebKit**
> (`creator.name: "WebKit Web Inspector"`), come già capitato per Deval —
> ma qui, a differenza di quel caso, il `Set-Cookie` **è presente** nella
> risposta del login: non è quindi un limite sistematico di Safari, va
> verificato caso per caso.

### Stato dell'account della prima cattura

L'account usato per la cattura è risultato **in attesa di validazione**:
il pannello messaggi post-login mostra testualmente *"L'utenza
utilizzata per l'accesso risulta in attesa di validazione."* — quindi
nessuna sezione Utenze/Letture/Curve è stata raggiunta, non per
mancanza di POD ma perché la registrazione stessa non è ancora stata
approvata dal distributore (coerente con un processo di registrazione
self-service con verifica manuale, come descritto per Deval).

Il menu principale post-login è comunque visibile ed è confermato
identico nella forma a quello di Deval (stesso prodotto, stesso
`__doPostBack` su `Single.tws` per ogni voce): **Utenze**, **Sportello
On-Line Gas** (con sottovoci Richiesta preventivo Nuovo
Allaccio/Modifica Impianto/Rimozione Impianto, Archivio pratiche),
**Modulistica**, **Sportello On-Line Elettrico** (stesse sottovoci del
Gas), **Comunicazioni utenti MT** (dati tecnici su protezioni/continuità,
non consumi), **TICA**. Più un menu profilo separato: **Profilo Utente**,
**Modifica Password**, **Esci**, e una funzione di ricerca "utenti finali
mandanti" (impersonificazione per chi gestisce più utenze per conto
terzi — funzione business, non rilevante qui).

Non essendoci un POD attivo raggiungibile, **Utenze** non è stata
esplorata oltre il click sulla voce di menu: lo è stata con l'account
validato del 15-16/12/2026, vedi sotto.

## Prova dal vivo (15-16/12/2026)

Account validato con un POD elettrico di prelievo, provato con
`scripts/verify_puf_login.py --distributore vreti` (che usa il codice vero
di `puf_common`) e nel browser.

- **Login**: come sopra, nessun 2FA nemmeno su questo secondo account. Il
  modulo di login chiama il campo utente **"Identificativo"**: è il nome
  utente, non l'email. Dopo il login il browser atterra su `Home.tws` (una
  home a widget vuota, senza menu); `Single.tws`, dove va l'integrazione,
  mostra il menu completo.
- **Utenze**: stessa griglia di Edyna, con gli stessi filtri (Servizio
  "Energia Elettrica", Ruolo "Prelievo") e gli stessi id. Le azioni per riga
  visibili senza scorrere sono Dettaglio e Pratiche; **Letture** e **Curve**
  ci sono, più a destra nella tabella (`btnLetture`, `btnCurve`).
- **Curve** (tab "Dati di misura: &lt;POD&gt;"): selettore Anno (2019-2026),
  tabelle mensili per energia attiva e reattive, poi il tab delle curve
  orarie, 25 colonne come Edyna. Novembre 2026: 30 giorni, 1.482,520 kWh,
  uguale al totale della tabella dei mesi (1.482,491 kWh, arrotondamenti).
  Il 16/12 il mese di novembre era completo.
- **Tabella delle curve a volte vuota**: il 15/12 la tabella dei mesi
  rispondeva "Nessun risultato" per il 2025 e il 2026, nel browser come nello
  script, e in pochi secondi (non un timeout); dieci minuti prima, nel
  browser, i dati c'erano. Il giorno dopo il mese è arrivato in 68 secondi.
  Non è chiaro se dipenda dal carico del portale o da un limite sulle
  richieste. Per l'integrazione non serve un rimedio: un mese senza dati non
  sposta l'ultimo giorno importato e viene richiesto di nuovo al giro
  successivo.
- **Letture** (tab "Dati di Lettura"): una lettura al primo di ogni mese, con
  energia attiva e reattiva per fascia F1/F2/F3 e potenza di picco. Sono
  **letture del contatore**, non consumi, e la differenza tra due letture
  (circa 74 kWh in novembre) è circa **un ventesimo** del totale delle curve
  dello stesso mese. Probabile costante di lettura del misuratore (fornitura
  con trasformatori di corrente), non verificata: l'integrazione importa le
  curve, che sono già in kWh e coincidono con la tabella dei mesi.

## Cosa manca

1. Conferma su altri account: un solo POD, una sola fornitura non domestica.
2. Il giorno da 23 ore (cambio d'ora di marzo), non ancora osservato, come
   per Edyna.

## Come contribuire

Se hai una fornitura elettrica V-Reti e qualcosa non torna, prova prima la
catena da terminale con `scripts/verify_puf_login.py --distributore vreti`
(vedi [documentation/scripts.md](../scripts.md)) e allega l'output, che
maschera i POD. Le pagine salvate con `--salva-html` e le catture HAR
contengono dati personali (e una HAR anche le credenziali inviate nel POST):
**non allegarle a una issue pubblica** — vedi
[Aiutare senza scrivere codice](../../CONTRIBUTING.md#aiutare-senza-scrivere-codice-raccolta-dati).
