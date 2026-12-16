"""Libreria condivisa per i distributori sul portale Terranova PUF (Edyna,
V-Reti): vedi documentation/protocols/terranova-puf.md.

Portale ASP.NET WebForms, nessun JSON: login con nome utente e password
(nessun OTP), poi navigazione a postback Utenze -> Curve -> mese per leggere
la curva oraria, importata come external statistics. Percorso: auth.py ->
api.py (+ parse.py) -> statistics.py, guidato da coordinator.py (una lettura
al giorno, mese per mese).

Tutto è parametrizzato su const.Portale (nome, host, app, token). Ogni
distributore concreto vive in un modulo sottile (distributors/edyna.py,
distributors/vreti.py) che definisce il suo Portale: se domani uno diverge,
l'override va lì, senza toccare questa libreria - stesso schema di
pcf_common.
"""
