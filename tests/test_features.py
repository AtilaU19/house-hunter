from __future__ import annotations

import pytest

from househunter.features import Features, extract


def field_of(description, name, site=()):
    return getattr(extract(description, site), name)


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Apartamento com 2 dormitórios.", 2),
        ("Apto com dois dormitórios e sala.", 2),
        ("1 dormitório, cozinha ampla", 1),
        ("Um dormitório amplo", 1),
        ("três dormitórios", 3),
        ("quatro dormitórios", 4),
        ("cinco dormitórios", 5),
        ("3 dorms", 3),
        ("2 dorm.", 2),
        ("3 dormitórios e 3 dorms", 3),
        ("Tem 2 quartos e 1 suíte", None),
        ("2 dormitórios e 3 dormitórios", None),
        ("2 a 3 dormitórios", None),
        ("Prédio com 2 a 3 dormitórios por unidade", None),
        (None, None),
        ("", None),
    ],
)
def test_bedrooms_stated(description, expected):
    assert field_of(description, "bedrooms_stated") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("2 dormitórios, um com dependência de empregada", ("dependência",)),
        ("Sótão e 2 dormitórios", ("sótão",)),
        ("Quarto reversível e sala", ("reversível",)),
        ("Dormitório extra; cômodo extra no fundo", ("cômodo extra",)),
        ("Dormitório integrado à sala", ("integrado",)),
        ("Eram 3 dormitórios", ("integrado",)),
        ("Era de 3 quartos", ("integrado",)),
        ("Cozinha integrada à sala, 2 dormitórios", ()),
        ("Escritório com porta", ("escritório",)),
        ("Escritório e sótão", ("escritório", "sótão")),
        ("sótão e dependência", ("sótão", "dependência")),
        ("sótão, sótão e sótão", ("sótão",)),
        ("2 dormitórios sem extras", ()),
    ],
)
def test_bedroom_doubts(description, expected):
    assert field_of(description, "bedroom_doubts") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Apartamento térreo", 0),
        ("Apartamento no térreo", 0),
        ("Localizado no térreo, 2 dormitórios", 0),
        ("Andar térreo", 0),
        ("  APARTAMENTO\n  TÉRREO  ", 0),
        ("Hall no térreo, apartamento no 3º andar", 3),
        ("Salão de festas no térreo", None),
        ("3º andar", 3),
        ("3o andar", 3),
        ("3° andar", 3),
        ("3 andar", 3),
        ("andar 3", 3),
        ("terceiro andar", 3),
        ("3º pavimento", 3),
        ("Quinto andar", 5),
        ("10º andar", 10),
        ("75º andar", None),
        ("andar 75", None),
        ("Prédio de 5 andares", None),
        ("3º andar, andar 5", None),
        ("Apartamento no 3º andar. Apartamento térreo", None),
        (None, None),
    ],
)
def test_floor(description, expected):
    assert field_of(description, "floor") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Apartamento no andar alto", True),
        ("Andar alto, sol da manhã", True),
        ("Prédio de 5 andares", None),
    ],
)
def test_floor_high(description, expected):
    assert field_of(description, "floor_high") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Com elevador", True),
        ("Sem elevador", False),
        ("Não possui elevador.", False),
        ("Não tem elevador", False),
        ("nao ha elevador", False),
        ("Prédio antigo", None),
    ],
)
def test_elevator(description, expected):
    assert field_of(description, "elevator") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Apartamento mobiliado", "yes"),
        ("Mobiliada, com armários", "yes"),
        ("Semimobiliado", "semi"),
        ("Semi-mobiliado", "semi"),
        ("semi mobiliado", "semi"),
        ("Sem mobília", "no"),
        ("Não mobiliado", "no"),
        ("Imóvel vazio", None),
    ],
)
def test_furnished(description, expected):
    assert field_of(description, "furnished") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Aceita pet", True),
        ("Aceita animais de pequeno porte", True),
        ("Pet friendly", True),
        ("Não aceita animais", False),
        ("Não aceita pets.", False),
        ("Sem animais", False),
        ("Não é pet friendly", False),
        ("Apartamento claro", None),
    ],
)
def test_pets(description, expected):
    assert field_of(description, "pets") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Portaria 24h", True),
        ("Com porteiro diurno", True),
        ("Zelador no local", True),
        ("Possui porteiro eletrônico", None),
        ("Sem portaria", False),
        ("Sala ampla", None),
    ],
)
def test_doorman(description, expected):
    assert field_of(description, "doorman") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Aceita fiador", "accepted"),
        ("Com fiador", "accepted"),
        ("Sem fiador", "not_needed"),
        ("Sem necessidade de fiador", "not_needed"),
        ("Dispensa fiador", "not_needed"),
        ("Dispensa o fiador", "not_needed"),
        ("Aceita fiador ou sem fiador", None),
        ("Não aceita fiador", None),
        ("Exige garantia", None),
    ],
)
def test_guarantor(description, expected):
    assert field_of(description, "guarantor") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Solar norte, 2 dormitórios", ("north",)),
        ("Orientação sul e leste", ("south", "east")),
        ("Sol da manhã", ("morning",)),
        ("Sol da tarde", ("afternoon",)),
        ("Sol da manhã, orientação oeste", ("west",)),
        ("Vista para o norte", ()),
        ("Rua no sul da cidade", ()),
        ("Face norte, sala ampla", ("north",)),
        ("Frente norte", ("north",)),
        ("Sol: 2 quartos, norte", ()),
        ("Orientação: norte", ()),
        ("Solar: sul", ()),
    ],
)
def test_sun(description, expected):
    assert field_of(description, "sun") == expected


