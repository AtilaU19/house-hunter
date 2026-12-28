"""Interactive wizard: asks questions in the terminal and writes a search file.

The wizard never overwrites a file and never touches the network. It asks in
pt-BR or English, checks each answer as it comes, and writes the file only
after the person confirms. The file is written to a temporary name first and
checked with the same loader the searches use; only a valid file gets the
real name.
"""

from __future__ import annotations

import math
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

from househunter.collectors import supports_mode
from househunter.config import (
    PROPERTY_TYPES,
    SCORE_CRITERIA,
    USUAL_CRITERIA,
    ConfigError,
    Region,
    load_config,
    load_region,
)
from househunter.places import name_key


class WizardError(Exception):
    """The wizard stopped: the file exists, the answers were refused, or it was cancelled."""


# A ceiling below these is a slip ("1.5" for 1.500), not a budget.
MIN_RENT = 100.0
MIN_PRICE = 1000.0

# Marks a question that has no default: an empty answer is refused.
_REQUIRED = object()

# Keys of the texts are the same in every language (a test checks it).
_PT: dict[str, str] = {
    "intro": (
        "Vou fazer algumas perguntas para montar o arquivo de busca. Enter (vazio) usa o "
        "valor entre [colchetes]. Digite ? para ajuda."
    ),
    "cancelled": "Cancelado. Nada foi gravado.",
    "exists": "{path} já existe. O assistente nunca sobrescreve um arquivo; escolha outro nome.",
    "no_folder": "A pasta {path} não existe.",
    "no_regions": (
        "Nenhum arquivo de região em {path}. Coloque um, como config/regions/porto_alegre.yaml."
    ),
    "bad_regions": "Os arquivos de região têm problemas:\n{problems}",
    "bad_language": "Idioma desconhecido: {language}. Use pt-BR ou en.",
    "invalid": "Resposta inválida: {reason}. Tente de novo.",
    "err_required": "a resposta é obrigatória",
    "err_number": "escreva um número, como 1.500 ou 1.500,50",
    "err_comma": "use ponto para milhar e vírgula para centavos, como 1.500 ou 1.500,50",
    "err_int": "escreva um número inteiro",
    "err_min": "deve ser pelo menos {value}",
    "err_gte": "não pode ser menor que {value}",
    "err_lte": "não pode ser maior que {value}",
    "err_range": "deve estar entre 0 e 100",
    "err_positive": "deve ser maior que zero",
    "err_yes_no": "responda s (sim) ou n (não)",
    "err_mode": "responda 1 (aluguel) ou 2 (compra)",
    "err_choice": "responda com um número da lista",
    "err_type": "tipo desconhecido: {name}. Use números ou nomes: {types}",
    "err_site": "{name} não é um site desta região",
    "err_coords": "escreva latitude e longitude, como -30.03, -51.22",
    "err_outside": "o ponto está fora da região ({region})",
    "err_name_taken": "{name} já foi usado",
    "err_excluded": "{name} está em um nível de bairros; não pode ser excluído",
    "err_sheet": "escreva o id da planilha ou o link completo",
    "err_importance": "escreva um número de 0 a 5",
    "all_zero": "Todas as importâncias estão em zero. Dê pelo menos um valor acima de zero.",
    "q_mode": "Tipo de busca: 1 = aluguel, 2 = compra",
    "h_mode": (
        "Aluguel usa o total mensal; compra usa o preço de venda e compara o preço por m² "
        "com o bairro."
    ),
    "q_region_number": "Região (número)",
    "q_region": "Regiões disponíveis:",
    "h_region": "A região define os bairros, as camadas de enchente e os sites.",
    "region_only": "Região: {name} (a única disponível).",
    "q_name": "Nome da busca",
    "h_name": "Um nome para esta busca, mostrado na planilha.",
    "name_default_rent": "Aluguel em {city}",
    "name_default_buy": "Compra em {city}",
    "q_budget_rent": (
        "Teto mensal em R$: aluguel + condomínio + IPTU + taxas (obrigatório, sem padrão)"
    ),
    "h_budget_rent": (
        "O total que você pode pagar por mês, em reais. Ex.: 1.500. Não há valor padrão."
    ),
    "q_max_price": "Preço máximo de venda em R$ (obrigatório, sem padrão)",
    "h_max_price": ("O maior preço, sem vaga de garagem. Ex.: 310.000. Não há valor padrão."),
    "q_max_price_parking": "Teto maior se tiver vaga (vazio = nenhum)",
    "h_max_price_parking": (
        "Vale só quando o anúncio informa vaga. Não pode ser menor que o preço máximo."
    ),
    "q_max_condo": "Condomínio máximo em R$ (vazio = sem limite)",
    "h_max_condo": (
        "Condomínio acima deste valor falha, salvo pela exceção abaixo. 0 aceita só imóvel "
        "sem condomínio."
    ),
    "q_condo_exc": "Teto de exceção do condomínio (vazio = nenhum)",
    "h_condo_exc": (
        "Acima do condomínio máximo e até este valor, passa com vaga ou com o desconto abaixo."
    ),
    "q_condo_exc_disc": "Desconto mínimo (%) para a exceção do condomínio (vazio = nenhum)",
    "h_condo_exc_disc": (
        "Desconto contra a referência do bairro que basta para passar na exceção."
    ),
    "q_min_disc": "Desconto mínimo (%) contra o bairro (vazio = sem limite)",
    "h_min_disc": "Desconto = 1 - (preço por m² / referência por m² do bairro), em porcentagem.",
    "q_min_disc_parking": "Desconto mínimo (%) quando tem vaga (vazio = nenhum)",
    "h_min_disc_parking": "Precisa ser igual ou menor que o desconto mínimo acima.",
    "q_price_ref": "Usar vendas reais da cidade como referência de preço? (s/n)",
    "h_price_ref": ("s: vendas reais (ITBI) dos últimos meses. n: os anúncios ativos da região."),
    "q_min_bed": "Dormitórios mínimos",
    "h_min_bed": "Quartos de dormir, lidos do texto de cada anúncio.",
    "q_min_bath": "Banheiros mínimos",
    "h_min_bath": "Número de banheiros, lido do anúncio.",
    "q_min_area": "Área mínima em m² (vazio = sem limite)",
    "h_min_area": "Área útil mínima. Ex.: 50.",
    "q_types": "Tipos de imóvel: números ou nomes, separados por vírgula",
    "types_list": "1 = apartamento, 2 = casa, 3 = studio (kitnet), 4 = cobertura, 5 = outro",
    "h_types": "Escolha um ou mais. Ex.: 1 ou apartamento, casa.",
    "q_parking": "Exigir vaga de garagem? (s/n)",
    "h_parking": "Sim: anúncios sem vaga falham; os que não informam ficam a confirmar.",
    "q_place_add": "Adicionar um lugar que importa, como trabalho, escola ou hospital? (s/n)",
    "h_place_add": "Os lugares medem a distância ou o acesso de transporte até você.",
    "q_place_name": "Nome do lugar",
    "h_place_name": "Um nome curto, como você o chama.",
    "q_place_coords": "Coordenadas: latitude, longitude",
    "h_place_coords": (
        "No Google Maps, clique com o botão direito no ponto e clique nos números. "
        "Cole assim: -30.03, -51.22"
    ),
    "q_place_straight": "Distância máxima em linha reta, em km",
    "h_place_straight": "Distância em linha reta até o lugar; vale sem transporte ou além dele.",
    "q_place_direct": "Aceitar linha direta de ônibus, sem baldeação? (s/n)",
    "h_place_direct": (
        "Ônibus direto até o lugar; a caminhada até o ponto em cada ponta é estimada."
    ),
    "q_place_walk": "Caminhada máxima até o ponto de ônibus, em metros",
    "h_place_walk": "Distância a pé de casa até o ponto de ônibus.",
    "q_place_minutes": "Tempo máximo porta a porta, em minutos (vazio = sem limite)",
    "h_place_minutes": "Tempo estimado de casa até o lugar.",
    "q_place_required": "Obrigatório? (s = o imóvel precisa chegar; n = só conta na nota)",
    "h_place_required": "Obrigatório: imóvel que não chega ao lugar é reprovado.",
    "q_tier_names": "Bairros do nível {label}, separados por vírgula (vazio = parar)",
    "h_tier_names": "Nomes como na lista da prefeitura; acentos e maiúsculas não importam.",
    "q_only_listed": "Só estes bairros? (s/n)",
    "h_only_listed": (
        "s: quem estiver fora de todos eles falha. n: os outros bairros entram num último nível."
    ),
    "label_other": "Outros",
    "q_excluded": "Bairros a excluir, separados por vírgula (vazio = nenhum)",
    "h_excluded": "Imóveis nesses bairros falham. Eles não podem estar em nenhum nível.",
    "q_flood_use": "Usar o critério de enchente? (s/n)",
    "h_flood_use": "Mede a distância das áreas alagadas e dos cenários de enchente que escolher.",
    "flood_intro": "Mapas desta região (* = os usados quando não se escolhe):",
    "q_flood_maps": "Mapas, números separados por vírgula (vazio = os com *; todos = todos)",
    "h_flood_maps": "Cada mapa é uma cheia que aconteceu ou um cenário. Escolha os que importam.",
    "q_flood_dist": "Distância mínima em metros de: {layer}",
    "h_flood_dist": "0 = basta estar fora da área. Vazio usa o padrão da região.",
    "q_flood_required": "Eliminar imóveis mais perto que isso? (s/n)",
    "h_flood_required": "n = o mapa não elimina ninguém, só conta nos pontos de enchente.",
    "q_importance": "Importância de: {desc} (0 a 5)",
    "h_importance": "0 = ignorar, 5 = o mais importante. Os pontos são divididos para somar 100.",
    "crit_budget": "orçamento: quão abaixo do teto fica o valor",
    "crit_flood": "enchente: quão longe fica dos mapas escolhidos",
    "crit_neighborhood": "bairro: a posição do bairro nos níveis de prioridade",
    "crit_access": "acesso: chegar ao lugar que importa, perto ou de ônibus direto",
    "crit_price_per_m2": "preço por m²: comparado com a referência do bairro",
    "crit_parking": "vaga de garagem",
    "crit_extra_bathroom": "segundo banheiro",
    "crit_elevator_or_low_floor": "elevador ou andar baixo",
    "crit_discount": "desconto: quanto o preço por m² fica abaixo da referência do bairro",
    "crit_condo_fee": "condomínio: quão baixo é o valor do condomínio",
    "crit_condition": "estado do imóvel: reforma e conservação",
    "skipped": "Critérios deixados de fora: {names}",
    "skip_access": "acesso (nenhum lugar cadastrado)",
    "skip_condo": "condomínio (sem condomínio máximo)",
    "skip_flood": "enchente (nenhum mapa escolhido)",
    "extras_intro": "Outros critérios que também podem contar pontos:",
    "q_extras": "Critérios a acrescentar, números separados por vírgula (vazio = nenhum)",
    "h_extras": "São mais usados no outro tipo de busca, mas funcionam nos dois.",
    "skip_neighborhood": "bairro (nenhum bairro nomeado)",
    "q_sites": "Sites, números ou nomes, separados por vírgula (vazio ou todos = todos)",
    "sites_intro": "Sites desta região:",
    "sites_left_out": "Ainda não coletados neste tipo de busca: {names}",
    "no_site": (
        "Nenhum site de {region} é coletado neste tipo de busca ainda. Acrescente um em "
        "'sources' no arquivo da região."
    ),
    "all_word": "todos",
    "h_sites": "Só os sites listados para esta região. Escolha um ou mais.",
    "q_sheet": "Planilha Google: link ou id (vazio = nenhuma)",
    "h_sheet": "Opcional. Cole o link completo da planilha ou só o id. Vazio deixa de fora.",
    "q_confirm": "Gravar este arquivo? (s/n)",
    "h_confirm": "s grava o arquivo; n cancela e não grava nada.",
    "summary_title": "Resumo",
    "lab_mode": "Tipo",
    "lab_region": "Região",
    "lab_name": "Nome",
    "lab_budget": "Teto",
    "lab_filters": "Filtros",
    "lab_flood": "Enchente",
    "lab_places": "Lugares",
    "f_types": "tipos {value}",
    "f_min_bedrooms": "{value}+ dormitórios",
    "f_min_bathrooms": "{value}+ banheiros",
    "f_min_area_m2": "{value}+ m²",
    "f_require_parking": "vaga obrigatória",
    "f_max_price_with_parking": "até R$ {value} com vaga",
    "f_max_condo_fee": "condomínio até R$ {value}",
    "f_max_condo_fee_exception": "condomínio de exceção até R$ {value}",
    "f_condo_fee_exception_discount_pct": "exceção com {value}% de desconto",
    "f_min_discount_pct": "desconto de {value}% ou mais",
    "f_min_discount_pct_with_parking": "desconto de {value}% ou mais com vaga",
    "flood_from": "{value} m de {layer}",
    "flood_score_only": " (só pontua)",
    "flood_off": "sem critério de enchente",
    "lab_tiers": "Bairros",
    "lab_weights": "Pesos",
    "lab_sites": "Sites",
    "lab_sheet": "Planilha",
    "lab_file": "Arquivo",
    "mode_rent": "aluguel",
    "mode_buy": "compra",
    "budget_rent": "até R$ {value} por mês",
    "budget_buy": "até R$ {value} de preço de venda",
    "none_word": "nenhum",
    "tab_rent": "Imóveis (House Hunter)",
    "tab_buy": "Compra (House Hunter)",
    "yes_letter": "s",
    "no_letter": "n",
    "header": (
        "# Busca criada pelo assistente do House Hunter.\n"
        "# Este arquivo é pessoal. O git ignora config/local*.yaml: guarde-o com esse nome.\n"
    ),
    "done": "Arquivo gravado: {path}",
    "invalid_config": "O arquivo não passaria na validação; nada foi gravado:\n{problems}",
}

