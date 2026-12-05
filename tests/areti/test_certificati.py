"""Recupero verificato dell'intermedio TLS mancante di Areti.

Nessun certificato vero: una piccola PKI di prova (radice, intermedio,
certificato del "portale") costruita al volo, e un server TLS locale che,
come Areti, manda in handshake solo il proprio certificato."""
from __future__ import annotations

import asyncio
import logging
import ssl
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID, NameOID

from custom_components.contatore_letture.distributors.areti import auth, certificati

HOST = "areariservataclienti.areti.it"
URL_INTERMEDIO = "http://cacerts.digicert.com/Intermedio.crt"


# --- PKI di prova -------------------------------------------------------------


def _nome(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _emetti(cn, chiave, emittente=None, chiave_emittente=None, *, ca, dns=None, aia=None, eku=True):
    """Certificato `cn`. Senza `emittente` e' una radice autofirmata."""
    ora = datetime.now(UTC)
    emittente_nome = emittente.subject if emittente is not None else _nome(cn)
    costruttore = (
        x509.CertificateBuilder()
        .subject_name(_nome(cn))
        .issuer_name(emittente_nome)
        .public_key(chiave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ora - timedelta(days=1))
        .not_valid_after(ora + timedelta(days=30))
        .add_extension(
            x509.BasicConstraints(ca=ca, path_length=0 if ca and emittente else None),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(chiave.public_key()), False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=not ca,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=ca,
                crl_sign=ca,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    )
    if emittente is not None:
        costruttore = costruttore.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(emittente.public_key()), False
        )
    if eku:
        costruttore = costruttore.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False
        )
    if dns:
        costruttore = costruttore.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(dns)]), False
        )
    if aia:
        costruttore = costruttore.add_extension(
            x509.AuthorityInformationAccess(
                [
                    x509.AccessDescription(
                        AuthorityInformationAccessOID.CA_ISSUERS,
                        x509.UniformResourceIdentifier(aia),
                    )
                ]
            ),
            False,
        )
    return costruttore.sign(chiave_emittente or chiave, hashes.SHA256())


class Pki:
    def __init__(self, nome_host: str = HOST, aia: str | None = URL_INTERMEDIO) -> None:
        self.chiave_radice = ec.generate_private_key(ec.SECP256R1())
        self.radice = _emetti("Radice di prova", self.chiave_radice, ca=True, eku=False)
        self.chiave_intermedio = ec.generate_private_key(ec.SECP256R1())
        self.intermedio = _emetti(
            "Intermedio di prova",
            self.chiave_intermedio,
            self.radice,
            self.chiave_radice,
            ca=True,
            eku=False,
        )
        self.chiave_foglia = ec.generate_private_key(ec.SECP256R1())
        self.foglia = _emetti(
            nome_host,
            self.chiave_foglia,
            self.intermedio,
            self.chiave_intermedio,
            ca=False,
            dns=nome_host,
            aia=aia,
        )

    @property
    def intermedio_der(self) -> bytes:
        return self.intermedio.public_bytes(serialization.Encoding.DER)

    @property
    def intermedio_pem(self) -> str:
        return self.intermedio.public_bytes(serialization.Encoding.PEM).decode()

    @property
    def radice_pem(self) -> str:
        return self.radice.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture(scope="module")
def pki() -> Pki:
    return Pki()


@pytest.fixture(autouse=True)
def _intermedi_in_memoria_vuoti(monkeypatch):
    monkeypatch.setattr(certificati, "_INTERMEDI_RECUPERATI", [])


# --- verifica della catena -----------------------------------------------------


def test_catena_valida(pki):
    certificati.verifica_catena(pki.foglia, pki.intermedio, [pki.radice], HOST)


def test_radice_non_attendibile_rifiutata(pki):
    altra = Pki()
    with pytest.raises(ValueError, match="catena non verificabile"):
        certificati.verifica_catena(pki.foglia, pki.intermedio, [altra.radice], HOST)


def test_intermedio_firmato_da_un_altra_radice_rifiutato(pki):
    """Un intermedio costruito ad arte, con lo stesso nome ma firmato da una
    radice non di fiducia, non deve passare."""
    altra = Pki()
    with pytest.raises(ValueError):
        certificati.verifica_catena(pki.foglia, altra.intermedio, [pki.radice], HOST)


