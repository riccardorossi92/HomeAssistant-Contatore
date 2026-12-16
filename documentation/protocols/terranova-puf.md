# Terranova RETIENERGIA / PUF — distributori che usano lo stesso portale

Edyna, Deval, V-Reti e DEA hanno tutti lo stesso portale clienti
(ASP.NET WebForms, pagine `.tws`, path `/EPUF/<app>/it-IT/<token>/Page/`,
navigazione via postback su `Single.tws`): è il prodotto **RETIENERGIA**
di **Terranova** (terranovasoftware.eu), di cui il PUF (Portale Utente
Finale) è il modulo self-service. Se si implementa il supporto per uno,
login e navigazione dovrebbero valere per tutti, cambiando solo host,
nome app e token. Così è fatto: la libreria
`distributors/puf_common/` è parametrizzata su un `Portale` (host e percorso
`/<radice>/<app>/it-IT/<token>`), e ogni distributore supportato è un modulo
sottile che definisce il suo (`distributors/edyna.py`, `distributors/vreti.py`).

## Clienti dichiarati da Terranova

Fonte: sezione "Hanno scelto RETIENERGIA" del sito Terranova
(screenshot del 04/10/2026). Che un distributore usi RETIENERGIA non
garantisce che esponga anche il PUF ai clienti finali: va verificato
caso per caso.

| Distributore | Zona | Stato nel repository |
|---|---|---|
| AMET S.p.A. (distribuzione: ADistribuzione Reti Trani) | Trani (BT) | nessun PUF trovato: solo un "Portale Utenti MT" (media tensione) |
| ASM Terni S.p.A. (TDE — Terni Distribuzione Elettrica) | Terni | portale `distribuzione.asmtde.it` (pagine `.aspx` con `idn=00AE`, stesso parametro `idn` del PUF): letture solo per utenti MT, curve orarie su richiesta via PEC — nessun PUF per BT trovato |
| DEA — Distribuzione Elettrica Adriatica | Osimo/Recanati, Ortona, Sanremo, Bresciano | [dea-protocol.md](dea-protocol.md) — login ok, nessun POD |
| Deval | Valle d'Aosta | [deval-protocol.md](deval-protocol.md) — login con 2FA, nessun POD |
| Edyna | Alto Adige | [edyna-protocol.md](edyna-protocol.md) — **supportato** (`distributors/edyna.py` su `puf_common`): prima cattura con POD (05/11/2026), curve orarie e al quarto d'ora; login verificato (nome utente, senza 2FA); catena Utenze → Curve → anno → mese verificata su una cattura reale (portale lentissimo, prima risposta delle curve vuota), provato in HA reale (v0.13.0) |
| Odoardo Zecca S.r.l. | Ortona (CH) | ramo distribuzione **ceduto a DEA nel 2023**: i suoi clienti stanno ora sul portale DEA |
| RetiPiù (gruppo A2A) | elettricità: solo Seregno (MB), ~26.000 utenze; gas in molti comuni della Brianza | **nessun PUF Terranova**: l'area clienti è `areaclienti.retipiu.it/ClientiRPiuWeb`, stessa piattaforma "Portale Clienti Finali" di Unareti (`/ClientiWeb`) e Duereti (`/ClientiDueRetiWeb`) — **supportato** via `pcf_common` (`distributors/retipiu.py`), vedi sotto |
| SIEC — Società per l'Illuminazione Elettrica in Chiavenna | Chiavenna e Prata Camportaccio (SO), ~8.000 utenze | portale clienti non trovato |
| V-Reti | Verona, Vicenza, Grezzana | [v-reti-protocol.md](v-reti-protocol.md) — **supportato** (`distributors/vreti.py` su `puf_common`): catena completa provata dal vivo il 16/12/2026 con il codice di Edyna, senza modifiche, poi in HA reale (v0.19.0) |

In pratica, dei cinque nomi nuovi nessuno aggiunge per ora un PUF per
clienti domestici: Zecca è confluita in DEA, RetiPiù usa un'altra
piattaforma, AMET e ASM Terni espongono solo servizi per la media
tensione, SIEC non ha un portale noto.

### RetiPiù e il protocollo PCF

Confermato dal manuale API ufficiale di RetiPiù (stesso percorso
`downloadFileTemplate.action?codice=MANUALE_RICH_API` di Duereti):
`HOST_NAME = areaclienti.retipiu.it/ClientiRPiuWeb`, stesse chiamate
`requestToken`/`requestExport`/`requestResult` di Duereti/Unareti. Aggiunto
come modulo sottile `distributors/retipiu.py` — vedi
[pcf-protocol.md](pcf-protocol.md). Non ancora provato con credenziali
reali.

## Istanze PUF confermate

| Distributore | URL di login | App | Token | 2FA |
|---|---|---|---|---|
| Edyna | vedi [edyna-protocol.md](edyna-protocol.md) | `EIPPUF` | `dD4` | no |
| Deval | `epuf.devalspa.com/EPUF/EPUF/it-IT/DJY/Page/Login.tws` | `EPUF` | `DJY` | sì (sempre, via `auth.devalspa.com`) |
| V-Reti | `snc.v-reti.it/EPUF/PUF/it-IT/D1E/Page/Login.tws` | `PUF` | `D1E` | no |
| DEA | `portale.deaelettrica.it/EPUF/PROD/it-IT/DG4/Page/Login.tws` | `PROD` | `DG4` | no |

Per DEA il token è risultato **identico in due sessioni distinte**, e
compare anche nei path del tema (`/EPUF/Frontend/customs/DG4/`): più che
un token di sessione sembra un identificativo fisso dell'istanza. Lo stesso
vale per Edyna (`dD4` in tutte le catture) e per V-Reti (`D1E` nella cattura
del 14/09/2026 e in tutte le sessioni del 15-16/12/2026): l'integrazione lo
tratta come fisso.

## Cosa serve per sbloccarli tutti

La catena completa (login → Utenze → Curve → anno → mese) è verificata su
Edyna (cattura del 05/11/2026, poi provata in Home Assistant) e su V-Reti
(prova dal vivo del 16/12/2026 con `scripts/verify_puf_login.py`, stesso
codice senza modifiche): stessi nomi dei controlli, stessa griglia Utenze con
le azioni Dettaglio/Letture/Curve per riga, `Single.tws` come unico endpoint.
Per aggiungere Deval o DEA basta quindi, con un account che abbia un POD
elettrico associato, un nuovo modulo sottile con il suo `Portale` e una prova
con lo script (vedi CONTRIBUTING.md); per Deval resta da gestire il 2FA, che
nessuno degli altri chiede.

Restano da esplorare il pulsante **Letture** (letture mensili per fascia, viste
su V-Reti ma non usate) e gli export Excel.
