"""Lo script scripts/controlla_catena_areti.py e il workflow che lo lancia."""
from __future__ import annotations

import importlib.util
import ssl
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from cryptography.hazmat.primitives import hashes, serialization

from custom_components.contatore_letture.distributors.areti import auth, certificati
from tests.areti.test_certificati import Pki

RADICE = Path(__file__).resolve().parent.parent
SCRIPT = RADICE / "scripts" / "controlla_catena_areti.py"
WORKFLOW = RADICE / ".github" / "workflows" / "areti-certificato.yml"
HOST = "areariservataclienti.areti.it"


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("controlla_catena_areti", SCRIPT)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


@pytest.fixture(scope="module")
def pki() -> Pki:
    return Pki()


@pytest.fixture(autouse=True)
def _intermedi_in_memoria_vuoti(monkeypatch):
    monkeypatch.setattr(certificati, "_INTERMEDI_RECUPERATI", [])


def _errore_verifica(codice: int, messaggio: str) -> ssl.SSLCertVerificationError:
    errore = ssl.SSLCertVerificationError(1, f"[SSL: CERTIFICATE_VERIFY_FAILED] {messaggio}")
    errore.verify_code = codice
    errore.verify_message = messaggio
    return errore


def _der(certificato) -> bytes:
    return certificato.public_bytes(serialization.Encoding.DER)


async def test_catena_a_posto_esce_con_zero(script, pki, monkeypatch):
    monkeypatch.setattr(script, "connetti", AsyncMock(return_value=_der(pki.foglia)))

    codice, rapporto = await script.controlla(auth, certificati, HOST)

    assert codice == script.ESITO_OK
    assert "si verifica con gli intermedi incorporati" in rapporto
    assert "Intermedio di prova" in rapporto  # emittente del certificato del portale


@pytest.fixture
def intermedio_mancante(script, pki, monkeypatch):
    """Il portale non si verifica (codice 20); il recupero automatico mette
    l'intermedio nel contesto e il secondo tentativo riesce."""
    connetti = AsyncMock(
        side_effect=[
            _errore_verifica(20, "unable to get local issuer certificate"),
            _der(pki.foglia),
        ]
    )

    async def recupera(_contesto):
        certificati._INTERMEDI_RECUPERATI.append(pki.intermedio_pem)
        return True

    monkeypatch.setattr(script, "connetti", connetti)
    monkeypatch.setattr(certificati, "_leggi_foglia", AsyncMock(return_value=pki.foglia))
    monkeypatch.setattr(certificati, "async_recupera_intermedio", recupera)
    return connetti


async def test_intermedio_mancante_ma_recuperabile_esce_con_uno(script, pki, intermedio_mancante):
    codice, rapporto = await script.controlla(auth, certificati, HOST)

    assert codice == script.ESITO_INTERMEDIO_MANCANTE
    assert "non si verifica" in rapporto
    assert "unable to get local issuer certificate" in rapporto
    assert "si connette comunque" in rapporto
    impronta = pki.intermedio.fingerprint(hashes.SHA256()).hex()
    assert "Intermedio di prova" in rapporto
    assert impronta in rapporto
    assert pki.intermedio_pem.strip() in rapporto  # da copiare nell'auth.py
    assert intermedio_mancante.await_count == 2


async def test_intermedio_mancante_anche_dopo_il_recupero(script, pki, intermedio_mancante):
    intermedio_mancante.side_effect = [
        _errore_verifica(20, "unable to get local issuer certificate"),
        _errore_verifica(20, "unable to get local issuer certificate"),
    ]

    codice, rapporto = await script.controlla(auth, certificati, HOST)

    assert codice == script.ESITO_INTERMEDIO_MANCANTE
    assert "le letture sono ferme" in rapporto
    assert "si connette comunque" not in rapporto