def test_nome_del_portale_diverso_rifiutato(pki):
    with pytest.raises(ValueError):
        certificati.verifica_catena(pki.foglia, pki.intermedio, [pki.radice], "altro.example")


def test_certificato_non_ca_come_intermedio_rifiutato(pki):
    chiave_ee = ec.generate_private_key(ec.SECP256R1())
    non_ca = _emetti("Non CA", chiave_ee, pki.radice, pki.chiave_radice, ca=False, dns="x")
    chiave_foglia = ec.generate_private_key(ec.SECP256R1())
    foglia = _emetti(HOST, chiave_foglia, non_ca, chiave_ee, ca=False, dns=HOST)
    with pytest.raises(ValueError):
        certificati.verifica_catena(foglia, non_ca, [pki.radice], HOST)


def test_radici_certifi_caricate_saltando_i_certificati_illeggibili():
    radici = certificati._carica_radici()
    assert len(radici) > 100
    assert all(isinstance(r, x509.Certificate) for r in radici)


# --- indirizzo dell'intermedio -----------------------------------------------------


def test_url_ammesso(pki):
    assert certificati.url_intermedio(pki.foglia) == URL_INTERMEDIO


def test_url_con_host_in_maiuscolo_ammesso():
    pki = Pki(aia="http://CACERTS.DigiCert.com/Intermedio.crt")
    assert certificati.url_intermedio(pki.foglia).startswith("http://CACERTS")


@pytest.mark.parametrize(
    "aia",
    [
        "http://altro.example/Intermedio.crt",
        "http://cacerts.digicert.com.altro.example/Intermedio.crt",
        "ftp://cacerts.digicert.com/Intermedio.crt",
    ],
)
def test_url_non_ammesso_rifiutato(aia):
    with pytest.raises(ValueError, match="non e' scaricabile da un host ammesso"):
        certificati.url_intermedio(Pki(aia=aia).foglia)


def test_certificato_senza_indirizzo_rifiutato():
    with pytest.raises(ValueError, match="non indica dove trovare"):
        certificati.url_intermedio(Pki(aia=None).foglia)


# --- download --------------------------------------------------------------------------


@pytest.fixture
async def server_http(pki, socket_enabled, monkeypatch):
    """Server locale che si fa passare per cacerts.digicert.com."""

    async def ok(_):
        return web.Response(body=pki.intermedio_der)

    async def pem(_):
        return web.Response(body=pki.intermedio_pem.encode())

    async def redirect(_):
        raise web.HTTPFound("http://altro.example/x.crt")

    async def grande(_):
        return web.Response(body=b"0" * (certificati.MAX_BYTE_INTERMEDIO + 1))

    async def grande_a_pezzi(_):
        risposta = web.StreamResponse()
        await risposta.prepare(_)
        for _i in range(8):
            await risposta.write(b"0" * 4096)
        return risposta

    async def lento(_):
        await asyncio.sleep(2)
        return web.Response(body=b"x")

    async def non_trovato(_):
        raise web.HTTPNotFound

    app = web.Application()
    for percorso, gestore in (
        ("/ok", ok),
        ("/pem", pem),
        ("/redirect", redirect),
        ("/grande", grande),
        ("/pezzi", grande_a_pezzi),
        ("/lento", lento),
        ("/404", non_trovato),
    ):
        app.router.add_get(percorso, gestore)
    runner = web.AppRunner(app)
    await runner.setup()
    sito = web.TCPSite(runner, "127.0.0.1", 0)
    await sito.start()
    porta = sito._server.sockets[0].getsockname()[1]
    monkeypatch.setattr(certificati, "HOST_INTERMEDI_AMMESSI", ("127.0.0.1",))
    yield f"http://127.0.0.1:{porta}"
    await runner.cleanup()


async def test_download_der_e_pem(pki, server_http):
    der = await certificati.scarica_intermedio(f"{server_http}/ok")
    assert certificati._leggi_certificato(der) == pki.intermedio
    pem = await certificati.scarica_intermedio(f"{server_http}/pem")
    assert certificati._leggi_certificato(pem) == pki.intermedio