# Review fixes: negation after the word, clause scope and the other items.
@pytest.mark.parametrize(
    "description, name, expected",
    [
        ("Elevador: não possui", "elevator", False),
        ("Elevador: não", "elevator", False),
        ("elevador não há", "elevator", False),
        ("Portaria: não", "doorman", False),
        ("Mobiliado: não", "furnished", "no"),
        ("Reformado: não", "renovated", None),
        ("Fiador: não exigido", "guarantor", "not_needed"),
        ("Fiador não é obrigatório", "guarantor", "not_needed"),
        ("Não é exigido fiador", "guarantor", "not_needed"),
        ("Não é necessário fiador", "guarantor", "not_needed"),
        ("Não aceita fiador", "guarantor", None),
        ("Não reformado", "renovated", None),
        ("Nunca reformado", "renovated", None),
        ("Reformado, precisa de reforma no banheiro e na cozinha", "renovated", None),
        ("Precisa de reforma", "renovated", None),
        ("Imóvel reformado", "renovated", True),
        # furnished: possible, optional, or only a part of the unit
        ("Pode ser mobiliado", "furnished", None),
        ("Mobília opcional", "furnished", None),
        ("Mobiliado a combinar", "furnished", None),
        ("Mobiliado a negociar", "furnished", None),
        ("Cozinha mobiliada", "furnished", None),
        ("Armários e cozinha mobiliados", "furnished", None),
        ("Apartamento não mobiliado, somente cozinha mobiliada", "furnished", "no"),
        ("Apartamento mobiliado, cozinha mobiliada", "furnished", "yes"),
        # pets: size or kind limits are not a general no
        ("Não aceita animais de grande porte", "pets", None),
        ("Não aceita cães grandes", "pets", None),
        ("Não aceita animais de grande porte. Aceita pet de pequeno porte", "pets", True),
        ("Aceita pet de pequeno porte", "pets", True),
        ("Não aceita cães", "pets", False),
        # floor: common areas and other buildings
        ("1 vaga no térreo", "floor", None),
        ("Quadra no térreo", "floor", None),
        ("Hall no térreo, 2 dormitórios", "floor", None),
        ("Andar térreo do condomínio", "floor", None),
        ("Apartamento no 2º andar. Prédio ao lado com andar térreo", "floor", 2),
        ("Térreo do prédio vizinho, apartamento no 4º andar", "floor", 4),
        ("Apartamento no 4º andar, prédio em frente", "floor", 4),
        ("Não é andar alto", "floor_high", None),
        ("Andar alto", "floor_high", True),
        # sun: same clause only, "sol" as a whole word
        ("Janela: norte, apartamento", "sun", ()),
        ("Sol da manhã. Orientação norte", "sun", ("north",)),
        # bedroom doubts
        ("Sem dependência de empregada", "bedroom_doubts", ()),
        ("Não possui dependência", "bedroom_doubts", ()),
        ("Era 2 vagas", "bedroom_doubts", ()),
        ("Eram 3 quartos", "bedroom_doubts", ("integrado",)),
        ("Era de 3 dormitórios", "bedroom_doubts", ("integrado",)),
        # bedrooms: label form
        ("Dormitórios: 2", "bedrooms_stated", 2),
        ("Dormitórios: 2 a 3", "bedrooms_stated", None),
        # extras
        ("Armários embutidos na cozinha", "extras", ("kitchen_cabinets",)),
        ("Churrasqueira: não", "extras", ()),
    ],
)
def test_review_fixes(description, name, expected):
    assert field_of(description, name) == expected