async def test_intermedio_mancante_e_recupero_non_riuscito(script, pki, monkeypatch):
    monkeypatch.setattr(
        script,
        "connetti",
        AsyncMock(side_effect=_errore_verifica(21, "unable to verify the first certificate")),
    )
    monkeypatch.setattr(certificati, "_leggi_foglia", AsyncMock(return_value=pki.foglia))
    monkeypatch.setattr(certificati, "async_recupera_intermedio", AsyncMock(return_value=False))

    codice, rapporto = await script.controlla(auth, certificati, HOST)

    assert codice == script.ESITO_INTERMEDIO_MANCANTE
    assert "recupero automatico non e' riuscito" in rapporto
    assert "```" not in rapporto  # nessun intermedio da proporre


@pytest.mark.parametrize(
    ("errore", "frase"),
    [
        (_errore_verifica(10, "certificate has expired"), "certificate has expired"),
        (_errore_verifica(62, "Hostname mismatch"), "Hostname mismatch"),
        (OSError("rete caduta"), "non riuscita"),
        (TimeoutError(), "non riuscita"),
    ],
)
async def test_altri_problemi_escono_con_due_e_non_aprono_nulla(script, monkeypatch, errore, frase):
    monkeypatch.setattr(script, "connetti", AsyncMock(side_effect=errore))
    recupero = AsyncMock()
    monkeypatch.setattr(certificati, "async_recupera_intermedio", recupero)

    codice, rapporto = await script.controlla(auth, certificati, HOST)

    assert codice == script.ESITO_ALTRO_PROBLEMA
    assert frase in rapporto
    recupero.assert_not_called()  # non e' un intermedio mancante


def test_gli_esiti_non_coincidono_con_l_uscita_di_python_per_un_errore(script):
    """Un'eccezione non gestita (es. dipendenze mancanti) esce con 1: non deve
    poter passare per un intermedio mancante e aprire una issue falsa."""
    assert script.ESITO_INTERMEDIO_MANCANTE != 1
    assert script.ESITO_ALTRO_PROBLEMA != 1
    assert script.ESITO_OK == 0
    assert len({script.ESITO_OK, script.ESITO_ALTRO_PROBLEMA, script.ESITO_INTERMEDIO_MANCANTE}) == 3


def test_i_moduli_di_areti_si_caricano_senza_home_assistant(script):
    """Il workflow non installa Home Assistant: lo script deve caricare auth
    e certificati come mini-pacchetto."""
    auth_standalone, certificati_standalone = script.carica_moduli()
    assert callable(auth_standalone.build_ssl_context)
    assert callable(certificati_standalone.async_recupera_intermedio)


# --- workflow ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_workflow_gira_ogni_giorno_e_a_mano(workflow):
    # PyYAML legge la chiave `on` come True
    attivazioni = workflow.get("on") or workflow[True]
    assert len(attivazioni["schedule"]) == 1
    cron = attivazioni["schedule"][0]["cron"].split()
    assert cron[2:] == ["*", "*", "*"]  # ogni giorno
    assert "workflow_dispatch" in attivazioni


def test_workflow_ha_solo_i_permessi_che_servono(workflow):
    assert workflow["permissions"] == {"contents": "read", "issues": "write"}


def test_workflow_passi_coerenti_con_l_esito_dello_script(workflow, script):
    passi = workflow["jobs"]["controlla"]["steps"]
    controllo = next(p for p in passi if p.get("id") == "controllo")
    # l'uscita 3 dello script non deve fermare lo step prima di scrivere l'esito
    assert "set +e" in controllo["run"]
    assert "controlla_catena_areti.py" in controllo["run"]
    assert 'echo "esito=$?"' in controllo["run"]

    condizioni = {p["name"]: p.get("if", "") for p in passi if "name" in p}
    apri = next(c for n, c in condizioni.items() if n.startswith("Apri la issue"))
    chiudi = next(c for n, c in condizioni.items() if n.startswith("Chiudi la issue"))
    segnala = next(c for n, c in condizioni.items() if n.startswith("Segnala"))
    assert f"== '{script.ESITO_INTERMEDIO_MANCANTE}'" in apri
    assert f"== '{script.ESITO_OK}'" in chiudi
    assert f"!= '{script.ESITO_OK}'" in segnala