async def test_download_non_segue_i_redirect(server_http):
    with pytest.raises(ValueError, match="HTTP 302"):
        await certificati.scarica_intermedio(f"{server_http}/redirect")


@pytest.mark.parametrize("percorso", ["grande", "pezzi"])
async def test_download_troppo_grande_rifiutato(server_http, percorso):
    """Sia dichiarato nell'intestazione sia scoperto leggendo."""
    with pytest.raises(ValueError, match="troppo grande"):
        await certificati.scarica_intermedio(f"{server_http}/{percorso}")


async def test_download_con_stato_diverso_da_200_rifiutato(server_http):
    with pytest.raises(ValueError, match="HTTP 404"):
        await certificati.scarica_intermedio(f"{server_http}/404")


async def test_download_lento_interrotto(server_http, monkeypatch):
    monkeypatch.setattr(certificati, "TIMEOUT_SECONDI", 0.2)
    with pytest.raises(TimeoutError):
        await certificati.scarica_intermedio(f"{server_http}/lento")


async def test_download_da_host_non_ammesso_non_parte(monkeypatch):
    sessione = Mock(side_effect=AssertionError("nessuna richiesta attesa"))
    monkeypatch.setattr(aiohttp, "ClientSession", sessione)
    with pytest.raises(ValueError, match="host non ammesso"):
        await certificati.scarica_intermedio("http://altro.example/x.crt")
    sessione.assert_not_called()


def test_file_scaricato_che_non_e_un_certificato():
    with pytest.raises(ValueError, match="non e' un certificato"):
        certificati._leggi_certificato(b"<html>non sono un certificato</html>")


# --- recupero completo -----------------------------------------------------------------


@pytest.fixture
def rete_finta(pki, monkeypatch):
    """Portale che presenta la foglia e download che ritorna l'intermedio."""
    monkeypatch.setattr(certificati, "_leggi_foglia", AsyncMock(return_value=pki.foglia))
    monkeypatch.setattr(
        certificati, "scarica_intermedio", AsyncMock(return_value=pki.intermedio_der)
    )
    monkeypatch.setattr(certificati, "_carica_radici", lambda: [pki.radice])
    return pki


async def test_recupero_riuscito_estende_il_contesto(rete_finta, caplog):
    pki = rete_finta
    contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    caplog.set_level(logging.WARNING, logger=certificati.__name__)

    assert await certificati.async_recupera_intermedio(contesto) is True

    assert [c["subject"] for c in contesto.get_ca_certs()] == [
        ((("commonName", "Intermedio di prova"),),)
    ]
    assert certificati.intermedi_recuperati() == pki.intermedio_pem
    assert "Intermedio di prova" in caplog.text
    # Confronto esatto sul campo del log, non una ricerca nel testo (CodeQL)
    assert caplog.records[-1].args[0] == "cacerts.digicert.com"
    assert "Segnalalo" in caplog.text


async def test_recupero_ripetuto_non_duplica_l_intermedio(rete_finta):
    contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    await certificati.async_recupera_intermedio(contesto)
    await certificati.async_recupera_intermedio(contesto)
    assert certificati.intermedi_recuperati().count("BEGIN CERTIFICATE") == 1


async def test_intermedio_non_firmato_da_una_radice_attendibile_non_si_usa(
    rete_finta, monkeypatch, caplog
):
    """Il punto di sicurezza: un intermedio scaricato ma non verificabile non
    entra mai nel contesto, nemmeno se il download e' andato bene."""
    monkeypatch.setattr(certificati, "_carica_radici", lambda: [Pki().radice])
    contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    caplog.set_level(logging.WARNING, logger=certificati.__name__)

    assert await certificati.async_recupera_intermedio(contesto) is False

    assert contesto.get_ca_certs() == []
    assert certificati.intermedi_recuperati() == ""
    assert "non recuperabile in modo sicuro" in caplog.text


