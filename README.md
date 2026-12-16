# HomeAssistant-Contatore

Unofficial meta-integration for Italian electricity distributor meter data in Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://hacs.xyz)
[![Validate](https://github.com/riccardorossi92/HomeAssistant-Contatore/actions/workflows/validate.yml/badge.svg)](https://github.com/riccardorossi92/HomeAssistant-Contatore/actions/workflows/validate.yml)

> **Disclaimer:** This is an unofficial integration and is not affiliated with or endorsed by ARERA, Duereti, Unareti, RetiPiù, Reti Valtellina Valchiavenna, E-Distribuzione, Areti, Ireti, SET Distribuzione, Edyna, V-Reti, or any other distributor in any way.

Integrazione per Home Assistant che, dato il tuo comune, individua
automaticamente il distributore elettrico competente (interrogando
[ARERA](https://www.arera.it/area-operatori/ricerca-operatori) in tempo
reale) e configura di conseguenza l'importazione delle curve di consumo dei
tuoi POD come statistiche esterne, visibili anche nella Energy Dashboard.

Invece di dover sapere in anticipo quale distributore ti serve,
`contatore_letture` lo scopre per te durante la configurazione.

## Distributori supportati

| Distributore | Autenticazione | Azioni | Punti aperti |
|---|---|---|---|
| Duereti | Client ID + Secret ID | `recupera_storico`, `recupera_ticket` | |
| Unareti | Client ID + Secret ID | `recupera_storico`, `recupera_ticket` | |
| RetiPiù | Client ID + Secret ID | `recupera_storico`, `recupera_ticket` | Non ancora provato con credenziali reali (stesso protocollo di Duereti e Unareti) |
| Reti Valtellina Valchiavenna | Client ID + Secret ID | `recupera_storico`, `recupera_ticket` | Non ancora provato con credenziali reali (stesso protocollo di Duereti e Unareti) |
| E-Distribuzione | Accesso dal browser, oppure solo POD (caricamento manuale del CSV) | `recupera_storico` (solo configurazioni automatiche) | |
| Areti | Email + password | `recupera_storico` | |
| Ireti | Username + password | `recupera_storico` | Giorno da 25 ore (25/10/2026) da ricontrollare; POD di produzione non supportati |
| SET Distribuzione | Email + password | `recupera_storico` | |
| Edyna | Nome utente + password | `recupera_storico` | Giorno da 23 ore (cambio d'ora di marzo 2027) non ancora osservato; POD di produzione e immissione non supportati |
| V-Reti | Nome utente ("Identificativo") + password | `recupera_storico` | Stesso codice di Edyna, provato da terminale su un mese reale ma non ancora in Home Assistant; la tabella delle curve del portale a volte resta vuota per ore |

Per i comuni serviti da un distributore non ancora supportato, il wizard di
configurazione permette comunque di selezionarlo manualmente se sai che è
uno di quelli supportati, o si ferma con un messaggio chiaro altrimenti.

### Cercasi contributori

> [!TIP]
> Per questi distributori manca un solo ingrediente: un account con un
> **POD già associato**. Chi mantiene il progetto non ne ha uno per
> nessuno di questi, quindi da solo non può andare oltre — **se hai una
> fornitura attiva con uno di questi distributori, sei tu il pezzo
> mancante.**

<details>
<summary><b>Deval</b> (Valle d'Aosta) — login con 2FA verificato, da confermare Letture/Curve</summary>

Login completo verificato con una cattura reale (credenziali + 2FA via
app authenticator, sempre obbligatorio — un vincolo che nessun altro
distributore già supportato ha), ma da un account senza POD associato:
manca ancora la conferma delle sezioni Letture/Curve, che il manuale
pubblico del portale PUF descrive come letture mensili e curve orarie
per POD. Esiste anche un'app mobile con un backend JSON separato: registrazione
e accesso verificati (senza password né 2FA), ma da un account vuoto, quindi
ancora nessun dato di consumo visto. Stesso tipo di portale ASP.NET WebForms di Edyna e V-Reti (già supportati) (probabilmente
stesso vendor, Terranova). Se hai una fornitura Deval con un'utenza
registrata sul PUF puoi aiutare — vedi
[documentation/protocols/deval-protocol.md](documentation/protocols/deval-protocol.md).

</details>

<details>
<summary><b>DEA</b> (Osimo/Recanati, Ortona, Sanremo, Bresciano — Distribuzione Elettrica Adriatica) — login ok, nessun POD associato</summary>

Quarta istanza dello stesso prodotto Terranova PUF di Edyna, Deval e
V-Reti (Edyna e V-Reti già supportati), con registrazione self-service online. Login verificato con una
cattura reale (senza 2FA, identico a V-Reti) da un account attivo ma
senza utenze associate: la pagina Utenze ha le colonne Letture e Curve
per ogni POD, ma resta da vedere cosa restituiscono. Se hai una fornitura DEA con il POD visibile in "Utenze"
puoi aiutare — vedi
[documentation/protocols/dea-protocol.md](documentation/protocols/dea-protocol.md).

</details>

<details>
<summary><b>AcegasApsAmga</b> (Trieste / Padova / Gorizia, gruppo Hera) — endpoint individuati ma mai provati</summary>

Login (Azure AD B2C) e anagrafica verificati, endpoint energia
individuati nel bundle dell'app ma mai provati — la cattura disponibile
è di un account "prospect" senza alcun contratto associato. Se hai una
fornitura AcegasApsAmga con un POD/PDR attivo puoi aiutare — vedi
[documentation/protocols/acegasapsamga-protocol.md](documentation/protocols/acegasapsamga-protocol.md).

</details>

<details>
<summary><b>Inrete Distribuzione</b> (Emilia-Romagna e Toscana, gruppo Hera) — portale BT self-service individuato, da verificare con un account reale</summary>

Per gli utenti in bassa tensione (il caso residenziale tipico) il
distributore offre un portale self-service dedicato ("Portale Hera 105",
Azure AD B2C, registrazione "Iscrizione Immediata" con nome, codice
fiscale, email, POD e documento d'identità) — login pubblico verificato,
ma nessun account ancora registrato, quindi non sappiamo se espone
davvero dati di misura. Se hai una fornitura Inrete BT puoi aiutare —
vedi
[documentation/protocols/inrete-protocol.md](documentation/protocols/inrete-protocol.md).

</details>

## Come funziona il rilevamento del distributore

1. Selezioni regione → provincia → comune (elenco ISTAT, aggiornato
   automaticamente ad ogni configurazione, con una copia di riserva
   inclusa nell'integrazione nel caso il download non sia disponibile).
2. L'integrazione interroga live la pagina di
   [ricerca operatori ARERA](https://www.arera.it/area-operatori/ricerca-operatori)
   per quel comune, filtrando sui distributori elettrici.
3. In base alla Partita IVA dell'operatore restituito, il wizard prosegue
   con lo step corretto.

## Prerequisiti

I distributori supportati usano meccanismi di autenticazione diversi tra
loro — nessuno è "il caso normale" rispetto agli altri, sono semplicemente
protocolli distinti imposti da ciascun distributore. Espandi la sezione
del tuo distributore per i dettagli.

<details>
<summary><b>Duereti / Unareti / RetiPiù / Reti Valtellina Valchiavenna (Client ID + Secret ID)</b></summary>

Le API PCF non sono pubbliche in modo libero: vanno abilitate manualmente
dal distributore, che poi invia via email le credenziali (`client_id` e
`secret_id`) da usare in questa integrazione.

1. Accedi al **Portale Clienti Finali (PCF)** del tuo distributore:
   - Duereti: [areaclienti.duereti.it](https://areaclienti.duereti.it/ClientiDueRetiWeb)
   - Unareti: [areaclienti.unareti.it](https://areaclienti.unareti.it/ClientiWeb)
   - RetiPiù: [areaclienti.retipiu.it](https://areaclienti.retipiu.it/ClientiRPiuWeb)
   - Reti Valtellina Valchiavenna: [areaclienti.valtellinarevv.it](https://areaclienti.valtellinarevv.it/ClientiRvvWeb)
2. Assicurati di avere **almeno un'identificazione validata** dal
   backoffice del distributore sul tuo profilo: senza questo passaggio la
   richiesta di abilitazione API non compare nemmeno.
3. Vai nella sezione **"Area POD/PDR: Interruzioni, Misure e servizi"** e
   cerca l'opzione per richiedere l'abilitazione all'uso delle API.
4. Invia la richiesta e attendi l'accettazione.
5. Una volta approvata, riceverai via email **Client ID** e **Secret ID**
   (sono comunque visibili anche nella stessa pagina del portale da cui hai
   fatto la richiesta).
6. Prendi nota anche di:
   - il/i **codice/i POD o PDR** che vuoi monitorare;
   - il **dato fiscale** associato a ciascun POD/PDR (codice fiscale o
     partita IVA a seconda dell'intestatario — richiesto ad ogni chiamata
     insieme al POD).

Questo processo è interamente gestito dal distributore: l'integrazione non
può velocizzarlo né bypassarlo.

</details>

<details>
<summary><b>E-Distribuzione (accesso dal browser o caricamento manuale del CSV)</b></summary>

Dopo aver scelto il comune, il wizard chiede la modalità.

**Scaricamento automatico, accesso dal browser**
1. Da un computer, apri il primo link mostrato nel wizard, il sito di
   E-Distribuzione, e accedi con l'account dei tuoi POD, codice OTP
   compreso, fino all'area clienti. Se il browser è già collegato con un
   altro account, esci prima; se è già collegato con quello giusto, passa
   al punto 2. Non farlo da un telefono con l'app E-Distribuzione
   installata: l'app aprirebbe l'indirizzo finale.
2. Nella stessa finestra, **prima** di aprire il secondo link, apri gli
   strumenti per sviluppatori (**F12**, o **⌥⌘I** su Mac), vai nella
   scheda **Network** (Rete) e spunta **Preserve log** (Mantieni log). Poi
   apri il link di autorizzazione. Se compare una pagina con **Consenti**,
   premilo (di solito non compare). La pagina resta bianca o mostra un
   errore e la barra degli indirizzi non cambia: è normale, l'indirizzo
   finale è pensato per l'app e non compare lì.
3. Ora serve l'**indirizzo finale**, che si trova solo negli strumenti per
   sviluppatori. **Non** è il link di autorizzazione che hai appena aperto
   e **non** è l'indirizzo nella barra del browser: è un testo molto lungo
   che inizia con `eneldist://redirect`. Il portale non lo manda con un
   redirect HTTP ma con uno script dentro la pagina: nella scheda
   **Network** clicca la richiesta **RemoteAccessAuthorizationPage.apexp**
   (stato 200; se hai premuto Consenti, la richiesta **AuthorizationPage**
   con metodo POST), apri la scheda **Response** (Risposta) e copia tutto
   il testo. L'integrazione ci trova da sola l'indirizzo. In alternativa,
   nella scheda **Console** può comparire una riga rossa `Failed to launch
   'eneldist://redirect…'`: copiala intera. Se il testo copiato non
   contiene `eneldist://redirect`, non è quello giusto. Se gli strumenti
   per sviluppatori si aprono solo dopo, la richiesta di solito non c'è
   più: riapri il link di autorizzazione con la scheda Network già aperta.
   Se il browser chiede di aprire un'app, annulla: l'indirizzo va
   copiato, non aperto.
4. Incollalo nel wizard e scegli i POD.

Servono due link perché il portale arriva all'indirizzo finale solo con un
browser già collegato: aprendo direttamente il link di autorizzazione,
dopo l'OTP si finisce sulla home dell'area clienti.

La password non passa da Home Assistant, che riceve solo i token e li
rinnova da solo. Il link di autorizzazione vale solo per la configurazione
che lo ha mostrato. Se l'accesso scade (per esempio dopo un cambio
password), Home Assistant chiede di accedere di nuovo da **Impostazioni →
Dispositivi e servizi**, sempre dal browser, mantenendo POD, opzioni e
storico: non serve rimuovere l'integrazione.

**Caricamento manuale curve**: inserisci il codice POD (lo trovi in
bolletta). Non servono credenziali.

Per importare i dati:
1. accedi al sito E-Distribuzione e apri la pagina
   [Curve di carico](https://private.e-distribuzione.it/PortaleClienti/s/curvedicarico);
2. scegli il mese (uno per file, negli ultimi 18 mesi, fino a ieri) ed
   esporta il file CSV;
3. in Home Assistant apri **Impostazioni → Dispositivi e servizi →
   Contatore Letture**, premi **Configura** sulla voce del POD e carica il
   file. Per più mesi ripeti con un file alla volta.

Ripeti dal punto 1 quando vuoi aggiornare i dati: i giorni già importati
vengono sovrascritti, senza doppioni.

Lo **scaricamento automatico con password e OTP** non compare nel wizard
finché E-Distribuzione blocca il login automatico. Le configurazioni
automatiche create prima continuano a funzionare finché il rinnovo del loro
accesso riesce; quando scade, si riaccede dal browser.

</details>

<details>
<summary><b>Areti (email + password)</b></summary>

Nessuna richiesta di abilitazione preventiva e **nessun OTP**: usa le
stesse credenziali dell'[area riservata Areti](https://areariservataclienti.areti.it/portaleareti/s/).
A differenza di E-Distribuzione, non esiste (per quanto verificato) un
endpoint che elenchi tutti i POD dell'account: il wizard ti chiede di
inserirli a mano, uno alla volta, e li verifica subito.

</details>

<details>
<summary><b>Ireti (username + password)</b></summary>

Nessuna richiesta di abilitazione preventiva e **nessun OTP**: usa le
stesse credenziali del [portale SmartPOD](https://smartpod.ireti.it/).
Come E-Distribuzione (non come Areti), i POD si scoprono automaticamente
dall'account: se ce n'è più di uno potrai selezionarne uno o più.
**Serve almeno un POD già associato sul portale** (SmartPOD → "Aggiungi
POD"): se il tuo account non ne ha ancora nessuno, il wizard te lo dice
chiaramente invece di procedere a vuoto.

</details>

<details>
<summary><b>SET Distribuzione (email + password)</b></summary>

Nessuna richiesta di abilitazione preventiva e **nessun OTP**: usa le
stesse credenziali dell'[area riservata mySET](https://myset.setdistribuzione.it/).
Come Ireti, i POD si scoprono automaticamente dall'account (solo le
forniture elettriche): se ce n'è più di uno potrai selezionarne uno o più.
Un account mySET registrato ma senza forniture associate viene segnalato
dal wizard invece di procedere a vuoto.

</details>

<details>
<summary><b>Edyna (nome utente + password)</b></summary>

Nessuna richiesta di abilitazione preventiva e **nessun OTP**: servono le
credenziali del [portale Edyna](https://portaledistributore.edyna.net/),
con il **nome utente** (non l'indirizzo email) e la password. I POD si
scoprono automaticamente dall'account (solo le forniture elettriche di
prelievo): se ce n'è più di uno potrai selezionarne uno o più. Un account
registrato ma senza forniture associate viene segnalato dal wizard invece
di procedere a vuoto.

> [!WARNING]
> Il portale Edyna non ha un'API: l'integrazione lo naviga come un browser
> (login, Utenze, Curve, mese) e legge le tabelle della pagina. Login e
> formato dei dati sono verificati su catture reali e l'integrazione è stata
> provata in un Home Assistant reale. Il portale è molto
> lento (alcune richieste superano i 100 secondi e la prima risposta delle
> curve è vuota, quindi si ripete): il primo import parte in background e
> può richiedere alcuni minuti. Se la configurazione o il primo import falliscono, apri una issue con il log
> (livello debug per `custom_components.contatore_letture`): il messaggio
> d'errore indica a quale passo ci si è fermati.

</details>

<details>
<summary><b>V-Reti (nome utente + password)</b></summary>

Nessuna richiesta di abilitazione preventiva e **nessun OTP**: servono le
credenziali del [Portale Utente V-Reti](https://snc.v-reti.it/), con
l'**Identificativo** (è il nome utente, non l'indirizzo email) e la
password. **Serve almeno un POD già associato al tuo account e validato dal
distributore**: finché l'utenza è in attesa di validazione non compare tra
le Utenze, e il wizard lo segnala invece di procedere a vuoto. I POD si
scoprono automaticamente dall'account (solo le forniture elettriche di
prelievo): se ce n'è più di uno potrai selezionarne uno o più.

> [!WARNING]
> V-Reti usa lo stesso portale di Edyna (Terranova PUF) e l'integrazione
> lo legge con lo stesso codice. È stato provato da terminale su un
> account reale (login, Utenze e un mese intero di curve, con lo stesso
> totale mostrato dal portale), ma **non ancora in un Home Assistant
> reale**. Anche questo portale è lento (fino a un minuto per un mese di
> curve) e a volte risponde per ore con la tabella dei mesi vuota:
> l'integrazione non avanza e riprova al giro successivo. Se la
> configurazione o il primo import falliscono, apri una issue con il log
> (livello debug per `custom_components.contatore_letture`).

</details>

## Installazione

### Tramite HACS

1. In HACS cerca **Contatore Letture**
2. Scarica l'integrazione e riavvia Home Assistant

Per provare una versione non ancora rilasciata (per esempio una correzione
che ti è stata annunciata in una issue), aggiungi questo repository come
repository personalizzato: HACS → menu (⋮) → **Repository personalizzate**,
URL di questo repository, categoria **Integrazione**.

### Manuale

1. Copia la cartella `custom_components/contatore_letture` nella cartella
   `custom_components` della tua configurazione Home Assistant
2. Riavvia Home Assistant

## Configurazione

1. **Impostazioni → Dispositivi e Servizi → Aggiungi integrazione**, cerca
   **Contatore Letture**
2. Seleziona regione, provincia e comune della fornitura
3. Il distributore viene individuato automaticamente (o selezionato a mano
   se necessario), e ti viene mostrato cosa ti servirà per proseguire
4. Inserisci le credenziali del tuo distributore (vedi
   [Prerequisiti](#prerequisiti) sopra)

Dopo la configurazione puoi cambiare i POD monitorati in qualsiasi momento
da **Configura** sull'integrazione (Opzioni). Cosa trovi dipende dal
distributore:

| Distributore | Aggiungere/rimuovere POD | Orario della richiesta giornaliera |
| --- | :---: | :---: |
| Duereti, Unareti, RetiPiù, Reti Valtellina Valchiavenna, Areti | sì | no (importano a mese chiuso, vedi sotto) |
| E-Distribuzione | sì | sì |
| Ireti, SET Distribuzione, Edyna, V-Reti | no | no (vedi sotto) |

Per **Ireti**, **SET Distribuzione**, **Edyna** e **V-Reti** le opzioni non hanno ancora nessuna
voce: per cambiare i POD monitorati rimuovi l'integrazione e configurala
di nuovo.

## Cosa fa una volta configurata

I dati importati sono visibili come **external statistics**
(`contatore_letture:<pod>_energia`) in **Impostazioni → Sistema →
Statistiche** e utilizzabili nella Energy Dashboard, per tutti i
distributori supportati.

Ogni distributore pubblica i dati a modo suo, e l'integrazione si adatta:

| Distributore | Cosa pubblica | Quando li richiede |
|---|---|---|
| Duereti, Unareti, RetiPiù, Reti Valtellina Valchiavenna | Un mese solare chiuso alla volta | Una volta al giorno, la sera, a un orario scelto a caso tra le 18:00 e le 22:00 al momento della configurazione (diverso per ogni installazione; il dato del giorno prima esce nel pomeriggio) |
| Areti | Un mese solare chiuso alla volta, completato qualche giorno alla volta | Una volta al giorno |
| E-Distribuzione | Il giorno precedente | Ogni giorno, a un orario scelto a caso tra le 16:00 e le 20:00 al momento della configurazione (diverso per ogni installazione, modificabile dalle opzioni) |
| Ireti | Una curva a 15 minuti | Una volta al giorno, senza un orario fisso |
| Edyna | Un mese per volta, un giorno per riga (da un giorno di ritardo; 11 giorni nella cattura del 05/11/2026, poi recuperati) | Dopo un orario scelto a caso tra le 06:00 e le 22:00 al momento della configurazione (diverso per ogni installazione, non modificabile dalle opzioni): una richiesta al giorno, poi un tentativo ogni ora finché manca solo il giorno precedente |
| V-Reti | Un mese per volta, un giorno per riga (ritardo di pubblicazione non ancora osservato) | Come Edyna |
| SET Distribuzione | Il giorno precedente, con il dettaglio orario (e i quarti d'ora) | Ogni sera, a un orario scelto a caso tra le 18:00 e le 22:00 al momento della configurazione (diverso per ogni installazione, non modificabile dalle opzioni) |

**Mese solare chiuso** (Duereti, Unareti, RetiPiù, Reti Valtellina
Valchiavenna e Areti):

- Per Duereti e Unareti è un cambio imposto dai distributori a settembre
  2026: prima si poteva chiedere il singolo giorno. RetiPiù e Reti
  Valtellina Valchiavenna usano lo stesso codice, quindi lo stesso modello.
- L'integrazione tiene, per ogni POD, il **mese che sta aspettando**: una
  volta al giorno controlla se è disponibile. Se sì lo importa e passa al
  successivo, se no riprova al giro dopo, senza mai abbandonare un mese in
  attesa.
- Se un mese arriva ancora senza l'ultimo giorno, viene richiesto di nuovo
  il giorno dopo.
- **Areti** completa i mesi chiusi qualche giorno alla volta: si passa al
  mese successivo solo quando quello in attesa è arrivato completo. Fino ad
  allora la parte disponibile viene importata e riaggiornata ogni giorno.
- Un POD nuovo parte dal mese corrente.

**Giorno per giorno, con coda** (E-Distribuzione, Ireti e SET
Distribuzione): un giorno non ancora pubblicato finisce in una coda e viene
riprovato nei giorni successivi, così non si creano buchi.

- **E-Distribuzione**: un orario impostato a mano dalle opzioni sostituisce
  quello casuale.
- **Ireti** pubblica una curva a 15 minuti (non oraria come gli altri).
  Non sappiamo ancora a che ora pubblica i dati, quindi a ogni giro si
  prova invece di aspettare un orario preciso. L'API accetta un intervallo
  di date qualsiasi in una sola chiamata: se c'è arretrato, un solo giro
  può recuperare più giorni insieme.
- **SET Distribuzione**: solo al primo avvio la richiesta parte subito, per
  verificare login e POD. Se ieri è già importato e non ci sono arretrati,
  il portale non viene contattato. Il primo ciclo serale che accede al
  portale confronta anche i totali giornalieri degli ultimi 30 giorni
  (prelievo e, se presente, immissione). Riscarica solo le curve dei giorni
  mancanti o discordanti con un totale SET non stimato e le salva se sono
  complete, non stimate e coerenti con quel totale. Nelle nuove installazioni
  il controllo parte dal giorno precedente alla configurazione: per lo
  storico anteriore si usa `recupera_storico`. Un problema nella sola
  riverifica viene segnalato nei log senza invalidare l'import ordinario.

**Edyna** e **V-Reti** (stesso portale) non hanno una coda di giorni da
riprovare: il portale mostra un mese per volta e il ritardo di
pubblicazione non è fisso: su Edyna, nella cattura del 05/11/2026,
l'ultimo giorno disponibile aveva 11 giorni di ritardo, poi recuperati
(dal 07/11 si vede il giorno prima); su V-Reti non è ancora stato
osservato. Dopo la prima richiesta
del giorno, se manca soltanto il giorno precedente l'integrazione
ritenta ogni ora, fino a mezzanotte; con un arretrato più
grande resta una richiesta al giorno. A ogni richiesta l'integrazione rilegge il mese dell'ultimo dato
importato, ripartendo da una settimana prima, fino al mese in corso, e
importa tutto quello che c'è di nuovo: un buco si chiude da solo appena il
portale lo riempie. Al primo avvio legge gli ultimi due mesi; se si è
rimasti indietro di più mesi ne recupera tre per volta, un giro orario
dopo l'altro. Un giorno con celle vuote o a zero in tutte le ore (non
ancora pubblicato) non viene importato.

**Storico pregresso**: per tutti i distributori non viene recuperato
automaticamente. Si richiede con l'azione `recupera_storico` (vedi
[Azioni](#azioni) sotto).

Le entità sono raggruppate in un dispositivo "Account" più uno per ogni
POD. Quelle di stato sono diagnostiche; i consumi stanno nelle statistiche,
e per averli anche come entità (card, template, automazioni) ogni POD ha
i [sensori di consumo del periodo](#sensori-di-consumo-del-periodo).
Espandi la sezione del tuo distributore per il dettaglio.

### Sensori di consumo del periodo

Per ogni POD, di tutti i distributori, alcuni sensori in kWh sommano i consumi
già importati:

| Entità | Cosa mostra | Distributori |
|---|---|---|
| Consumo mese corrente | Dal 1° del mese in corso | E-Distribuzione, Ireti, SET Distribuzione, Edyna, V-Reti |
| Consumo mese precedente | L'intero mese di calendario prima di quello in corso | Tutti |
| Consumo trimestre corrente | Dal 1° del trimestre solare in corso (gen-mar, apr-giu, lug-set, ott-dic) | Tutti |
| Consumo anno corrente | Dal 1° gennaio | Tutti |

Sono normali sensori (`device_class: energy`), quindi si possono usare in
qualunque card, template o automazione, ad esempio in una card bolletta.
Gli attributi `dal`, `al` e `dati_fino_al` dicono quale periodo copre il
sensore e fino a quale giorno ci sono dati.

- Si aggiornano a ogni giro dell'integrazione, quando arrivano dati nuovi, e
  a mezzanotte, quando un nuovo mese, trimestre o anno riparte da zero.
- Il totale è **fino all'ultimo giorno importato**, non fino a oggi: ogni
  distributore pubblica con il suo ritardo (vedi la tabella sopra).
- Il totale somma **solo i giorni importati** in Home Assistant. Lo storico
  precedente alla configurazione non si scarica da solo, quindi subito dopo
  l'installazione mese precedente, trimestre e anno possono essere parziali:
  per completarli usa l'azione `recupera_storico`. `dati_fino_al` indica
  l'ultimo giorno con dati, ma non segnala i giorni mancanti prima.
- Per lo stesso motivo, su E-Distribuzione il totale del mese precedente può
  essere più basso della somma delle fasce F1-F3, che arrivano dal totale
  mensile del portale e coprono tutto il mese.
- Sono `unknown` finché il periodo non ha nemmeno un giorno importato, per
  non far passare per zero un dato che manca. Succede per il mese precedente
  nei primi giorni del mese, prima che il distributore pubblichi.
- **Duereti, Unareti, RetiPiù, Reti Valtellina Valchiavenna e Areti**
  pubblicano a mese chiuso: il mese in corso non ha mai dati, quindi per loro
  il mese corrente non esiste. Il dato per la bolletta è il mese precedente,
  mentre trimestre e anno sono completi fino all'ultimo mese chiuso.
- Non hanno `state_class`, volutamente: nella Energy Dashboard continua a
  servire la statistica `contatore_letture:<pod>_energia`, altrimenti lo
  stesso consumo verrebbe contato due volte.
- Le entità "Consumo ..." contano solo il prelievo (`<pod>_energia`).
- **E-Distribuzione e SET Distribuzione**: per l'energia immessa in rete
  (`<pod>_immissione`) ci sono altre cinque entità con le stesse regole:
  Immissione mese corrente, Immissione mese precedente, Immissione trimestre
  corrente, Immissione anno corrente e Immissione trimestre precedente
  (l'ultimo trimestre solare chiuso). Si creano solo sui POD con impianto,
  appena l'integrazione lo legge: sugli altri POD non compaiono. Per
  E-Distribuzione il dato è `HasPlant`; SET non ha un campo equivalente, quindi
  un POD ha un impianto se il portale riporta almeno un mese di immissione
  misurato nell'anno in corso o in quello precedente.
- **Solo E-Distribuzione, per chi usa le fasce**: sei entità in più con i kWh del
  **mese precedente per fascia**, dal dato ufficiale del contatore: Consumo F1,
  F2, F3 mese precedente e Immissione F1, F2, F3 mese precedente (T1, T2, T3 del
  portale; le due di immissione solo sui POD con impianto). Il dato esce il 1° del
  mese: fino ad allora sono `unknown`, e a ogni cambio mese (a mezzanotte) si
  azzerano. L'attributo `mese` dice a quale mese si riferiscono.
  Le entità di totale (consumo e immissione) restano quelle di prima.

<details>
<summary><b>Entità esposte — Duereti / Unareti / RetiPiù / Reti Valtellina Valchiavenna</b></summary>

| Entità | Dispositivo | Cosa mostra |
|---|---|---|
| Ultimo import | Account | Fine del periodo dell'ultimo import riuscito |
| Attesa file (minuti) | Account | Da quanto si attende il file; `0` se non c'è una richiesta in corso |
| POD configurati | Account | Quanti e quali POD in questa istanza |
| Ultima data disponibile | POD | Ultimo giorno per cui esistono dati importati |
| Consumo ultimo periodo | POD | kWh totali dell'ultimo mese importato |

*Attesa file* è utile per un'automazione di allerta: se resta alto per ore,
qualcosa si è inceppato. POD e dato fiscale vengono verificati subito in
configurazione: se il distributore non li riconosce, il form non permette
di salvare.

</details>

<details>
<summary><b>Entità esposte — E-Distribuzione</b></summary>

| Entità | Dispositivo | Cosa mostra |
|---|---|---|
| POD configurati | Account | Quanti e quali POD in questa istanza |
| Ultima data disponibile | POD | Ultimo giorno per cui esistono dati importati |
| Consumo ultimo giorno importato | POD | kWh dell'ultimo giorno importato |
| Immissione ultimo giorno importato | POD | kWh immessi nell'ultimo giorno ricevuto (solo POD con impianto); l'attributo `giorno` indica a che giorno si riferiscono |

</details>

<details>
<summary><b>Entità esposte — Areti</b></summary>

| Entità | Dispositivo | Cosa mostra |
|---|---|---|
| POD configurati | Account | Quanti e quali POD in questa istanza |
| Ultima data disponibile | POD | Ultimo giorno per cui esistono dati importati |
| Consumo ultimo mese importato | POD | kWh totali dell'ultimo mese importato (con negli attributi il mese e il prossimo mese in attesa) |

Stessa struttura di E-Distribuzione (stesso numero di entità: un
dispositivo "Account" più due per POD) — cambia solo che qui il consumo
è per mese, non per giorno, coerente con come Areti pubblica i dati.

</details>

<details>
<summary><b>Entità esposte — Ireti</b></summary>

| Entità | Dispositivo | Cosa mostra |
|---|---|---|
| POD configurati | Account | Quanti e quali POD in questa istanza |
| Ultima data disponibile | POD | Ultimo giorno per cui esistono dati importati |
| Consumo ultimo giorno importato | POD | kWh dell'ultimo giorno effettivamente ricevuto |

Stessa struttura di E-Distribuzione (stesso numero di entità, stessa
logica a coda) — cambia solo la sorgente dei dati: curva a 15 minuti
invece di giornaliera (vedi [Cosa fa una volta configurata](#cosa-fa-una-volta-configurata)).

</details>

<details>
<summary><b>Entità esposte — Edyna e V-Reti</b></summary>

| Entità | Dispositivo | Cosa mostra |
|---|---|---|
| POD configurati | Account | Quanti e quali POD in questa istanza |
| Ultima data disponibile | POD | Ultimo giorno per cui esistono dati importati |
| Consumo ultimo giorno importato | POD | kWh dell'ultimo giorno ricevuto nell'ultima richiesta |

Stessa struttura di SET Distribuzione, Ireti ed E-Distribuzione.

</details>

<details>
<summary><b>Entità esposte — SET Distribuzione</b></summary>

| Entità | Dispositivo | Cosa mostra |
|---|---|---|
| POD configurati | Account | Quanti e quali POD in questa istanza |
| Ultima data disponibile | POD | Ultimo giorno per cui esistono dati importati |
| Consumo ultimo giorno importato | POD | kWh dell'ultimo giorno effettivamente ricevuto |
| Immissione ultimo giorno importato | POD (solo con impianto) | kWh immessi in rete nell'ultimo giorno ricevuto |

Stessa struttura di Ireti ed E-Distribuzione. Sui POD con impianto ogni giorno
costa due richieste al portale (prelievo e immissione), anche in
`recupera_storico`.

</details>

## Azioni

**`contatore_letture.recupera_storico`** — richiede un periodo passato e lo
importa, con un'unica richiesta per l'intero periodo. Il campo
"Configurazione / POD" è un selettore di dispositivo popolato
dinamicamente: la scelta più comoda è farla dall'interfaccia
(**Strumenti per sviluppatori → Azioni**), dove compare come un menu a
tendina con i nomi reali. Le API accettano al massimo 6 mesi per
richiesta; per periodi più lunghi ripeti l'azione su intervalli
consecutivi.

```yaml
action: contatore_letture.recupera_storico
data:
  device_id: <scegli dall'interfaccia, vedi sopra>
  data_da: "2026-02-01"
  data_a: "2026-07-31"
```

Per le sfumature specifiche di ciascun distributore (limite di 6 mesi
documentato o auto-imposto, targeting per singolo POD) vedi
[`documentation/`](documentation/). Per Areti, che non ha una vera API a
intervallo di date, l'intervallo scelto viene convertito nei mesi solari
che attraversa e per ciascuno si importa il mese intero. Per Ireti
(limite auto-imposto: 731 giorni) l'intervallo viene invece spezzato in
blocchi da un mese circa, la dimensione dell'unica richiesta finora
confermata su dati reali. Per SET Distribuzione (limite auto-imposto: 366
giorni) si fa una richiesta per ogni giorno del periodo: un anno intero
richiede qualche minuto. Per Edyna e V-Reti (limite auto-imposto: 36 mesi) si legge un
mese per volta, e ogni mese costa diverse richieste al portale.

**`contatore_letture.recupera_ticket`** — solo Duereti/Unareti/RetiPiù/Reti
Valtellina Valchiavenna (gli altri
distributori non hanno il concetto di ticket): riprende un ticket già
esistente presso il distributore, saltando la richiesta di un nuovo export.

```yaml
action: contatore_letture.recupera_ticket
data:
  ticket: "IL_TUO_TICKET"
  entry_id: <opzionale, se hai più istanze Duereti/Unareti/RetiPiù/RE.V.V.>
```

## Credenziali e segnalazioni

Come in ogni integrazione di Home Assistant, credenziali e token restano
nella configurazione di Home Assistant (`.storage/core.config_entries`) in
chiaro: chi può leggere quel file, o un backup non cifrato, può leggerli.
Tieni cifrati i backup che escono dal server.

Per segnalare un problema allega la **diagnostica** (**Impostazioni →
Dispositivi e servizi → Contatore Letture → ⋮ → Scarica diagnostica**): ha la
configurazione e lo stato dell'ultimo aggiornamento senza password, email,
token, Client ID/Secret ID e codici fiscali. Con il log di debug attivo,
E-Distribuzione salva le pagine del login in `contatore_letture/debug/`,
accanto a `configuration.yaml`, già ripulite da credenziali e token; si
cancellano da sole al primo accesso riuscito con il log di debug spento.

## Documentazione tecnica

Dettagli di reverse engineering dei protocolli (endpoint, gotcha,
struttura delle risposte), architettura del codice, sviluppo/test e
script disponibili sono in [`documentation/`](documentation/) — non
necessari per usare l'integrazione, utili se vuoi contribuire o capire
come funziona sotto.

Se vuoi aggiungere un nuovo distributore o modificarne uno esistente,
vedi [`CONTRIBUTING.md`](CONTRIBUTING.md).

## Come è sviluppato

Il codice è scritto con l'aiuto dell'AI (Claude Code); architettura e
struttura del progetto sono ideate e decise dal maintainer. Ogni modifica
parte da log o catture reali dei portali, passa test automatici in CI e
viene provata su un'installazione reale di Home Assistant prima della
release.