_EN: dict[str, str] = {
    "intro": (
        "I will ask a few questions to build the search file. An empty answer takes the "
        "value in [brackets]. Type ? for help."
    ),
    "cancelled": "Cancelled. Nothing was written.",
    "exists": "{path} already exists. The wizard never overwrites a file; choose another name.",
    "no_folder": "The folder {path} does not exist.",
    "no_regions": ("No region file in {path}. Add one, such as config/regions/porto_alegre.yaml."),
    "bad_regions": "The region files have problems:\n{problems}",
    "bad_language": "Unknown language: {language}. Use pt-BR or en.",
    "invalid": "Invalid answer: {reason}. Try again.",
    "err_required": "an answer is required",
    "err_number": "write a number, such as 1500 or 1500.5",
    "err_comma": "write it without a thousands comma, such as 1500 or 1500.5",
    "err_int": "write a whole number",
    "err_min": "must be at least {value}",
    "err_gte": "must not be lower than {value}",
    "err_lte": "must not be higher than {value}",
    "err_range": "must be between 0 and 100",
    "err_positive": "must be greater than zero",
    "err_yes_no": "answer y (yes) or n (no)",
    "err_mode": "answer 1 (rent) or 2 (buy)",
    "err_choice": "answer with a number from the list",
    "err_type": "unknown type: {name}. Use numbers or names: {types}",
    "err_site": "{name} is not a site of this region",
    "err_coords": "write latitude and longitude, such as -30.03, -51.22",
    "err_outside": "the point is outside the region ({region})",
    "err_name_taken": "{name} is already used",
    "err_excluded": "{name} is in a neighborhood tier; it cannot be excluded",
    "err_sheet": "write the spreadsheet id or its full link",
    "err_importance": "write a number from 0 to 5",
    "all_zero": "All importances are zero. Give at least one criterion a value above zero.",
    "q_mode": "Search type: 1 = rent, 2 = buy",
    "h_mode": (
        "Rent uses the monthly total; buy uses the asking price and compares the price per m² "
        "with the neighborhood."
    ),
    "q_region_number": "Region (number)",
    "q_region": "Available regions:",
    "h_region": "The region sets the neighborhoods, the flood layers and the sites.",
    "region_only": "Region: {name} (the only one available).",
    "q_name": "Search name",
    "h_name": "A name for this search, shown in the sheet.",
    "name_default_rent": "Rent in {city}",
    "name_default_buy": "Purchase in {city}",
    "q_budget_rent": (
        "Monthly ceiling in R$: rent + condo fee + property tax + fees (required, no default)"
    ),
    "h_budget_rent": (
        "The most you can pay per month, in reais. Example: 1500. There is no default."
    ),
    "q_max_price": "Maximum asking price in R$ (required, no default)",
    "h_max_price": "The highest price, without a parking space. Example: 310000. No default.",
    "q_max_price_parking": "Higher ceiling when there is a parking space (empty = none)",
    "h_max_price_parking": (
        "Applies only when the listing states a parking space. Must not be lower than the "
        "maximum price."
    ),
    "q_max_condo": "Maximum condo fee in R$ (empty = no limit)",
    "h_max_condo": (
        "A condo fee above this value fails, unless the exception below applies. 0 accepts "
        "only homes without one."
    ),
    "q_condo_exc": "Condo fee exception ceiling (empty = none)",
    "h_condo_exc": (
        "Above the maximum condo fee and up to this value, it passes with a parking space or "
        "with the discount below."
    ),
    "q_condo_exc_disc": "Minimum discount (%) for the condo fee exception (empty = none)",
    "h_condo_exc_disc": "The discount against the neighborhood reference that is enough.",
    "q_min_disc": "Minimum discount (%) against the neighborhood (empty = no limit)",
    "h_min_disc": "Discount = 1 - (price per m² / neighborhood reference per m²), in percent.",
    "q_min_disc_parking": "Minimum discount (%) when there is a parking space (empty = none)",
    "h_min_disc_parking": "Must be equal to or lower than the minimum discount above.",
    "q_price_ref": "Use the city's real sales as the price reference? (y/n)",
    "h_price_ref": "y: real sales (ITBI) from recent months. n: the region's active listings.",
    "q_min_bed": "Minimum bedrooms",
    "h_min_bed": "Bedrooms, read from the text of each listing.",
    "q_min_bath": "Minimum bathrooms",
    "h_min_bath": "Number of bathrooms, read from the listing.",
    "q_min_area": "Minimum area in m² (empty = no limit)",
    "h_min_area": "Minimum usable area. Example: 50.",
    "q_types": "Property types: numbers or names, separated by commas",
    "types_list": "1 = apartment, 2 = house, 3 = studio, 4 = penthouse, 5 = other",
    "h_types": "Pick one or more. Example: 1 or apartment, house.",
    "q_parking": "Require a parking space? (y/n)",
    "h_parking": "Yes: listings without one fail; those that do not say stay to confirm.",
    "q_place_add": "Add a place that matters, such as work, school or a hospital? (y/n)",
    "h_place_add": "Places measure the distance or the transit access from your home.",
    "q_place_name": "Place name",
    "h_place_name": "A short name, as you call it.",
    "q_place_coords": "Coordinates: latitude, longitude",
    "h_place_coords": (
        "In Google Maps, right-click the point and click the numbers. Paste them like: "
        "-30.03, -51.22"
    ),
    "q_place_straight": "Maximum straight-line distance, in km",
    "h_place_straight": (
        "Straight-line distance to the place; it applies without transit or in addition to it."
    ),
    "q_place_direct": "Accept a direct bus line, with no transfer? (y/n)",
    "h_place_direct": "A direct bus to the place; the walk to the stop at each end is estimated.",
    "q_place_walk": "Maximum walk to the bus stop, in meters",
    "h_place_walk": "Walking distance from home to the bus stop.",
    "q_place_minutes": "Maximum door-to-door time, in minutes (empty = no limit)",
    "h_place_minutes": "Estimated time from home to the place.",
    "q_place_required": (
        "Required? (y = the listing must reach it; n = it only counts in the score)"
    ),
    "h_place_required": "Required: a listing that cannot reach the place fails.",
    "q_tier_names": "Neighborhoods of tier {label}, separated by commas (empty = stop)",
    "h_tier_names": "Names as in the city's list; accents and capitals do not matter.",
    "q_only_listed": "Only these neighborhoods? (y/n)",
    "h_only_listed": (
        "y: a listing outside all of them fails. n: other neighborhoods go into a last tier."
    ),
    "label_other": "Other",
    "q_excluded": "Neighborhoods to exclude, separated by commas (empty = none)",
    "h_excluded": "Listings in these neighborhoods fail. They cannot be in any tier.",
    "q_flood_use": "Use the flood criterion? (y/n)",
    "h_flood_use": "Measures the distance from the flooded areas and flood scenarios you choose.",
    "flood_intro": "Maps of this region (* = the ones used when none is chosen):",
    "q_flood_maps": "Maps, numbers separated by commas (empty = the ones with *; all = all)",
    "h_flood_maps": "Each map is a flood that happened or a scenario. Choose the ones that matter.",
    "q_flood_dist": "Minimum distance in meters from: {layer}",
    "h_flood_dist": "0 = being outside the area is enough. Empty uses the region's default.",
    "q_flood_required": "Drop listings closer than that? (y/n)",
    "h_flood_required": "n = the map drops nothing, it only counts in the flood points.",
    "q_importance": "Importance of: {desc} (0 to 5)",
    "h_importance": "0 = ignore, 5 = the most important. The points are split to add up to 100.",
    "crit_budget": "budget: how far below your ceiling the amount is",
    "crit_flood": "flood: how far it is from the chosen maps",
    "crit_neighborhood": "neighborhood: the neighborhood's priority tier",
    "crit_access": "access: reaching a place that matters, close or by a direct bus",
    "crit_price_per_m2": "price per m²: compared with the neighborhood reference",
    "crit_parking": "parking space",
    "crit_extra_bathroom": "second bathroom",
    "crit_elevator_or_low_floor": "elevator or low floor",
    "crit_discount": "discount: how far the price per m² is below the neighborhood reference",
    "crit_condo_fee": "condo fee: how low the condo fee is",
    "crit_condition": "condition: renovation and upkeep",
    "skipped": "Criteria left out: {names}",
    "skip_access": "access (no place added)",
    "skip_condo": "condo fee (no maximum condo fee)",
    "skip_flood": "flood (no map chosen)",
    "extras_intro": "Other criteria that can count points too:",
    "q_extras": "Criteria to add, numbers separated by commas (empty = none)",
    "h_extras": "They are more common in the other type of search, but work in both.",
    "skip_neighborhood": "neighborhood (no neighborhood named)",
    "q_sites": "Sites, numbers or names, separated by commas (empty or all = all)",
    "sites_intro": "Sites of this region:",
    "sites_left_out": "Not collected in this type of search yet: {names}",
    "no_site": (
        "No site of {region} is collected in this type of search yet. Add one to 'sources' in "
        "the region file."
    ),
    "all_word": "all",
    "h_sites": "Only the sites listed for this region. Pick one or more.",
    "q_sheet": "Google Sheet: link or id (empty = none)",
    "h_sheet": "Optional. Paste the full spreadsheet link or only its id. Empty leaves it out.",
    "q_confirm": "Write this file? (y/n)",
    "h_confirm": "y writes the file; n cancels and writes nothing.",
    "summary_title": "Summary",
    "lab_mode": "Type",
    "lab_region": "Region",
    "lab_name": "Name",
    "lab_budget": "Ceiling",
    "lab_filters": "Filters",
    "lab_flood": "Flood",
    "lab_places": "Places",
    "f_types": "types {value}",
    "f_min_bedrooms": "{value}+ bedrooms",
    "f_min_bathrooms": "{value}+ bathrooms",
    "f_min_area_m2": "{value}+ m²",
    "f_require_parking": "parking required",
    "f_max_price_with_parking": "up to R$ {value} with parking",
    "f_max_condo_fee": "condo fee up to R$ {value}",
    "f_max_condo_fee_exception": "condo fee exception up to R$ {value}",
    "f_condo_fee_exception_discount_pct": "exception with a {value}% discount",
    "f_min_discount_pct": "discount of {value}% or more",
    "f_min_discount_pct_with_parking": "discount of {value}% or more with parking",
    "flood_from": "{value} m from {layer}",
    "flood_score_only": " (score only)",
    "flood_off": "no flood criterion",
    "lab_tiers": "Neighborhoods",
    "lab_weights": "Weights",
    "lab_sites": "Sites",
    "lab_sheet": "Sheet",
    "lab_file": "File",
    "mode_rent": "rent",
    "mode_buy": "buy",
    "budget_rent": "up to R$ {value} per month",
    "budget_buy": "up to R$ {value} asking price",
    "none_word": "none",
    "tab_rent": "Rentals (House Hunter)",
    "tab_buy": "Purchase (House Hunter)",
    "yes_letter": "y",
    "no_letter": "n",
    "header": (
        "# Search file made by the House Hunter wizard.\n"
        "# This file is personal. git ignores config/local*.yaml: keep it under that name.\n"
    ),
    "done": "File written: {path}",
    "invalid_config": "The file would not pass the checks; nothing was written:\n{problems}",
}

