from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from django.db import models
from django.db.models import Max
from Produtos.models import Produtos, Tabelaprecos
from .utils import get_next_item_number
from Licencas.models import Empresas
from .models import ListaCasamento, ItensListaCasamento
from core.serializers import BancoContextMixin
from Entidades.models import Entidades
import logging

logger = logging.getLogger(__name__)

class ItensListaCasamentoSerializer(BancoContextMixin, serializers.ModelSerializer):
    produto_nome = serializers.SerializerMethodField(read_only=True)
    prod_preco_vista = serializers.SerializerMethodField(read_only=True)
    item_prec = serializers.SerializerMethodField(read_only=True)
    item_item = serializers.IntegerField(read_only=True)
    item_prod = serializers.CharField(max_length=60)
    log_time = serializers.TimeField(read_only=True)
    log_data = serializers.DateField(read_only=True)

    class Meta:
        model = ItensListaCasamento
        fields = '__all__'

    def validate(self, attrs):
        item_pedi = attrs.get('item_pedi', 0)
        if item_pedi != 0:
            raise serializers.ValidationError({"item_pedi": "item_pedi deve ser igual a 0."})
        attrs['item_pedi'] = 0

        item_quan = attrs.get('item_quan', 0)
        if item_quan <= 0:
            raise serializers.ValidationError({"item_quan": "item_quan deve ser maior que 0."})
        attrs['item_quan'] = item_quan
        return attrs

    def get_produto_nome(self, obj):
        produtos_cache = self.context.get('produtos_cache')
        if produtos_cache is not None:
            return produtos_cache.get(f"{obj.item_empr}_{obj.item_prod}")

        banco = self.context.get('banco')
        if not banco:
            return None
        try:
            return (
                Produtos.objects.using(banco)
                .filter(prod_codi=obj.item_prod, prod_empr=obj.item_empr)
                .values_list('prod_nome', flat=True)
                .first()
            )
        except Exception as e:
            logger.warning(f"Erro ao buscar produto {obj.item_prod} empresa {obj.item_empr}: {e}")
            return None

    def get_prod_preco_vista(self, obj):
        precos_cache = self.context.get('precos_cache')
        if precos_cache is not None:
            return precos_cache.get(f"{obj.item_empr}_{obj.item_prod}", 0.00)

        banco = self.context.get('banco')
        if not banco:
            return 0.00
        try:
            preco = (
                Tabelaprecos.objects.using(banco)
                .filter(tabe_prod=obj.item_prod, tabe_empr=obj.item_empr)
                .values('tabe_avis', 'tabe_prco')
                .first()
            )
            if preco:
                return float(preco['tabe_avis'] or preco['tabe_prco'] or 0.00)
            return 0.00
        except Exception as e:
            logger.warning(f"Erro ao buscar preço produto {obj.item_prod} empresa {obj.item_empr}: {e}")
            return 0.00

    def get_item_prec(self, obj):
        return self.get_prod_preco_vista(obj)

    def create(self, validated_data):
        banco = self.context.get('banco')
        if not banco:
            return None
        item_empr = validated_data['item_empr']
        item_fili = validated_data['item_fili']
        item_list = validated_data['item_list']
        validated_data['item_item'] = get_next_item_number(item_empr, item_fili, item_list, banco)
        return ItensListaCasamento.objects.using(banco).create(**validated_data)


class ListaCasamentoSerializer(BancoContextMixin, serializers.ModelSerializer):
    itens = serializers.SerializerMethodField()
    cliente_nome = serializers.SerializerMethodField()
    empresa_nome = serializers.SerializerMethodField()

    class Meta:
        model = ListaCasamento
        fields = '__all__'

    def get_itens(self, obj):
        itens_cache = self.context.get('itens_cache')
        if itens_cache is not None:
            key = f"{obj.list_empr}_{obj.list_fili}_{obj.list_codi}"
            itens = itens_cache.get(key, [])
            return ItensListaCasamentoSerializer(itens, many=True, context=self.context).data

        banco = self.context.get('banco')
        if not banco:
            return []
        itens = ItensListaCasamento.objects.using(banco).filter(
            item_empr=obj.list_empr,
            item_fili=obj.list_fili,
            item_list=obj.list_codi,
        )
        return ItensListaCasamentoSerializer(itens, many=True, context=self.context).data

    def get_cliente_nome(self, obj):
        entidades_cache = self.context.get('entidades_cache')
        if entidades_cache is not None:
            return entidades_cache.get(obj.list_noiv_id)

        banco = self.context.get('banco')
        if not banco or obj.list_noiv_id is None:
            return None
        try:
            return (
                Entidades.objects.using(banco)
                .filter(enti_clie=obj.list_noiv_id)
                .values_list('enti_nome', flat=True)
                .first()
            )
        except Exception as e:
            logger.warning(f"Erro ao buscar noiva {obj.list_noiv_id}: {e}")
            return None

    def get_empresa_nome(self, obj):
        empresas_cache = self.context.get('empresas_cache')
        if empresas_cache is not None:
            return empresas_cache.get(obj.list_empr)

        banco = self.context.get('banco')
        if not banco or obj.list_empr is None:
            return None
        try:
            return (
                Empresas.objects.using(banco)
                .filter(empr_codi=obj.list_empr)
                .values_list('empr_nome', flat=True)
                .first()
            )
        except Exception as e:
            logger.warning(f"Erro ao buscar empresa {obj.list_empr}: {e}")
            return None

    def validate(self, data):
        obrigatorios = ['list_noiv', 'list_data']
        erros = {
            campo: ['Este campo é obrigatório.']
            for campo in obrigatorios
            if not data.get(campo)
        }
        if erros:
            raise ValidationError(erros)
        return data

    def create(self, validated_data):
        banco = self.context.get('banco')
        if not banco:
            raise serializers.ValidationError("Banco não encontrado")
        if not validated_data.get('list_codi'):
            list_codi = ListaCasamento.objects.using(banco).aggregate(Max('list_codi'))['list_codi__max'] or 0
            validated_data['list_codi'] = list_codi + 1
        return ListaCasamento.objects.using(banco).create(**validated_data)