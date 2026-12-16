"""Edyna e V-Reti nel registry dei distributori: riconoscimento via P.IVA
ARERA e portale PUF di ciascuno."""
from custom_components.contatore_letture.distributors import (
    DISTRIBUTOR_REGISTRY,
    PIVA_TO_KEY,
    edyna,
    vreti,
)


def test_la_piva_arera_porta_a_edyna():
    # P.IVA restituita da ARERA per Bolzano e Salorno (05/11/2026).
    assert PIVA_TO_KEY["02689370217"] == "edyna"


def test_la_piva_porta_a_vreti():
    assert PIVA_TO_KEY["03178060236"] == "vreti"


def test_voci_di_registro():
    for chiave, nome in (("edyna", "Edyna"), ("vreti", "V-Reti")):
        info = DISTRIBUTOR_REGISTRY[chiave]
        assert info["kind"] == "puf" and info["display_name"] == nome
        assert info["module"].PORTALE.nome == nome
        assert info["required_info"]


def test_url_dei_portali():
    # Edyna: dalle catture del 05/11/2026; V-Reti: provato dal vivo il 16/12/2026.
    assert edyna.PORTALE.login_url == (
        "https://portaledistributore.edyna.net/EIPPUF/EIPPUF/it-IT/dD4/Page/Login.tws"
    )
    assert edyna.PORTALE.single_path == "/EIPPUF/EIPPUF/it-IT/dD4/Page/Single.tws"
    assert vreti.PORTALE.login_url == "https://snc.v-reti.it/EPUF/PUF/it-IT/D1E/Page/Login.tws"
    assert vreti.PORTALE.single_url == "https://snc.v-reti.it/EPUF/PUF/it-IT/D1E/Page/Single.tws"