TEXTS: dict[str, dict[str, str]] = {"pt-BR": _PT, "en": _EN}

_YES = ("s", "sim", "y", "yes")
_NO = ("n", "não", "nao", "no")
_MODES = {"1": "rent", "rent": "rent", "aluguel": "rent", "2": "buy", "buy": "buy", "compra": "buy"}
# Property type names: the canonical name and the Portuguese words people write.
_TYPE_NAMES = {
    "apartment": "apartment",
    "apartamento": "apartment",
    "apto": "apartment",
    "house": "house",
    "casa": "house",
    "studio": "studio",
    "kitnet": "studio",
    "kitinete": "studio",
    "penthouse": "penthouse",
    "cobertura": "penthouse",
    "other": "other",
    "outro": "other",
}


class _Invalid(Exception):
    """An answer that cannot be used. ``key`` names the reason text."""

    def __init__(self, key: str, **values: Any):
        super().__init__(key)
        self.key = key
        self.values = values


# --- parsing of single answers -------------------------------------------------------


def _parse_number(raw: str) -> float:
    """Brazilian or plain numbers: "2.750", "2750", "2.750,50", "R$ 2.750", "2,5", "2.5".

    A dot followed by exactly three digits in every group is a thousands separator;
    a comma is the decimal separator. Coordinates use _parse_coordinates instead."""
    text = re.sub(r"R\$", "", raw, flags=re.IGNORECASE).replace(" ", "").replace("\u00a0", "")
    if re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+(,\d+)?", text):
        text = text.replace(".", "")
    if re.fullmatch(r"[+-]?\d+,\d{3}", text):
        raise _Invalid("err_comma")  # "310,000": thousands or decimals? not guessed
    if re.fullmatch(r"[+-]?\d+,\d+", text):
        text = text.replace(",", ".")
    if not re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
        raise _Invalid("err_number")
    value = float(text)
    if not math.isfinite(value):
        raise _Invalid("err_number")
    return value