def test_sun_morning_and_afternoon_are_not_directions():
    assert field_of("Sol da manhã e sol da tarde", "sun") == ("morning", "afternoon")
    assert field_of("Sol da manhã", "sun") == ("morning",)


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Imóvel reformado", True),
        ("Recém reformado", True),
        ("Totalmente reformado", True),
        ("Recém pintado", True),
        ("Reformada em 2025", True),
        ("A ser reformado", None),
        ("Precisa de reforma", None),
        ("Para reformar", None),
        ("Precisa ser reformado", None),
    ],
)
def test_renovated(description, expected):
    assert field_of(description, "renovated") == expected


@pytest.mark.parametrize(
    "description, expected",
    [
        ("Sacada com vista", ("balcony",)),
        ("Varanda ampla", ("balcony",)),
        ("Lavabo", ("extra_bathroom",)),
        ("Banheiro auxiliar", ("extra_bathroom",)),
        ("Banheiro de serviço", ("extra_bathroom",)),
        ("Dependência de empregada", ("service_room",)),
        ("Ar-condicionado split", ("air_conditioning",)),
        ("Armários na cozinha", ("kitchen_cabinets",)),
        ("Área de serviço", ("laundry",)),
        ("Lavanderia", ("laundry",)),
        ("Churrasqueira", ("barbecue",)),
        ("Piscina", ("pool",)),
        ("Academia", ("gym",)),
        ("Salão de festas", ("party_room",)),
        ("Playground", ("playground",)),
        ("Sem churrasqueira", ()),
        ("Playground, piscina, sacada", ("balcony", "pool", "playground")),
    ],
)
def test_extras_from_text(description, expected):
    assert field_of(description, "extras") == expected


@pytest.mark.parametrize(
    "site, expected",
    [
        (["sacada", "churrasqueira"], ("balcony", "barbecue")),
        (
            ["piscina", "academia", "salao-de-festas", "playground"],
            ("pool", "gym", "party_room", "playground"),
        ),
        (["ar-condicionado"], ("air_conditioning",)),
        (["area-de-servico"], ("laundry",)),
        (["Salão de Festas"], ("party_room",)),
        (["elevador"], ()),
    ],
)
def test_extras_from_site(site, expected):
    assert field_of(None, "extras", site) == expected


def test_empty_input_is_all_unknown():
    assert extract(None) == Features()
    assert extract("") == Features()
    assert extract(None, ()) == Features()


@pytest.mark.parametrize(
    "site, name, expected",
    [
        (["elevador"], "elevator", True),
        (["pet"], "pets", True),
        (["aceita-pet"], "pets", True),
        (["portaria-24h"], "doorman", True),
        (["mobiliado"], "furnished", "yes"),
        (["mobiliado"], "guarantor", None),
    ],
)
def test_site_features_without_text(site, name, expected):
    assert field_of(None, name, site) == expected


def test_site_features_accept_a_generator():
    assert field_of(None, "pets", (f for f in ["pet"])) is True


def test_site_feature_and_text_negation_disagree_so_unknown():
    assert field_of("Sem elevador", "elevator", ["elevador"]) is None
    assert field_of("Sem mobília", "furnished", ["mobiliado"]) is None
    assert field_of("Não aceita animais", "pets", ["pet"]) is None
    assert field_of("Sem portaria", "doorman", ["portaria"]) is None
    assert field_of("Prédio com elevador", "elevator", ["elevador"]) is True


def test_site_semi_furnished_wins_over_site_mobiliado():
    assert field_of("Semimobiliado", "furnished", ["mobiliado"]) == "semi"


def test_unknown_site_words_are_ignored():
    assert extract(None, ["cortina", "vista-mar"]) == Features()


def test_renovated_is_never_false():
    assert field_of("Sem reforma recente", "renovated") is None
