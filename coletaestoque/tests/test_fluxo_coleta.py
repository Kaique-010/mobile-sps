"""
Testes de integração do fluxo de coleta de estoque (leitura de etiquetas).

Simula o fluxo real do app mobile:
  1) buscar-produto  (GET)
  2) registrar-leitura (POST)
  3) resumo-coletas  (GET)
  4) atualizar-estoque (POST) -> substitui saldo pelo total coletado

Cobre TANTO o caminho canônico (/coletaestoque/leituras/...)
QUANTO o caminho legado (/coletaestoque/...) para garantir compatibilidade.

Observações de arquitetura (padrão DRF_SPS):
- Os models são managed=False (tabelas legadas), então em teste não há
  tabela real no SQLite em memória. Por isso as querysets são mockadas,
  seguindo o padrão dos testes existentes no projeto.
- O banco é resolvido por get_licenca_db_config (slug); aqui fixamos um
  alias fake ('save1') e conferimos que .using() é chamado corretamente.
- Empresa/Filial são aceitas por X-Empresa/X-Filial E empresa-id/filial-id.
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import override_settings
from rest_framework.test import APITestCase
from rest_framework import status


# Alias de banco "fake" usado nos mocks (não é uma conexão real).
FAKE_DB = "save1"
SLUG = "empresa-teste"

# Prefixos das rotas (canônico e legado), concatenados ao '/api/<slug>/'.
BASE_CANONICO = f"/api/{SLUG}/coletaestoque/leituras/"
BASE_LEGADO = f"/api/{SLUG}/coletaestoque/"


def _fake_produto(codigo="000001", nome="Produto Teste", coba="789", codi_nume="1"):
    """Cria um objeto simples que imita Produtos (evita salvar no banco)."""
    p = MagicMock()
    p.prod_codi = codigo
    p.prod_nome = nome
    p.prod_coba = coba
    p.prod_codi_nume = codi_nume
    return p


def _fake_saldo(quantidade=Decimal("10.00")):
    """Cria um objeto simples que imita SaldoProduto."""
    s = MagicMock()
    s.saldo_estoque = quantidade
    return s


class TestFluxoColetaEstoque(APITestCase):
    """Fluxo ponta a ponta com models/querysets mockados."""

    @override_settings(DEBUG=True)
    def setUp(self):
        # Sempre resolve para o banco fake do tenant.
        self.patcher_db = patch(
            "coletaestoque.REST.views.get_licenca_db_config",
            return_value=FAKE_DB,
        )
        self.patcher_db.start()
        self.addCleanup(self.patcher_db.stop)

        # Headers padrão do app (empresa 1 / filial 2).
        self.headers = {
            "HTTP_X_EMPRESA": "1",
            "HTTP_X_FILIAL": "2",
        }

    # ------------------------------------------------------------------ #
    # 1) buscar-produto
    # ------------------------------------------------------------------ #
    @patch("coletaestoque.REST.views.SaldoProduto")
    @patch("coletaestoque.REST.views.Produtos")
    def test_buscar_produto_encontra_e_retorna_saldo(self, Produtos, SaldoProduto):
        Produtos.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_produto()
        )

        saldo_qs = SaldoProduto.objects.using.return_value.filter.return_value
        saldo_qs.first.return_value = _fake_saldo(Decimal("42.00"))

        resp = self.client.get(
            BASE_CANONICO + "buscar-produto/?codigo=789",
            **self.headers,
        )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["prod_codi"], "000001")
        self.assertEqual(resp.data["prod_nome"], "Produto Teste")
        self.assertEqual(resp.data["prod_coba"], "789")
        self.assertEqual(Decimal(str(resp.data["saldo_atual"])), Decimal("42.00"))

        # Confirma que a consulta de saldo foi filtrada pelo banco do tenant
        # e por empresa/filial (não apenas pelo produto).
        SaldoProduto.objects.using.assert_called_with(FAKE_DB)
        filtro_kwargs = (
            SaldoProduto.objects.using.return_value.filter.call_args.kwargs
        )
        self.assertEqual(filtro_kwargs.get("empresa"), "1")
        self.assertEqual(filtro_kwargs.get("filial"), "2")

    @patch("coletaestoque.REST.views.Produtos")
    def test_buscar_produto_sem_codigo_retorna_400(self, Produtos):
        resp = self.client.get(BASE_CANONICO + "buscar-produto/", **self.headers)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Código de barras", resp.data["error"])

    @patch("coletaestoque.REST.views.Produtos")
    def test_buscar_produto_nao_encontrado_retorna_404(self, Produtos):
        Produtos.objects.using.return_value.filter.return_value.first.return_value = None

        resp = self.client.get(
            BASE_CANONICO + "buscar-produto/?codigo=inexistente",
            **self.headers,
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    # ------------------------------------------------------------------ #
    # 2) registrar-leitura
    # ------------------------------------------------------------------ #
    @patch("coletaestoque.REST.views.ColetaEstoque")
    @patch("coletaestoque.REST.views.Produtos")
    def test_registrar_leitura_usa_usuario_do_request(self, Produtos, ColetaEstoque):
        """
        Regressão do bug do 400: quando o app NÃO envia usuario_id,
        o usuário deve vir do request autenticado (request.user.usua_codi).
        """
        Produtos.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_produto()
        )

        # request.user autenticado com usua_codi.
        self.client.force_authenticate(
            user=MagicMock(usua_codi=99, is_authenticated=True)
        )

        # Mock do save do serializer: cria a instância sem tocar no banco.
        with patch(
            "coletaestoque.REST.serializers.ColetaEstoqueSerializer.save"
        ) as save_mock:
            instance = MagicMock()
            instance.id = 1
            instance.cole_prod = "000001"
            instance.cole_quan_lida = Decimal("3.00")
            save_mock.return_value = instance

            resp = self.client.post(
                BASE_CANONICO + "registrar-leitura/",
                {"codigo_barras": "789", "quantidade": 3},
                format="json",
                **self.headers,
            )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)

    @patch("coletaestoque.REST.views.ColetaEstoque")
    @patch("coletaestoque.REST.views.Produtos")
    def test_registrar_leitura_aceita_usuario_id_no_body(self, Produtos, ColetaEstoque):
        """Fallback: se não autenticado, aceita usuario_id no corpo."""
        Produtos.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_produto()
        )

        with patch(
            "coletaestoque.REST.serializers.ColetaEstoqueSerializer.save"
        ) as save_mock:
            save_mock.return_value = MagicMock(id=1)

            resp = self.client.post(
                BASE_CANONICO + "registrar-leitura/",
                {"codigo_barras": "789", "quantidade": 1, "usuario_id": 7},
                format="json",
                **self.headers,
            )

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)

    @patch("coletaestoque.REST.views.ColetaEstoque")
    @patch("coletaestoque.REST.views.Produtos")
    def test_registrar_leitura_sem_usuario_retorna_400_claro(self, Produtos, ColetaEstoque):
        """Sem request.user e sem usuario_id -> 400 com mensagem clara."""
        Produtos.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_produto()
        )

        resp = self.client.post(
            BASE_CANONICO + "registrar-leitura/",
            {"codigo_barras": "789", "quantidade": 1},
            format="json",
            **self.headers,
        )

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Usuário não identificado", resp.data["error"])

    # ------------------------------------------------------------------ #
    # 3) resumo-coletas
    # ------------------------------------------------------------------ #
    @patch("coletaestoque.REST.views.Produtos")
    @patch("coletaestoque.REST.views.ColetaEstoque")
    def test_resumo_coletas_agrupa_por_produto(self, ColetaEstoque, Produtos):
        # Agrupamento simulado
        ColetaEstoque.objects.using.return_value.filter.return_value.values.return_value.annotate.return_value = [
            {"cole_prod": "000001", "total_coletado": Decimal("5.00"), "total_leituras": 2},
        ]
        Produtos.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_produto()
        )

        resp = self.client.get(BASE_CANONICO + "resumo-coletas/", **self.headers)

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn("resumo", resp.data)
        self.assertEqual(len(resp.data["resumo"]), 1)
        self.assertEqual(resp.data["resumo"][0]["cole_prod__prod_codi"], "000001")
        self.assertEqual(
            Decimal(str(resp.data["resumo"][0]["total_coletado"])), Decimal("5.00")
        )

    # ------------------------------------------------------------------ #
    # 4) atualizar-estoque (ajuste/inventário)
    # ------------------------------------------------------------------ #
    @patch("coletaestoque.REST.views.SaldoProduto")
    @patch("coletaestoque.REST.views.ColetaEstoque")
    def test_atualizar_estoque_substitui_saldo(self, ColetaEstoque, SaldoProduto):
        """
        O ajuste SUBSTITUI o saldo pelo total coletado (inventário),
        e marca as coletas como processadas.
        """
        # Coletas agrupadas (queryset.values(...).annotate(...))
        coletas_qs = ColetaEstoque.objects.using.return_value.filter.return_value
        coletas_qs.values.return_value.annotate.return_value = [
            {"cole_prod": "000001", "total_coletado": Decimal("8.00")},
        ]
        coletas_qs.update = MagicMock(return_value=3)

        # Saldo existente (created=False) com valor antigo -> deve ser sobrescrito.
        saldo_obj = _fake_saldo(Decimal("100.00"))
        SaldoProduto.objects.using.return_value.get_or_create.return_value = (
            saldo_obj,
            False,
        )

        resp = self.client.post(BASE_CANONICO + "atualizar-estoque/", **self.headers)

        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["produtos_atualizados"][0]["produto"], "000001")
        self.assertEqual(
            Decimal(str(resp.data["produtos_atualizados"][0]["novo_saldo"])),
            Decimal("8.00"),
        )
        # Substituição do saldo (não soma)
        self.assertEqual(saldo_obj.saldo_estoque, Decimal("8.00"))
        saldo_obj.save.assert_called_once_with(using=FAKE_DB)
        # Coletas marcadas como processadas
        coletas_qs.update.assert_called_once()

    @patch("coletaestoque.REST.views.SaldoProduto")
    @patch("coletaestoque.REST.views.ColetaEstoque")
    def test_atualizar_estoque_aceita_get(self, ColetaEstoque, SaldoProduto):
        """Requisito de compatibilidade: atualizar-estoque aceita GET."""
        coletas_qs = ColetaEstoque.objects.using.return_value.filter.return_value
        coletas_qs.values.return_value.annotate.return_value = []
        coletas_qs.update = MagicMock(return_value=0)

        resp = self.client.get(BASE_CANONICO + "atualizar-estoque/", **self.headers)
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["produtos_atualizados"], [])

    # ------------------------------------------------------------------ #
    # 5) Compatibilidade (caminho LEGADO sem 'leituras')
    # ------------------------------------------------------------------ #
    @patch("coletaestoque.REST.views.SaldoProduto")
    @patch("coletaestoque.REST.views.Produtos")
    def test_legado_buscar_produto(self, Produtos, SaldoProduto):
        Produtos.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_produto()
        )
        SaldoProduto.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_saldo()
        )

        resp = self.client.get(BASE_LEGADO + "buscar-produto/?codigo=789", **self.headers)
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)

    @patch("coletaestoque.REST.views.SaldoProduto")
    @patch("coletaestoque.REST.views.ColetaEstoque")
    def test_legado_atualizar_estoque_aceita_post(self, ColetaEstoque, SaldoProduto):
        coletas_qs = ColetaEstoque.objects.using.return_value.filter.return_value
        coletas_qs.values.return_value.annotate.return_value = []
        coletas_qs.update = MagicMock(return_value=0)

        resp = self.client.post(BASE_LEGADO + "atualizar-estoque/", **self.headers)
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)

    def test_rota_legada_e_canonica_apontam_para_mesma_action(self):
        """As actions legadas na raiz não devem colidir com o CRUD {pk}."""
        from django.urls import resolve

        m_can = resolve(BASE_CANONICO + "atualizar-estoque/")
        m_leg = resolve(BASE_LEGADO + "atualizar-estoque/")
        self.assertEqual(m_can.func.actions.get("post"), "atualizar_estoque")
        self.assertEqual(m_leg.func.actions.get("post"), "atualizar_estoque")


class TestHeadersEmpresaFilial(APITestCase):
    """Garante que empresa/filial são lidas de AMBOS os formatos de header."""

    @override_settings(DEBUG=True)
    def setUp(self):
        self.patcher_db = patch(
            "coletaestoque.REST.views.get_licenca_db_config",
            return_value=FAKE_DB,
        )
        self.patcher_db.start()
        self.addCleanup(self.patcher_db.stop)

    @patch("coletaestoque.REST.views.SaldoProduto")
    @patch("coletaestoque.REST.views.Produtos")
    def test_headers_x_empresa_x_filial(self, Produtos, SaldoProduto):
        Produtos.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_produto()
        )
        SaldoProduto.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_saldo()
        )

        self.client.get(
            BASE_CANONICO + "buscar-produto/?codigo=789",
            HTTP_X_EMPRESA="3",
            HTTP_X_FILIAL="4",
        )
        kwargs = SaldoProduto.objects.using.return_value.filter.call_args.kwargs
        self.assertEqual(kwargs.get("empresa"), "3")
        self.assertEqual(kwargs.get("filial"), "4")

    @patch("coletaestoque.REST.views.SaldoProduto")
    @patch("coletaestoque.REST.views.Produtos")
    def test_headers_legado_empresa_id_filial_id(self, Produtos, SaldoProduto):
        Produtos.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_produto()
        )
        SaldoProduto.objects.using.return_value.filter.return_value.first.return_value = (
            _fake_saldo()
        )

        self.client.get(
            BASE_CANONICO + "buscar-produto/?codigo=789",
            HTTP_EMPRESA_ID="5",
            HTTP_FILIAL_ID="6",
        )
        kwargs = SaldoProduto.objects.using.return_value.filter.call_args.kwargs
        self.assertEqual(kwargs.get("empresa"), "5")
        self.assertEqual(kwargs.get("filial"), "6")