def _parse_yes_no(raw: str) -> bool:
    key = raw.strip().casefold()
    if key in _YES:
        return True
    if key in _NO:
        return False
    raise _Invalid("err_yes_no")


def _positive(raw: str) -> float:
    value = _parse_number(raw)
    if value <= 0:
        raise _Invalid("err_positive")
    return value


def _non_negative(raw: str) -> float:
    value = _parse_number(raw)
    if value < 0:
        raise _Invalid("err_min", value=0)
    return value


def _percent(raw: str) -> float:
    value = _parse_number(raw)
    if not 0 <= value <= 100:
        raise _Invalid("err_range")
    return value


def _at_least(low: float) -> Callable[[str], float]:
    def parse(raw: str) -> float:
        value = _non_negative(raw)
        if value < low:
            raise _Invalid("err_gte", value=_show(low))
        return value

    return parse


def _at_most(high: float) -> Callable[[str], float]:
    def parse(raw: str) -> float:
        value = _percent(raw)
        if value > high:
            raise _Invalid("err_lte", value=_show(high))
        return value

    return parse


def _whole(minimum: int) -> Callable[[str], int]:
    def parse(raw: str) -> int:
        value = _parse_number(raw)
        if value != int(value):
            raise _Invalid("err_int")
        if value < minimum:
            raise _Invalid("err_min", value=minimum)
        return int(value)

    return parse


