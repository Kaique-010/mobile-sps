from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db import transaction
from django.db.models import Q, Sum, Count
from django.utils import timezone

from core.utils import get_licenca_db_config
from Produtos.models import Produtos, SaldoProduto
from coletaestoque.models import ColetaEstoque
from coletaestoque.REST.serializers import ColetaEstoqueSerializer


def _to_int(value, default=None):
    """Converte um valor arbitrário para int de forma segura."""
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


class ColetaEstoqueViewSet(viewsets.ModelViewSet):
    """
    Coleta de estoque (leitura de etiquetas) e ajuste de saldo por inventário.

    Multi-tenant:
    - Banco resolvido via `get_licenca_db_config` (slug da licença).
    - Empresa/Filial lidas de headers (X-Empresa/X-Filial e empresa-id/filial-id)
      com fallback para request.empresa/request.filial injetados pelo
      LicencaMiddleware.
    """

    serializer_class = ColetaEstoqueSerializer

    # ------------------------------------------------------------------ #
    # Helpers de contexto (tenant)
    # ------------------------------------------------------------------ #
    @property
    def banco(self):
        return get_licenca_db_config(self.request)

    def _empresa_filial(self):
        """
        Resolve empresa/filial aceitando AMBOS os formatos de header:
        - X-Empresa / X-Filial (padrão do LicencaMiddleware)
        - empresa-id / filial-id (legado)
        Fallback final para request.empresa/request.filial (middleware) e 1.
        """
        req = self.request
        headers = req.headers

        empresa = _to_int(
            headers.get("X-Empresa")
            or headers.get("empresa-id")
            or headers.get("Empresa-Id")
            or getattr(req, "empresa", None),
            default=1,
        )
        filial = _to_int(
            headers.get("X-Filial")
            or headers.get("filial-id")
            or headers.get("Filial-Id")
            or getattr(req, "filial", None),
            default=1,
        )
        return empresa, filial

    def get_queryset(self):
        empresa, filial = self._empresa_filial()
        return ColetaEstoque.objects.using(self.banco).filter(
            cole_empr=empresa,
            cole_fili=filial,
        )

    def get_serializer_context(self):
        context = super().get_serializer_context()
        empresa, filial = self._empresa_filial()
        context["banco"] = self.banco
        context["empresa_id"] = empresa
        context["filial_id"] = filial
        return context

    # ------------------------------------------------------------------ #
    # Ações
    # ------------------------------------------------------------------ #
    @action(detail=False, methods=["get"], url_path="buscar-produto")
    def buscar_produto(self, request, slug=None):
        """Busca produto por código de barras (prod_coba) e retorna o saldo do tenant."""
        banco = self.banco
        if not banco:
            return Response(
                {"error": "Licença não encontrada."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            codigo_barras = (request.query_params.get("codigo") or "").strip()
            if not codigo_barras:
                return Response(
                    {"error": "Código de barras é obrigatório"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Mesma lógica de tolerância da view de Produtos (com/sem zeros).
            produto = (
                Produtos.objects.using(banco)
                .filter(
                    Q(prod_coba=codigo_barras)
                    | Q(prod_coba=codigo_barras.lstrip("0"))
                    | Q(prod_coba=codigo_barras.zfill(13))
                    | Q(prod_coba__icontains=codigo_barras)
                )
                .first()
            )

            if not produto:
                return Response(
                    {"error": "Produto não encontrado"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            empresa, filial = self._empresa_filial()

            # Saldo deve ser consultado dentro da empresa/filial do tenant.
            saldo = (
                SaldoProduto.objects.using(banco)
                .filter(
                    produto_codigo=produto.prod_codi,
                    empresa=str(empresa),
                    filial=str(filial),
                )
                .first()
            )

            data = {
                "prod_codi": produto.prod_codi,
                "prod_nome": produto.prod_nome,
                "prod_coba": produto.prod_coba,
                "saldo_atual": saldo.saldo_estoque if saldo else 0,
            }
            return Response(data)

        except Exception as e:
            return Response(
                {"detail": f"Erro interno: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(detail=False, methods=["post"], url_path="registrar-leitura")
    def registrar_leitura(self, request, slug=None):
        """Registra uma nova leitura de estoque para o produto informado."""
        try:
            banco = self.banco
            codigo_barras = (request.data.get("codigo_barras") or "").strip()
            quantidade = request.data.get("quantidade", 1)

            if not codigo_barras:
                return Response(
                    {"error": "Código de barras é obrigatório"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # O usuário deve vir do request autenticado; só cai no body se
            # o token/sessão não trouxer o usuário (evita 400 por cole_usua=None).
            usuario_id = (
                getattr(request.user, "usua_codi", None)
                or request.data.get("usuario_id")
            )
            usuario_id = _to_int(usuario_id)
            if not usuario_id:
                return Response(
                    {"error": "Usuário não identificado. Envie usuario_id ou autentique-se."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            produto = (
                Produtos.objects.using(banco)
                .filter(prod_coba=codigo_barras)
                .first()
            )
            if not produto:
                return Response(
                    {"error": "Produto não encontrado"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            empresa, filial = self._empresa_filial()

            data = {
                "cole_prod": produto.prod_codi,
                "cole_quan_lida": quantidade,
                "cole_usua": usuario_id,
                "cole_empr": empresa,
                "cole_fili": filial,
            }

            serializer = self.get_serializer(data=data)
            if serializer.is_valid():
                serializer.save()
                return Response(serializer.data, status=status.HTTP_201_CREATED)

            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        except Exception as e:
            return Response(
                {"detail": f"Erro interno: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(detail=False, methods=["get"], url_path="resumo-coletas")
    def resumo_coletas(self, request, slug=None):
        """Retorna resumo das coletas agrupadas por produto."""
        try:
            banco = self.banco
            empresa, filial = self._empresa_filial()

            coletas = (
                ColetaEstoque.objects.using(banco)
                .filter(cole_empr=empresa, cole_fili=filial)
                .values("cole_prod")
                .annotate(
                    total_coletado=Sum("cole_quan_lida"),
                    total_leituras=Count("id"),
                )
            )

            resumo = []
            for coleta in coletas:
                produto = (
                    Produtos.objects.using(banco)
                    .filter(prod_codi=coleta["cole_prod"])
                    .first()
                )
                if produto:
                    resumo.append(
                        {
                            "cole_prod__prod_codi": produto.prod_codi,
                            "cole_prod__prod_nome": produto.prod_nome,
                            "cole_prod__prod_coba": produto.prod_coba,
                            "total_coletado": coleta["total_coletado"],
                            "total_leituras": coleta["total_leituras"],
                        }
                    )

            resumo.sort(key=lambda x: x["cole_prod__prod_nome"])

            # Response NÃO aceita kwarg 'message'; a mensagem vai no corpo.
            return Response({"resumo": resumo}, status=status.HTTP_200_OK)

        except Exception as e:
            return Response(
                {"detail": f"Erro interno: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(detail=False, methods=["get", "post"], url_path="atualizar-estoque")
    def atualizar_estoque(self, request, slug=None):
        """
        Ajuste geral de estoque por inventário.

        Substitui o saldo de cada produto pelo total coletado (contagem real),
        pois trata-se de um ajuste/contagem de inventário — NÃO soma ao saldo.
        As coletas do tenant são marcadas como processadas ao final.
        Aceita GET e POST para compatibilidade com o app mobile.
        """
        try:
            banco = self.banco
            empresa, filial = self._empresa_filial()

            with transaction.atomic(using=banco):
                # Apenas coletas ainda não processadas do tenant.
                coletas = ColetaEstoque.objects.using(banco).filter(
                    cole_empr=empresa,
                    cole_fili=filial,
                    cole_processado=False,
                )

                resumo_coletas = coletas.values("cole_prod").annotate(
                    total_coletado=Sum("cole_quan_lida"),
                )

                atualizados = []

                for item in resumo_coletas:
                    produto_codigo = item["cole_prod"]
                    quantidade_coletada = item["total_coletado"]

                    # Substitui o saldo pelo total coletado (inventário).
                    saldo, created = SaldoProduto.objects.using(banco).get_or_create(
                        produto_codigo_id=produto_codigo,
                        empresa=str(empresa),
                        filial=str(filial),
                        defaults={"saldo_estoque": quantidade_coletada},
                    )

                    if not created:
                        saldo.saldo_estoque = quantidade_coletada
                        saldo.save(using=banco)

                    atualizados.append(
                        {
                            "produto": produto_codigo,
                            "novo_saldo": quantidade_coletada,
                        }
                    )

                # Marca como processadas apenas as coletas avaliadas.
                coletas.update(
                    cole_processado=True,
                    cole_data_processamento=timezone.now(),
                )

            return Response(
                {
                    "message": f"{len(atualizados)} produtos atualizados",
                    "produtos_atualizados": atualizados,
                },
                status=status.HTTP_200_OK,
            )

        except Exception as e:
            return Response(
                {"detail": f"Erro interno: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
