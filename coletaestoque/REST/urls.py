from rest_framework.routers import DefaultRouter
from django.urls import path, include
from coletaestoque.REST.views import ColetaEstoqueViewSet

# Registro com prefixo explícito 'leituras' para evitar colisão entre as
# rotas de ação (buscar-produto, registrar-leitura, atualizar-estoque) e a
# rota de detalhe do ModelViewSet ({pk}). Registrar na raiz ('') fazia as
# actions competirem com o padrão /{pk}/ e era fonte de "erro de rota" / 405.
router = DefaultRouter()
router.register(r'leituras', ColetaEstoqueViewSet, basename='coletaestoque')

urlpatterns = [
    path('', include(router.urls)),
]