def _parse_coordinates(region: Region) -> Callable[[str], tuple[float, float]]:
    """ "-30.03, -51.22": split on ";" (decimal comma allowed), else on the one comma,
    else on spaces. The point must be inside the region's bounding box."""

    def parse(raw: str) -> tuple[float, float]:
        text = raw.strip()
        if ";" in text:
            parts = text.split(";")
        elif text.count(",") == 1:
            parts = text.split(",")
        else:
            parts = text.split()
        if len(parts) != 2:
            raise _Invalid("err_coords")
        values = []
        for part in parts:
            part = part.strip()
            if "." not in part:
                part = part.replace(",", ".")
            if not re.fullmatch(r"[+-]?\d+(\.\d+)?", part):
                raise _Invalid("err_coords")
            values.append(float(part))
        lat, lon = values
        south, west, north, east = region.bbox
        if not (south <= lat <= north and west <= lon <= east):
            raise _Invalid("err_outside", region=region.name)
        return lat, lon

    return parse


def _parse_types(raw: str) -> list[str]:
    """Numbers (1 to 5, in the order of PROPERTY_TYPES) or names, separated by commas."""
    chosen: list[str] = []
    for part in raw.split(","):
        token = part.strip().casefold()
        if not token:
            continue
        if token.isdigit() and 1 <= int(token) <= len(PROPERTY_TYPES):
            name = PROPERTY_TYPES[int(token) - 1]
        elif token in _TYPE_NAMES:
            name = _TYPE_NAMES[token]
        else:
            raise _Invalid("err_type", name=part.strip(), types=", ".join(PROPERTY_TYPES))
        if name not in chosen:
            chosen.append(name)
    if not chosen:
        raise _Invalid("err_required")
    return chosen


def _names_parser(taken: set[str], taken_error: str) -> Callable[[str], list[str]]:
    """Comma-separated neighborhood names. A name whose key is in ``taken`` (or repeated
    in this answer) is refused; ``taken`` is the set of keys already used."""

    def parse(raw: str) -> list[str]:
        names: list[str] = []
        keys: set[str] = set()
        for part in raw.split(","):
            name = part.strip()
            if not name:
                continue
            key = name_key(name)
            if key in taken:
                raise _Invalid(taken_error, name=name)
            if key in keys:
                raise _Invalid("err_name_taken", name=name)
            keys.add(key)
            names.append(name)
        if not names:
            raise _Invalid("err_required")
        return names

    return parse


def _unique_place(taken: set[str]) -> Callable[[str], str]:
    def parse(raw: str) -> str:
        name = raw.strip()
        if name_key(name) in taken:
            raise _Invalid("err_name_taken", name=name)
        return name

    return parse


def _sites_parser(
    sources: list[str], all_words: tuple[str, ...], error: str = "err_site"
) -> Callable[[str], list[str]]:
    """Numbers from the list or names, separated by commas; "all" takes every site."""

    def parse(raw: str) -> list[str]:
        chosen: list[str] = []
        for part in raw.split(","):
            token = part.strip()
            if not token:
                continue
            if token.casefold() in all_words:
                return list(sources)
            if token.isdigit() and 1 <= int(token) <= len(sources):
                site = sources[int(token) - 1]
            elif token.casefold() in {s.casefold() for s in sources}:
                site = next(s for s in sources if s.casefold() == token.casefold())
            else:
                raise _Invalid(error, name=token)
            if site not in chosen:
                chosen.append(site)
        if not chosen:
            raise _Invalid("err_required")
        return chosen

    return parse


_SHEET_URL = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")
_SHEET_ID = re.compile(r"[A-Za-z0-9_-]{20,}")


def parse_sheet(raw: str) -> str | None:
    """The id of a Google spreadsheet, from its link or the id itself."""
    text = raw.strip()
    found = _SHEET_URL.search(text)
    if found:
        return found.group(1)
    return text if _SHEET_ID.fullmatch(text) else None


def _parse_sheet(raw: str) -> str:
    sheet = parse_sheet(raw)
    if sheet is None:
        raise _Invalid("err_sheet")
    return sheet