@pytest.mark.parametrize(
    "guasto",
    [
        ("scarica_intermedio", OSError("rete caduta")),
        ("scarica_intermedio", TimeoutError()),
        ("scarica_intermedio", ValueError("troppo grande")),
        ("scarica_intermedio", aiohttp.ClientConnectionError("giu'")),
        ("_leggi_foglia", OSError("portale non raggiungibile")),
        ("_leggi_foglia", TimeoutError()),
    ],
)
async def test_errori_di_rete_lasciano_il_contesto_com_e(rete_finta, monkeypatch, guasto):
    nome, errore = guasto
    monkeypatch.setattr(certificati, nome, AsyncMock(side_effect=errore))
    contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    assert await certificati.async_recupera_intermedio(contesto) is False
    assert contesto.get_ca_certs() == []


async def test_url_non_ammesso_non_scarica_niente(monkeypatch):
    pki = Pki(aia="http://altro.example/Intermedio.crt")
    scarica = AsyncMock()
    monkeypatch.setattr(certificati, "_leggi_foglia", AsyncMock(return_value=pki.foglia))
    monkeypatch.setattr(certificati, "scarica_intermedio", scarica)
    contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    assert await certificati.async_recupera_intermedio(contesto) is False
    scarica.assert_not_called()


# --- riconoscimento dell'errore, con un vero handshake TLS ------------------------------


def _errore_certificato(verify_code: int) -> aiohttp.ClientConnectorCertificateError:
    originale = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED]")
    originale.verify_code = verify_code
    return aiohttp.ClientConnectorCertificateError(Mock(host=HOST, port=443, ssl=True), originale)


@pytest.mark.parametrize(("codice", "atteso"), [(20, True), (21, True), (10, False), (62, False)])
def test_riconosce_solo_l_intermedio_mancante(codice, atteso):
    assert certificati.e_intermedio_mancante(_errore_certificato(codice)) is atteso


def test_altri_errori_non_sono_un_intermedio_mancante():
    assert certificati.e_intermedio_mancante(aiohttp.ClientConnectionError()) is False
    assert certificati.e_intermedio_mancante(ValueError("x")) is False


@pytest.fixture
def portale_tls_ctx(tmp_path):
    """Certificati del "portale" (localhost) e contesto TLS del server, che
    come Areti manda SOLO il certificato del portale."""
    pki = Pki(nome_host="localhost", aia=None)
    cert, chiave = tmp_path / "foglia.pem", tmp_path / "foglia.key"
    cert.write_bytes(pki.foglia.public_bytes(serialization.Encoding.PEM))
    chiave.write_bytes(
        pki.chiave_foglia.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, chiave)
    return pki, server


def _handshake_in_memoria(contesto_client, contesto_server, host: str) -> None:
    """Handshake TLS tra due contesti senza socket (MemoryBIO): niente rete,
    quindi niente antivirus o proxy che intercettano la connessione.
    Solleva l'errore di verifica del client, se c'e'."""
    c_in, c_out, s_in, s_out = (ssl.MemoryBIO() for _ in range(4))
    client = contesto_client.wrap_bio(c_in, c_out, server_hostname=host)
    server = contesto_server.wrap_bio(s_in, s_out, server_side=True)
    client_fatto = server_fatto = False
    for _ in range(10):
        if not client_fatto:
            try:
                client.do_handshake()
                client_fatto = True
            except ssl.SSLWantReadError:
                pass
        if c_out.pending:
            s_in.write(c_out.read())
        if not server_fatto:
            try:
                server.do_handshake()
                server_fatto = True
            except ssl.SSLWantReadError:
                pass
            except ssl.SSLError:  # il client ha chiuso con un alert
                server_fatto = True
        if s_out.pending:
            c_in.write(s_out.read())
        if client_fatto and server_fatto:
            return
    raise AssertionError("handshake non completato")


def test_handshake_senza_intermedio_poi_con_l_intermedio_nello_stesso_contesto(portale_tls_ctx):
    """Il punto su cui si regge il recupero: con la sola radice il portale non
    si verifica (codice 20, quello che il login riconosce); aggiungendo
    l'intermedio AL CONTESTO GIA' IN USO la stessa verifica riesce."""
    pki, server = portale_tls_ctx
    contesto = ssl.create_default_context(cadata=pki.radice_pem)

    with pytest.raises(ssl.SSLCertVerificationError) as errore:
        _handshake_in_memoria(contesto, server, "localhost")
    assert errore.value.verify_code == 20
    assert errore.value.verify_code in certificati._CODICI_INTERMEDIO_MANCANTE

    contesto.load_verify_locations(cadata=pki.intermedio_pem)

    _handshake_in_memoria(contesto, server, "localhost")


