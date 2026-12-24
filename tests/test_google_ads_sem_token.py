"""Google Ads sem token de desenvolvedor (desativado pelo Google em 09/09/2026).

Roda em Windows, macOS e Linux, sem rede e sem conta real: a pasta do usuário é
temporária e qualquer tentativa de abrir conexão derruba o teste.
"""

import contextlib
import importlib.util
import io
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "setup"))

PERFIL = ["vendas", "cpa=80", "cpa"]
AVISO_SO_TOKEN = "o token sozinho não gera relatório"
SKILLS_GOOGLE = ["google-metrics-fetcher", "google-performance-analyzer"]


def _sem_rede(*_args, **_kwargs):
    raise AssertionError("o teste tentou usar a rede")


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        # Path.home() usa HOME no macOS/Linux e USERPROFILE no Windows.
        for patch in (
            mock.patch.dict(os.environ, {"HOME": temp.name, "USERPROFILE": temp.name}),
            mock.patch.object(socket.socket, "connect", _sem_rede),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.config = self.home / ".operacao-ia" / "config"
        self.config.mkdir(parents=True)
        self.env = self.config / "google_ads.env"

    def carregar(self, nome):
        spec = importlib.util.spec_from_file_location("s15_" + nome, str(ROOT / "setup" / (nome + ".py")))
        modulo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(modulo)
        # Prova o isolamento: sem isto o teste escreveria na configuração real.
        self.assertTrue(str(modulo.CONFIG_DIR).startswith(str(self.home)))
        return modulo


class Etapa1Test(Base):
    def setUp(self):
        super().setUp()
        self.chaves = self.carregar("setup_chaves")
        self.perguntas = []

    def rodar(self, argv=()):
        def segredo(prompt):
            self.perguntas.append(prompt)
            return "pular"

        saida = io.StringIO()
        with mock.patch.object(self.chaves, "coletar_gemini", lambda: True), \
                mock.patch.object(self.chaves, "ler_segredo", segredo), \
                mock.patch.object(self.chaves, "ler_resposta", lambda _p: ""), \
                contextlib.redirect_stdout(saida):
            self.assertEqual(self.chaves.main(list(argv)), 0)
        return saida.getvalue()

    def test_nao_pede_nada_do_google(self):
        saida = self.rodar()
        self.assertEqual([p for p in self.perguntas if "Google" in p], [])
        self.assertEqual(len(self.perguntas), 2, "Meta e Cloudflare continuam sendo perguntados")
        self.assertIn("Etapa 4", saida)
        self.assertNotIn("Centro de API", saida)
        self.assertFalse(self.env.exists(), "a Etapa 1 não cria mais configuração de Google")

    def test_valores_salvos_ficam_intactos_e_com_copia_para_a_desinstalacao(self):
        original = "GOOGLE_ADS_DEVELOPER_TOKEN=token-antigo\nSTATUS=connected\n"
        self.env.write_text(original, encoding="utf-8")
        saida = self.rodar()
        self.assertEqual(self.env.read_text(encoding="utf-8"), original)
        self.assertNotIn("token-antigo", saida)
        copias = list(self.config.glob(".s15-backup-google_ads.env-*"))
        self.assertEqual([c.read_text(encoding="utf-8") for c in copias], [original])

    def test_status_funciona_em_cada_estado(self):
        self.assertIn("google_ads: não conectada", self.rodar(["--status"]))
        for estado, texto in (
            ("connected", "conexão registrada"),
            ("pending", "conexão pendente"),
            ("skipped", "opcional — pulada"),
            ("pulado", "opcional — pulada"),
            ("configurado", "não conectada"),
        ):
            with self.subTest(estado=estado):
                self.env.write_text(
                    "GOOGLE_ADS_DEVELOPER_TOKEN=token-antigo\nSTATUS=%s\n" % estado, encoding="utf-8"
                )
                saida = self.rodar(["--status"])
                self.assertIn("google_ads: " + texto, saida)
                self.assertNotIn("toke…", saida)


class AuditoriaTest(Base):
    def test_token_de_desenvolvedor_nao_conta(self):
        audit = self.carregar("setup_audit")
        self.env.write_text(
            "GOOGLE_ADS_DEVELOPER_TOKEN=token-antigo\nSTATUS=configurado\n", encoding="utf-8"
        )
        ok, mensagem = audit.c_google()
        self.assertTrue(ok, "Google Ads nunca bloqueia a auditoria")
        self.assertIn("0 credencial(is)", mensagem)
        self.assertNotIn("token-antigo", mensagem)

    def test_conta_do_pipedream_aparece_sem_expor_o_id(self):
        audit = self.carregar("setup_audit")
        self.env.write_text(
            "GOOGLE_ADS_CUSTOMER_ID=1234567890\n"
            "GOOGLE_ADS_PIPEDREAM_CONTA_LIDA=1234567890\nSTATUS=connected\n",
            encoding="utf-8",
        )
        _, mensagem = audit.c_google()
        self.assertIn("lida pelo Pipedream", mensagem)
        self.assertNotIn("1234567890", mensagem)
        # Trocou de conta ou ficou pendente: o registro antigo não vale mais.
        for conta, estado in (("5555555555", "connected"), ("1234567890", "pending")):
            with self.subTest(conta=conta, estado=estado):
                self.env.write_text(
                    "GOOGLE_ADS_CUSTOMER_ID=%s\n"
                    "GOOGLE_ADS_PIPEDREAM_CONTA_LIDA=1234567890\nSTATUS=%s\n" % (conta, estado),
                    encoding="utf-8",
                )
                self.assertNotIn("lida pelo Pipedream", audit.c_google()[1])


class Etapa4PipedreamTest(Base):
    def setUp(self):
        super().setUp()
        self.pago = self.carregar("setup_pago_meta_google")
        self.instaladas = []
        self.pago.instalar_skill = self.instaladas.append

    def rodar(self, respostas):
        fila = list(respostas)
        self.pago.resposta = lambda _prompt, padrao="": fila.pop(0) if fila else padrao
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            estado = self.pago.executar_google()
        self.assertEqual(fila, [], "sobrou resposta: o fluxo perguntou menos do que deveria")
        return estado, self.pago.ler_env(self.env), saida.getvalue()

    def conectar(self, lida="123-456-7890", perfil=PERFIL):
        return self.rodar(["sim", "123-456-7890", "", "pipedream", lida] + list(perfil))

    def test_conecta_depois_da_leitura_sem_gravar_token(self):
        estado, env, _ = self.conectar()
        self.assertEqual(estado, "connected")
        self.assertEqual(env, {
            "GOOGLE_ADS_PIPEDREAM_CONTA_LIDA": "1234567890",
            "GOOGLE_ADS_CUSTOMER_ID": "1234567890",
            "STATUS": "connected",
        })
        self.assertEqual(self.instaladas, SKILLS_GOOGLE)

    def test_sem_leitura_ou_com_outra_conta_fica_pendente(self):
        for lida in ("", "sim", "999-999-9999", "1234567890x"):
            with self.subTest(lida=lida):
                estado, env, _ = self.conectar(lida, perfil=[])
                self.assertEqual(estado, "pending")
                self.assertEqual(env, {"STATUS": "pending"})
                self.assertEqual(self.instaladas, [])

    def test_mcc_e_gravada_no_caminho_do_pipedream(self):
        _, env, _ = self.rodar(
            ["sim", "123-456-7890", "999-999-9999", "Pipedream", "1234567890"] + PERFIL
        )
        self.assertEqual(env.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID"), "9999999999")
        self.assertNotIn("GOOGLE_ADS_ACCESS_TOKEN", env)
        self.assertEqual(env.get("STATUS"), "connected")

    def test_segunda_execucao_reaproveita_sem_perguntar(self):
        self.conectar()
        estado, env, saida = self.rodar([])
        self.assertEqual(estado, "connected")
        self.assertEqual(env.get("STATUS"), "connected")
        self.assertIn("reaproveitada (pelo Pipedream", saida)
        self.assertNotIn("1234567890", saida)

    def test_trocar_a_conta_no_arquivo_exige_leitura_nova(self):
        self.conectar()
        self.pago.atualizar_env(self.env, {"GOOGLE_ADS_CUSTOMER_ID": "5555555555"})
        self.instaladas.clear()
        estado, _, _ = self.rodar(["sim", "555-555-5555", "", "", ""])
        self.assertEqual(estado, "pending")
        self.assertEqual(self.instaladas, [])

    def test_enter_nao_rebaixa_conexao_ja_comprovada(self):
        # Conectou, mas deixou o perfil para depois: a etapa volta a perguntar.
        self.conectar(perfil=["pular"])
        estado, env, _ = self.rodar(["sim", "123-456-7890", "", "", ""] + PERFIL)
        self.assertEqual(estado, "connected")
        self.assertEqual(env.get("GOOGLE_ADS_PIPEDREAM_CONTA_LIDA"), "1234567890")

    def test_a_palavra_pipedream_nunca_vira_token(self):
        self.assertEqual(self.pago.credencial_google({"GOOGLE_ADS_ACCESS_TOKEN": "pipedream"}), "")
        estado, env, _ = self.rodar(["sim", "123-456-7890", "", "", "pipedream"])
        self.assertEqual(estado, "pending")
        self.assertNotIn("GOOGLE_ADS_REFRESH_TOKEN", env)

    def test_token_antigo_de_acesso_continua_valendo(self):
        estado, env, saida = self.rodar(
            ["sim", "123-456-7890", "", "acesso-de-exemplo", ""] + PERFIL
        )
        self.assertEqual(estado, "connected")
        self.assertEqual(env.get("GOOGLE_ADS_ACCESS_TOKEN"), "acesso-de-exemplo")
        self.assertNotIn("acesso-de-exemplo", saida)

    def test_so_token_avisa_que_o_relatorio_depende_do_pipedream(self):
        for acesso, refresh in (("acesso-de-exemplo", ""), ("", "renovacao-de-exemplo")):
            with self.subTest(acesso=acesso, refresh=refresh):
                if self.env.exists():
                    self.env.unlink()
                if self.pago.GOOGLE_PROFILE.exists():
                    self.pago.GOOGLE_PROFILE.unlink()
                estado, _, saida = self.rodar(["sim", "123-456-7890", "", acesso, refresh] + PERFIL)
                self.assertEqual(estado, "connected")
                self.assertIn(AVISO_SO_TOKEN, saida)
                # Rodar de novo reaproveita a conta e repete o aviso.
                estado, _, saida = self.rodar([])
                self.assertEqual(estado, "connected")
                self.assertIn("reaproveitada", saida)
                self.assertIn(AVISO_SO_TOKEN, saida)
                self.assertNotIn("de-exemplo", saida)

    def test_conta_lida_pelo_pipedream_nao_recebe_o_aviso(self):
        self.assertNotIn(AVISO_SO_TOKEN, self.conectar()[2])
        self.assertNotIn(AVISO_SO_TOKEN, self.rodar([])[2])
        # Ter também um token guardado não muda isso: a leitura já foi comprovada.
        self.pago.atualizar_env(self.env, {"GOOGLE_ADS_ACCESS_TOKEN": "acesso-de-exemplo"})
        self.assertNotIn(AVISO_SO_TOKEN, self.rodar([])[2])

    def test_leitura_de_outra_conta_nao_esconde_o_aviso(self):
        self.conectar()
        self.pago.atualizar_env(self.env, {
            "GOOGLE_ADS_CUSTOMER_ID": "5555555555", "GOOGLE_ADS_ACCESS_TOKEN": "acesso-de-exemplo",
        })
        self.assertIn(AVISO_SO_TOKEN, self.rodar([])[2])


class TextosTest(unittest.TestCase):
    def test_scripts_e_guias_nao_mandam_buscar_o_token(self):
        proibidos = ("Centro de API", "Cole o token de desenvolvedor")
        arquivos = [ROOT / n for n in ("CLAUDE.md", "README.md", "SPEC.md")]
        arquivos += sorted((ROOT / "setup").glob("setup_*.py"))
        for arquivo in arquivos:
            texto = arquivo.read_text(encoding="utf-8")
            for trecho in proibidos:
                self.assertNotIn(trecho, texto, arquivo.name)

    def test_guia_diz_que_token_sozinho_nao_gera_relatorio(self):
        guia = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("o token sozinho não gera relatório", guia)
        self.assertNotIn("pode continuar usando", guia)


if __name__ == "__main__":
    unittest.main()