def _show(value: Any) -> str:
    """How a default is shown in brackets."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:g}"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return str(value)


def _split_100(importances: Mapping[str, int]) -> dict[str, int]:
    """Points that add up to exactly 100 in proportion to the importances.

    Largest remainder: each criterion gets the whole part of its share, then the
    points left over go to the largest fractions (earlier criteria win ties). A
    criterion with importance 0 never gets a point."""
    total = sum(importances.values())
    if total <= 0:
        raise ValueError("at least one importance must be above zero")
    shares = {k: 100 * v for k, v in importances.items()}
    points = {k: s // total for k, s in shares.items()}
    left = 100 - sum(points.values())
    by_fraction = sorted(shares, key=lambda k: -(shares[k] % total))
    for key in by_fraction[:left]:
        points[key] += 1
    return points


# --- the question helper --------------------------------------------------------------


class _Reader:
    """Asks one question at a time and repeats it until the answer is usable."""

    def __init__(
        self,
        texts: dict[str, str],
        ask: Callable[[str], str],
        say: Callable[[str], None],
        language: str,
    ):
        self.t = texts
        self.language = language
        self._ask = ask
        self._say = say

    def say(self, message: str) -> None:
        self._say(message)

    def answer(
        self,
        question: str,
        parse: Callable[[str], Any],
        *,
        help_key: str,
        default: Any = _REQUIRED,
        shown: str | None = None,
    ) -> Any:
        """Ask ``question`` until ``parse`` accepts the answer. An empty answer takes
        ``default`` (None for an optional question); "?" shows the help text."""
        if shown is None and default is not _REQUIRED and default is not None:
            shown = _show(default)
        bracket = f" [{shown}]" if shown is not None else ""
        prompt = f"{question}{bracket}: "
        while True:
            text = self._ask(prompt).strip()
            if text == "?":
                self.say(self.t[help_key])
                continue
            if not text:
                if default is _REQUIRED:
                    self.say(self.t["invalid"].format(reason=self.t["err_required"]))
                    continue
                return default
            try:
                return parse(text)
            except _Invalid as exc:
                reason = self.t[exc.key].format(**exc.values)
                self.say(self.t["invalid"].format(reason=reason))

    def yes_no(self, question: str, *, help_key: str, default: bool) -> bool:
        shown = self.t["yes_letter"] if default else self.t["no_letter"]
        return self.answer(question, _parse_yes_no, help_key=help_key, default=default, shown=shown)


# --- the steps ------------------------------------------------------------------------


def _load_regions(directory: Path, texts: dict[str, str]) -> list[Region]:
    files = sorted(directory.glob("*.yaml")) if directory.is_dir() else []
    if not files:
        raise WizardError(texts["no_regions"].format(path=directory))
    problems: list[str] = []
    regions = [r for f in files if (r := load_region(f, problems)) is not None]
    if problems:
        raise WizardError(texts["bad_regions"].format(problems="\n".join(problems)))
    return regions


def _ask_mode(r: _Reader) -> str:
    def parse(raw: str) -> str:
        key = raw.strip().casefold()
        if key not in _MODES:
            raise _Invalid("err_mode")
        return _MODES[key]

    return r.answer(r.t["q_mode"], parse, help_key="h_mode")


def _ask_region(r: _Reader, regions: list[Region]) -> Region:
    t = r.t
    if len(regions) == 1:
        r.say(t["region_only"].format(name=regions[0].name))
        return regions[0]
    r.say(t["q_region"])
    for i, region in enumerate(regions, 1):
        r.say(f"  {i}. {region.name}")

    def parse(raw: str) -> Region:
        if not raw.strip().isdigit() or not 1 <= int(raw) <= len(regions):
            raise _Invalid("err_choice")
        return regions[int(raw) - 1]

    return r.answer(t["q_region_number"], parse, help_key="h_region", default=regions[0], shown="1")


def _ask_budget(
    r: _Reader, mode: str, region: Region
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Returns the budget keys of ``filters`` and the price_reference section (buy only)."""
    t = r.t
    if mode == "rent":
        value = r.answer(t["q_budget_rent"], _at_least(MIN_RENT), help_key="h_budget_rent")
        return {"max_monthly_total": value, **_ask_condo_and_discount(r)}, None

    filters: dict[str, Any] = {}
    max_price = r.answer(t["q_max_price"], _at_least(MIN_PRICE), help_key="h_max_price")
    filters["max_price"] = max_price
    with_parking = r.answer(
        t["q_max_price_parking"], _at_least(max_price), help_key="h_max_price_parking", default=None
    )
    if with_parking is not None:
        filters["max_price_with_parking"] = with_parking
    filters.update(_ask_condo_and_discount(r))

    price_ref: dict[str, Any] = {"source": "listings"}
    if region.sales is not None:
        use_sales = r.yes_no(t["q_price_ref"], help_key="h_price_ref", default=True)
        if use_sales:
            price_ref = {"source": "sales", "months": 18, "min_samples": 5}
    return filters, price_ref


def _ask_condo_and_discount(r: _Reader) -> dict[str, Any]:
    """The optional ceilings both types of search can use."""
    t = r.t
    filters: dict[str, Any] = {}
    condo = r.answer(t["q_max_condo"], _non_negative, help_key="h_max_condo", default=None)
    if condo is not None:
        filters["max_condo_fee"] = condo
        exception = r.answer(
            t["q_condo_exc"], _at_least(condo), help_key="h_condo_exc", default=None
        )
        if exception is not None:
            filters["max_condo_fee_exception"] = exception
            exc_disc = r.answer(
                t["q_condo_exc_disc"], _percent, help_key="h_condo_exc_disc", default=None
            )
            if exc_disc is not None:
                filters["condo_fee_exception_discount_pct"] = exc_disc

    min_disc = r.answer(t["q_min_disc"], _percent, help_key="h_min_disc", default=None)
    if min_disc is not None:
        filters["min_discount_pct"] = min_disc
        min_disc_parking = r.answer(
            t["q_min_disc_parking"], _at_most(min_disc), help_key="h_min_disc_parking", default=None
        )
        if min_disc_parking is not None:
            filters["min_discount_pct_with_parking"] = min_disc_parking
    return filters


def _ask_basics(r: _Reader) -> dict[str, Any]:
    """Bedrooms, bathrooms, area, property types and parking."""
    t = r.t
    values: dict[str, Any] = {
        "min_bedrooms": r.answer(t["q_min_bed"], _whole(0), help_key="h_min_bed", default=1),
        "min_bathrooms": r.answer(t["q_min_bath"], _whole(0), help_key="h_min_bath", default=1),
        "min_area_m2": r.answer(t["q_min_area"], _positive, help_key="h_min_area", default=None),
    }
    r.say(t["types_list"])
    types = r.answer(
        t["q_types"], _parse_types, help_key="h_types", default=["apartment"], shown="1"
    )
    values["property_types"] = list(types)
    values["require_parking"] = r.yes_no(t["q_parking"], help_key="h_parking", default=False)
    return values


def _ask_places(r: _Reader, region: Region) -> list[dict[str, Any]]:
    t = r.t
    places: list[dict[str, Any]] = []
    taken: set[str] = set()
    while r.yes_no(t["q_place_add"], help_key="h_place_add", default=False):
        name = r.answer(t["q_place_name"], _unique_place(taken), help_key="h_place_name")
        lat, lon = r.answer(
            t["q_place_coords"], _parse_coordinates(region), help_key="h_place_coords"
        )
        place: dict[str, Any] = {"name": name, "lat": lat, "lon": lon}
        place["max_straight_km"] = r.answer(
            t["q_place_straight"], _positive, help_key="h_place_straight", default=2.0
        )
        if region.transit is not None:
            direct = r.yes_no(t["q_place_direct"], help_key="h_place_direct", default=True)
            if direct:
                place["max_walk_to_stop_m"] = r.answer(
                    t["q_place_walk"], _positive, help_key="h_place_walk", default=750.0
                )
                minutes = r.answer(
                    t["q_place_minutes"], _positive, help_key="h_place_minutes", default=None
                )
                if minutes is not None:
                    place["max_transit_minutes"] = minutes
        place["required"] = r.yes_no(
            t["q_place_required"], help_key="h_place_required", default=True
        )
        places.append(place)
        taken.add(name_key(name))
    return places