def test_handshake_con_nome_sbagliato_non_e_un_intermedio_mancante(portale_tls_ctx):
    pki, server = portale_tls_ctx
    contesto = ssl.create_default_context(cadata=pki.radice_pem)
    contesto.load_verify_locations(cadata=pki.intermedio_pem)

    with pytest.raises(ssl.SSLCertVerificationError) as errore:
        _handshake_in_memoria(contesto, server, "altro.example")

    assert errore.value.verify_code not in certificati._CODICI_INTERMEDIO_MANCANTE


@pytest.fixture
async def portale_tls(portale_tls_ctx, socket_enabled):
    """Lo stesso server, ma su un vero socket TLS locale. Si salta se qualcosa
    sul computer (antivirus con scansione HTTPS, proxy) intercetta anche le
    connessioni locali e presenta un certificato suo."""
    pki, server = portale_tls_ctx
    app = web.Application()

    async def risposta(_):
        return web.Response(text="ok")

    app.router.add_get("/", risposta)
    runner = web.AppRunner(app)
    await runner.setup()
    sito = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server)
    await sito.start()
    porta = sito._server.sockets[0].getsockname()[1]

    sonda = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    sonda.check_hostname = False
    sonda.verify_mode = ssl.CERT_NONE
    lettore, scrittore = await asyncio.open_connection(
        "127.0.0.1", porta, ssl=sonda, server_hostname="localhost"
    )
    visto = scrittore.get_extra_info("ssl_object").getpeercert(binary_form=True)
    scrittore.close()
    if visto != pki.foglia.public_bytes(serialization.Encoding.DER):
        await runner.cleanup()
        pytest.skip("le connessioni TLS locali sono intercettate (antivirus o proxy)")
    yield pki, f"https://localhost:{porta}/"
    await runner.cleanup()


@contextmanager
def _ignora_reset_del_server():
    """Il primo handshake lo interrompe il client di proposito (manca
    l'intermedio): il server di prova lo vede come ConnectionResetError e
    asyncio, su alcune versioni di Python, lo registra come errore del ciclo
    eventi, che il controllo di pulizia di Home Assistant farebbe fallire.
    Si ignora solo quello, e solo dentro il blocco."""
    ciclo = asyncio.get_running_loop()
    originale = ciclo.get_exception_handler()

    def gestore(ciclo_, contesto):
        if isinstance(contesto.get("exception"), ConnectionResetError):
            return
        if originale is not None:
            originale(ciclo_, contesto)
        else:
            ciclo_.default_exception_handler(contesto)

    ciclo.set_exception_handler(gestore)
    try:
        yield
    finally:
        ciclo.set_exception_handler(originale)


async def test_handshake_reale_senza_intermedio_poi_con_l_intermedio(portale_tls):
    """Come il test in memoria, ma con aiohttp: l'errore e' quello che il
    login riconosce, e dopo aver aggiunto l'intermedio al contesto di una
    sessione GIA' CREATA la stessa richiesta riesce."""
    pki, url = portale_tls
    contesto = ssl.create_default_context(cadata=pki.radice_pem)
    sessione = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=contesto))
    with _ignora_reset_del_server():
        try:
            with pytest.raises(aiohttp.ClientConnectorCertificateError) as errore:
                await sessione.get(url)
            assert certificati.e_intermedio_mancante(errore.value) is True

            contesto.load_verify_locations(cadata=pki.intermedio_pem)

            async with sessione.get(url) as risposta:
                assert await risposta.text() == "ok"
        finally:
            await sessione.close()
        # Lascia al server il tempo di registrare l'handshake interrotto, ancora
        # dentro il blocco che lo ignora.
        await asyncio.sleep(0.2)


# --- login ----------------------------------------------------------------------------------


class _Sessione:
    """Oggetto qualunque, abbastanza per fare da chiave di _CONTESTI_SSL."""


@pytest.fixture
def client_con_contesto(monkeypatch):
    sessione = _Sessione()
    contesto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    monkeypatch.setitem(auth._CONTESTI_SSL, sessione, contesto)
    return auth.AretiAuthClient(sessione), contesto


