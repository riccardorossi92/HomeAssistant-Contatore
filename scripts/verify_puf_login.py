"""Prova da terminale il login e la lettura delle curve orarie sui portali
Terranova PUF (Edyna, V-Reti), senza Home Assistant nel mezzo.

Importa direttamente auth.py/api.py/parse.py/const.py di
custom_components/contatore_letture/distributors/puf_common/ (che non
dipendono da Home Assistant), bypassando gli __init__.py della gerarchia -
stesso principio di verify_setdistribuzione_login.py: verifica il codice vero
dell'integrazione, non una sua copia. Il Portale (host e percorso) viene letto
dal modulo sottile del distributore (distributors/edyna.py, vreti.py) senza
importarlo, perché quello importa Home Assistant.

Catena: login -> menu Utenze -> POD elettrici di prelievo -> Curve -> un mese.

Se un passo fallisce, con --salva-html la pagina su cui si è fermato viene
salvata in un file HTML locale per capire cosa cambia. ATTENZIONE: quei file
contengono dati personali (POD, nome, indirizzo): non allegarli a una issue
pubblica.

L'output a schermo è pensato per poter essere incollato in una issue: i POD
compaiono mascherati. Controllalo comunque prima di condividerlo.

Uso:
    pip install aiohttp beautifulsoup4
    python scripts/verify_puf_login.py --distributore vreti           # mese scorso
    python scripts/verify_puf_login.py --distributore edyna --mese 2026-10
    python scripts/verify_puf_login.py --distributore vreti --salva-html dump

La password viene letta con getpass (non appare a schermo, non resta
nella history del terminale).
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import getpass
import importlib.util
import logging
import sys
import time
import types
from datetime import date
from pathlib import Path

try:
    import aiohttp
    import bs4  # noqa: F401
except ImportError:
    sys.exit("Mancano dipendenze: installale con  pip install aiohttp beautifulsoup4")

DISTRIBUTORS_DIR = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "contatore_letture"
    / "distributors"
)
PUF_DIR = DISTRIBUTORS_DIR / "puf_common"
DISTRIBUTORI = ("edyna", "vreti")


def _load_modules():
    pkg_name = "puf_script"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(PUF_DIR)]
    sys.modules[pkg_name] = pkg

    def _load(modname: str):
        spec = importlib.util.spec_from_file_location(
            f"{pkg_name}.{modname}", PUF_DIR / f"{modname}.py"
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"{pkg_name}.{modname}"] = mod
        spec.loader.exec_module(mod)
        return mod

    return _load("const"), _load("parse"), _load("auth"), _load("api")


def _portale(const, distributore: str):
    """Il Portale definito in distributors/<distributore>.py, letto con ast:
    DISPLAY_NAME e gli argomenti costanti di PORTALE = Portale(...)."""
    albero = ast.parse((DISTRIBUTORS_DIR / f"{distributore}.py").read_text(encoding="utf-8"))
    valori: dict[str, ast.AST] = {}
    for nodo in albero.body:
        if isinstance(nodo, ast.Assign) and isinstance(nodo.targets[0], ast.Name):
            valori[nodo.targets[0].id] = nodo.value
    nome = ast.literal_eval(valori["DISPLAY_NAME"])
    argomenti = {
        k.arg: ast.literal_eval(k.value)
        for k in valori["PORTALE"].keywords
        if k.arg != "nome"
    }
    return const.Portale(nome=nome, **argomenti)


def _maschera(pod: str) -> str:
    pod = pod.strip()
    return pod[:5] + "*" * max(len(pod) - 8, 0) + pod[-3:] if len(pod) > 8 else "***"


def _mese_scorso() -> tuple[int, int]:
    oggi = date.today()
    return (oggi.year, oggi.month - 1) if oggi.month > 1 else (oggi.year - 1, 12)


def _salva(cartella: Path | None, nome: str, soup) -> None:
    if cartella is None or soup is None:
        return
    cartella.mkdir(parents=True, exist_ok=True)
    percorso = cartella / f"{nome}.html"
    percorso.write_text(str(soup), encoding="utf-8")
    print(f"   pagina salvata in {percorso} (contiene dati personali: non pubblicarla)")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--distributore", choices=DISTRIBUTORI, required=True)
    parser.add_argument("--mese", help="mese da leggere, AAAA-MM (default: mese scorso)")
    parser.add_argument("--salva-html", type=Path, metavar="CARTELLA",
                        help="salva le pagine intermedie in questa cartella")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)

    if args.mese:
        anno, mese = (int(x) for x in args.mese.split("-"))
    else:
        anno, mese = _mese_scorso()

    const, _parse, auth, api = _load_modules()
    portale = _portale(const, args.distributore)
    print(f"Portale: {portale.login_url}")

    username = input(f"Nome utente {portale.nome}: ").strip()
    password = getpass.getpass("Password: ")

    async with aiohttp.ClientSession(cookie_jar=auth.nuovo_cookie_jar()) as session:
        # 1. Login
        print("\n1. Login...")
        t0 = time.monotonic()
        try:
            pagina = await auth.PufAuthClient(session, portale).async_login(username, password)
        except auth.PufInvalidCredentials:
            print("   FALLITO: credenziali rifiutate dal portale")
            return 1
        except auth.PufAuthError as err:
            print(f"   FALLITO: {err}")
            return 1
        print(f"   ok ({time.monotonic() - t0:.0f} s)")
        _salva(args.salva_html, "1_home", pagina)
        testo_home = pagina.get_text(" ", strip=True)
        if "attesa di validazione" in testo_home:
            print("   ATTENZIONE: il portale dice che l'utenza è in attesa di validazione")

        client = api.PufApiClient(session, pagina, portale)

        # 2. Utenze
        print("\n2. Griglia Utenze...")
        t0 = time.monotonic()
        try:
            forniture = await client._carica_forniture()
        except api.PufApiError as err:
            print(f"   FALLITO: {err}")
            _salva(args.salva_html, "2_utenze_errore", client._pagina)
            return 1
        print(f"   ok ({time.monotonic() - t0:.0f} s): {len(forniture)} righe")
        _salva(args.salva_html, "2_utenze", client._pagina)
        for f in forniture:
            print(f"   - {_maschera(f.pod)} | servizio={f.servizio!r} ruolo={f.ruolo!r}")

        pods = await client.async_get_pod_account()
        if not pods:
            print(
                f"\n   Nessuna riga con servizio={const.SERVIZIO_ELETTRICO!r} e "
                f"ruolo={const.RUOLO_PRELIEVO!r}: se le righe sopra usano altre "
                "etichette, vanno aggiunte in const.py."
            )
            return 1
        pod = pods[0]["pod"]
        print(f"   POD elettrici di prelievo: {', '.join(_maschera(p['pod']) for p in pods)}")

        # 3. Curve del mese
        print(f"\n3. Curve orarie {mese:02d}/{anno} per {_maschera(pod)} "
              "(il portale può impiegare minuti)...")
        t0 = time.monotonic()
        try:
            curva = await client.async_get_curva_mese(pod, anno, mese)
        except api.PufApiError as err:
            print(f"   FALLITO: {err}")
            _salva(args.salva_html, "3_curve_errore", client._pagina)
            return 1
        print(f"   ok ({time.monotonic() - t0:.0f} s)")
        _salva(args.salva_html, "3_curve", client._pagina)
        if not curva:
            print("   nessun dato per quel mese (prova --mese con un mese più vecchio)")
            return 0
        giorni = sorted(curva)
        totale = sum(v for ore in curva.values() for v in ore if v is not None)
        print(f"   {len(giorni)} giorni, dal {giorni[0]} al {giorni[-1]}, "
              f"totale {totale:.3f} kWh")
        primo = curva[giorni[0]]
        print(f"   {giorni[0]}: " + " ".join("-" if v is None else f"{v:.3f}" for v in primo))

    print(f"\nCatena completa su {portale.nome}.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