def _ask_neighborhoods(r: _Reader) -> dict[str, Any]:
    """Up to three named tiers (P1, P2, P3), then either "only these" or a catch-all tier."""
    t = r.t
    taken: set[str] = set()
    tiers: list[dict[str, Any]] = []
    for label in ("P1", "P2", "P3"):
        names = r.answer(
            t["q_tier_names"].format(label=label),
            _names_parser(taken, "err_name_taken"),
            help_key="h_tier_names",
            default=None,
        )
        if not names:
            break
        taken.update(name_key(n) for n in names)
        tiers.append({"label": label, "neighborhoods": names})

    only_listed = False
    if tiers:
        only_listed = r.yes_no(t["q_only_listed"], help_key="h_only_listed", default=False)
    if not only_listed:
        tiers.append({"label": t["label_other"]})
    section: dict[str, Any] = {"only_listed": only_listed, "tiers": tiers}

    excluded = r.answer(
        t["q_excluded"],
        _names_parser(taken, "err_excluded"),
        help_key="h_excluded",
        default=None,
    )
    if excluded is not None:
        section["excluded"] = excluded
    return section


def _ask_flood(r: _Reader, region: Region) -> dict[str, Any]:
    t = r.t
    if not region.flood_layers:
        return {"enabled": False}
    if not r.yes_no(t["q_flood_use"], help_key="h_flood_use", default=True):
        return {"enabled": False}
    maps: dict[str, dict[str, Any]] = {}
    for layer_id in _ask_flood_maps(r, region):
        layer = region.flood_layers[layer_id]
        meters = r.answer(
            t["q_flood_dist"].format(layer=layer.shown(r.language)),
            _non_negative,
            help_key="h_flood_dist",
            default=layer.default_min_distance_m,
        )
        required = r.yes_no(t["q_flood_required"], help_key="h_flood_required", default=True)
        maps[layer_id] = {"min_distance_m": meters, "required": required}
    return {"enabled": True, "maps": maps}


def _ask_flood_maps(r: _Reader, region: Region) -> list[str]:
    """The ids of the maps to use, out of the ones the region offers."""
    t = r.t
    layers = list(region.flood_layers.values())
    if len(layers) == 1:
        return [layers[0].id]
    r.say(t["flood_intro"])
    for i, layer in enumerate(layers, 1):
        r.say(f"  {i}. {layer.shown(r.language)}{' *' if layer.default else ''}")
    usual = [layer.id for layer in layers if layer.default]
    return r.answer(
        t["q_flood_maps"],
        _sites_parser([layer.id for layer in layers], _all_words(t), "err_choice"),
        help_key="h_flood_maps",
        default=usual or _REQUIRED,
        shown=", ".join(str(i) for i, layer in enumerate(layers, 1) if layer.default) or None,
    )


def _all_words(t: dict[str, str]) -> tuple[str, ...]:
    return (t["all_word"], "all", "todos", "todas")


def _ask_weights(
    r: _Reader,
    mode: str,
    *,
    has_place: bool,
    has_condo: bool,
    has_names: bool,
    has_flood: bool,
) -> dict[str, int]:
    t = r.t
    criteria: list[str] = []
    skipped: list[str] = []
    for name in USUAL_CRITERIA[mode]:
        if name == "access" and not has_place:
            skipped.append(t["skip_access"])
        elif name == "flood" and not has_flood:
            skipped.append(t["skip_flood"])
        elif name == "condo_fee" and not has_condo:
            skipped.append(t["skip_condo"])
        elif name == "neighborhood" and not has_names:
            skipped.append(t["skip_neighborhood"])
        else:
            criteria.append(name)
    if skipped:
        r.say(t["skipped"].format(names="; ".join(skipped)))
    criteria += _ask_extras(r, mode, has_condo=has_condo)
    r.say(t["h_importance"])

    while True:
        importances = {
            name: r.answer(
                t["q_importance"].format(desc=t["crit_" + name]),
                _importance,
                help_key="h_importance",
                default=3,
            )
            for name in criteria
        }
        if sum(importances.values()) > 0:
            return _split_100(importances)
        r.say(t["all_zero"])


def _ask_extras(r: _Reader, mode: str, *, has_condo: bool) -> list[str]:
    """Criteria more common in the other type of search, chosen from a list."""
    t = r.t
    extras = [c for c in SCORE_CRITERIA if c not in USUAL_CRITERIA[mode]]
    if not has_condo:
        extras = [c for c in extras if c != "condo_fee"]
    r.say(t["extras_intro"])
    for i, name in enumerate(extras, 1):
        r.say(f"  {i}. {t['crit_' + name]}")
    return r.answer(
        t["q_extras"],
        _sites_parser(extras, _all_words(t), "err_choice"),
        help_key="h_extras",
        default=[],
        shown=t["none_word"],
    )


def _importance(raw: str) -> int:
    """A whole number from 0 to 5."""
    value = _parse_number(raw)
    if value != int(value) or not 0 <= value <= 5:
        raise _Invalid("err_importance")
    return int(value)


def _usable_sites(region: Region, mode: str) -> tuple[list[str], list[str]]:
    """The region's sites this type of search can use, and the ones it cannot. A site
    with no collector is kept: its pages can be saved and imported."""
    usable: list[str] = []
    left_out: list[str] = []
    for source in region.sources:
        ok = supports_mode(source, region.source_settings.get(source, {}), mode)
        (left_out if ok is False else usable).append(source)
    return usable, left_out


def _ask_sites(r: _Reader, region: Region, mode: str) -> list[str]:
    t = r.t
    sources, left_out = _usable_sites(region, mode)
    if left_out:
        r.say(t["sites_left_out"].format(names=", ".join(left_out)))
    r.say(t["sites_intro"])
    for i, source in enumerate(sources, 1):
        r.say(f"  {i}. {source}")
    return r.answer(
        t["q_sites"],
        _sites_parser(sources, _all_words(t)),
        help_key="h_sites",
        default=sources,
        shown=t["all_word"],
    )


def _ask_sheet(r: _Reader) -> str | None:
    return r.answer(r.t["q_sheet"], _parse_sheet, help_key="h_sheet", default=None)