async def test_login_con_intermedio_mancante_recupera_e_riprova_una_volta(
    client_con_contesto, monkeypatch
):
    client, contesto = client_con_contesto
    esito = object()
    login = AsyncMock(side_effect=[_errore_certificato(20), esito])
    recupero = AsyncMock(return_value=True)
    monkeypatch.setattr(client, "_async_login", login)
    monkeypatch.setattr(auth, "async_recupera_intermedio", recupero)

    assert await client.async_login("a@b.it", "pw") is esito

    assert login.await_count == 2
    recupero.assert_awaited_once_with(contesto)


async def test_login_con_recupero_fallito_rilancia_l_errore_originale(
    client_con_contesto, monkeypatch
):
    client, _ = client_con_contesto
    errore = _errore_certificato(20)
    login = AsyncMock(side_effect=[errore, AssertionError("secondo tentativo non atteso")])
    monkeypatch.setattr(client, "_async_login", login)
    monkeypatch.setattr(auth, "async_recupera_intermedio", AsyncMock(return_value=False))

    with pytest.raises(aiohttp.ClientConnectorCertificateError) as sollevato:
        await client.async_login("a@b.it", "pw")

    assert sollevato.value is errore
    assert login.await_count == 1


async def test_login_non_riprova_all_infinito(client_con_contesto, monkeypatch):
    """Se anche dopo il recupero il certificato non si verifica, l'errore
    arriva al chiamante: un solo recupero, un solo nuovo tentativo."""
    client, _ = client_con_contesto
    login = AsyncMock(side_effect=[_errore_certificato(20), _errore_certificato(20)])
    recupero = AsyncMock(return_value=True)
    monkeypatch.setattr(client, "_async_login", login)
    monkeypatch.setattr(auth, "async_recupera_intermedio", recupero)

    with pytest.raises(aiohttp.ClientConnectorCertificateError):
        await client.async_login("a@b.it", "pw")

    assert login.await_count == 2
    recupero.assert_awaited_once()


@pytest.mark.parametrize(
    "errore",
    [
        _errore_certificato(10),  # certificato scaduto
        aiohttp.ClientConnectionError(),
        ValueError("x"),
    ],
)
async def test_login_con_altri_errori_non_tenta_il_recupero(
    client_con_contesto, monkeypatch, errore
):
    client, _ = client_con_contesto
    login = AsyncMock(side_effect=errore)
    recupero = AsyncMock()
    monkeypatch.setattr(client, "_async_login", login)
    monkeypatch.setattr(auth, "async_recupera_intermedio", recupero)

    with pytest.raises(type(errore)):
        await client.async_login("a@b.it", "pw")

    recupero.assert_not_called()


async def test_login_con_sessione_non_creata_qui_non_tenta_il_recupero(monkeypatch):
    client = auth.AretiAuthClient(_Sessione())
    login = AsyncMock(side_effect=_errore_certificato(20))
    recupero = AsyncMock()
    monkeypatch.setattr(client, "_async_login", login)
    monkeypatch.setattr(auth, "async_recupera_intermedio", recupero)

    with pytest.raises(aiohttp.ClientConnectorCertificateError):
        await client.async_login("a@b.it", "pw")

    recupero.assert_not_called()


# --- contesto SSL delle sessioni ------------------------------------------------------------


def test_nuove_sessioni_includono_gli_intermedi_gia_recuperati(pki, monkeypatch):
    base = {tuple(sorted(c["subject"])) for c in auth.build_ssl_context().get_ca_certs()}
    monkeypatch.setattr(certificati, "_INTERMEDI_RECUPERATI", [pki.intermedio_pem])

    con_recuperati = {tuple(sorted(c["subject"])) for c in auth.build_ssl_context().get_ca_certs()}

    assert con_recuperati - base == {tuple(sorted(((("commonName", "Intermedio di prova"),),)))}


async def test_la_sessione_creata_registra_il_proprio_contesto(hass):
    sessione = await auth.async_create_session(hass)
    try:
        assert isinstance(auth._CONTESTI_SSL[sessione], ssl.SSLContext)
    finally:
        await auth.async_chiudi_sessione(sessione)