def _filters_text(filters: dict[str, Any], t: dict[str, str]) -> str:
    """Every filter of the file besides the ceiling: nothing is filtered unseen."""
    parts = [t["f_types"].format(value=_show(filters["property_types"]))]
    for key, value in filters.items():
        if value is not False and "f_" + key in t:
            parts.append(t["f_" + key].format(value=_show(value)))
    return "; ".join(parts)


def _flood_text(flood: dict[str, Any], region: Region, t: dict[str, str], language: str) -> str:
    if not flood["enabled"]:
        return t["flood_off"]
    return "; ".join(
        t["flood_from"].format(
            value=_show(asked["min_distance_m"]), layer=region.flood_layers[layer].shown(language)
        )
        + ("" if asked["required"] else t["flood_score_only"])
        for layer, asked in flood["maps"].items()
    )


def _show_summary(r: _Reader, doc: dict[str, Any], mode: str, region: Region, target: Path) -> None:
    """A short summary of what will be written, in the wizard's language."""
    t = r.t
    f = doc["filters"]
    if mode == "rent":
        budget = t["budget_rent"].format(value=_show(f["max_monthly_total"]))
    else:
        budget = t["budget_buy"].format(value=_show(f["max_price"]))
    tiers = "; ".join(
        f"{tier['label']}: {', '.join(tier['neighborhoods'])}"
        if tier.get("neighborhoods")
        else tier["label"]
        for tier in doc["neighborhoods"]["tiers"]
    )
    weights = ", ".join(
        f"{t['crit_' + k].split(':')[0]} {v}" for k, v in doc["scoring"]["weights"].items()
    )
    sheet = doc["output"]["google_sheet_id"] or t["none_word"]
    lines = [
        (t["lab_mode"], t["mode_" + mode]),
        (t["lab_region"], region.name),
        (t["lab_name"], doc["search"]["name"]),
        (t["lab_budget"], budget),
        (t["lab_filters"], _filters_text(f, t)),
        (t["lab_flood"], _flood_text(doc["flood"], region, t, r.language)),
        (t["lab_places"], ", ".join(p["name"] for p in doc["places"]) or t["none_word"]),
        (t["lab_tiers"], tiers),
        (t["lab_weights"], weights),
        (t["lab_sites"], ", ".join(doc["sources"])),
        (t["lab_sheet"], sheet),
        (t["lab_file"], str(target)),
    ]
    r.say(f"{t['summary_title']}:")
    for label, value in lines:
        r.say(f"  {label}: {value}")


def _collect(r: _Reader, regions: list[Region], language: str, target: Path) -> dict[str, Any]:
    """Ask every question in order and return the search file as a dict. Nothing is
    written here."""
    t = r.t
    r.say(t["intro"])
    mode = _ask_mode(r)
    region = _ask_region(r, regions)
    if not _usable_sites(region, mode)[0]:
        raise WizardError(t["no_site"].format(region=region.name))
    city = region.name.split(",")[0].strip()
    name = r.answer(
        t["q_name"],
        lambda raw: raw.strip(),
        help_key="h_name",
        default=t["name_default_" + mode].format(city=city),
    )
    filters_budget, price_ref = _ask_budget(r, mode, region)
    basics = _ask_basics(r)
    places = _ask_places(r, region)
    neighborhoods = _ask_neighborhoods(r)
    flood = _ask_flood(r, region)
    tiers = neighborhoods["tiers"]
    named = any(tier.get("neighborhoods") for tier in tiers)
    weights = _ask_weights(
        r,
        mode,
        has_place=bool(places),
        has_condo="max_condo_fee" in filters_budget,
        has_names=named,
        has_flood=flood["enabled"],
    )
    sites = _ask_sites(r, region, mode)
    sheet = _ask_sheet(r)

    if mode == "rent":
        data_dir, tab = "data", t["tab_rent"]
    else:
        data_dir, tab = "data/buy", t["tab_buy"]
    filters = {**filters_budget, **basics}
    filters = {k: v for k, v in filters.items() if v is not None}
    doc: dict[str, Any] = {
        "search": {"name": name, "mode": mode, "region": region.id},
        "filters": filters,
    }
    if price_ref is not None:
        doc["price_reference"] = price_ref
    doc.update(
        {
            "places": places,
            "neighborhoods": neighborhoods,
            "flood": flood,
            "scoring": {"weights": weights},
            "sources": sites,
            "data_dir": data_dir,
            "layers_dir": "data/layers",
            "output": {
                "google_sheet_id": sheet,
                "credentials_env": "GOOGLE_APPLICATION_CREDENTIALS",
                "xlsx_path": f"{data_dir}/output.xlsx",
                "tab": tab,
                "language": language,
            },
        }
    )
    _show_summary(r, doc, mode, region, target)
    return doc


def tidy(value: Any) -> Any:
    """Whole numbers without ".0", so the file reads as a person would write it."""
    if isinstance(value, dict):
        return {k: tidy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [tidy(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _write(target: Path, doc: dict[str, Any], regions_dir: Path, texts: dict[str, str]) -> Path:
    """Write to a temporary file next to the target, check it with the real loader,
    then rename it. A file that fails the check is deleted and nothing is kept."""
    text = texts["header"] + yaml.safe_dump(tidy(doc), allow_unicode=True, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        try:
            load_config(tmp, regions_dir)
        except ConfigError as exc:
            problems = "\n".join(f"  - {p}" for p in exc.problems)
            raise WizardError(texts["invalid_config"].format(problems=problems)) from exc
        if target.exists():
            raise WizardError(texts["exists"].format(path=target))
        tmp.replace(target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return target


def run_wizard(
    target: Path,
    regions_dir: Path,
    *,
    language: str = "pt-BR",
    ask: Callable[[str], str] | None = None,
    say: Callable[[str], None] | None = None,
) -> Path:
    """Ask the questions and write a search file to ``target``.

    Raises WizardError when the target exists, when there is no region file, when an
    answer is refused at the end, when the person cancels (Ctrl+C or end of input),
    or when the result would not load. Nothing is written in those cases."""
    ask = ask or input
    say = say or print
    target = Path(target)
    regions_dir = Path(regions_dir)
    if language not in TEXTS:
        raise WizardError(_PT["bad_language"].format(language=language))
    texts = TEXTS[language]
    if target.exists():
        raise WizardError(texts["exists"].format(path=target))
    if not target.parent.is_dir():
        raise WizardError(texts["no_folder"].format(path=target.parent))
    regions = _load_regions(regions_dir, texts)
    reader = _Reader(texts, ask, say, language)
    try:
        doc = _collect(reader, regions, language, target)
        if not reader.yes_no(texts["q_confirm"], help_key="h_confirm", default=True):
            raise WizardError(texts["cancelled"])
    except (EOFError, KeyboardInterrupt) as exc:
        raise WizardError(texts["cancelled"]) from exc
    path = _write(target, doc, regions_dir, texts)
    say(texts["done"].format(path=path))
    return path
