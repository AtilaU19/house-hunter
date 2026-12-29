# House Hunter

[English](README.md)

Busca anúncios de imóveis para alugar ou comprar, junta os anúncios repetidos
entre sites, confere localização, risco de enchente e acesso aos locais que
importam para você, dá uma nota a cada imóvel e mantém tudo numa planilha do
Google com mapa interativo.

> **Situação: primeira versão, ainda não lançada.** Todas as etapas do
> [roteiro](#roteiro) existem e têm testes, e buscas de aluguel e de compra
> foram rodadas em sites reais da região de exemplo, até o arquivo `.xlsx`. A
> gravação numa planilha real do Google e o mapa dentro dela ainda precisam ser
> conferidos. As limitações conhecidas estão em
> [docs/known-limitations.pt-BR.md](docs/known-limitations.pt-BR.md).

## Princípios de desenho

Todas as etapas seguem estas regras; cada commit é revisado contra elas.

- **Nenhum dado inventado.** O que o anúncio não informa fica `N/I` ou
  `A confirmar`, nunca é suposto.
- **Coleta educada.** Uma requisição por vez em cada site, com pausa entre elas
  (mínimo de 2 segundos), cache, respeito ao `robots.txt` e identificação
  honesta. A coleta para no primeiro bloqueio (HTTP 403/429, CAPTCHA ou página
  de verificação). O House Hunter nunca contorna bloqueios, e sites que recusam
  acesso automatizado não são suportados.
- **Seus critérios são seus.** Orçamento, bairros, locais e pesos do score ficam
  num arquivo de configuração fora do controle de versão.
- **Suas anotações ficam intactas.** A atualização da planilha mexe só nas
  colunas do House Hunter. Colunas como *Status* e *Notas da visita* nunca são
  sobrescritas.
- **Cada etapa roda sozinha.** Coleta, leitura, repetidos, localização, enchente,
  locais, score, planilha e mapa são comandos separados que compartilham um
  banco local. Esse banco também registra o que é novo, o que mudou de preço e o
  que saiu do ar entre uma rodada e outra.

## Começo rápido

O House Hunter também pode ser usado como um programa com janela própria, sem Python e sem
terminal: veja
[House Hunter no Windows](docs/windows.pt-BR.md) e [no Linux](docs/linux.pt-BR.md).

A partir do código, requer Python 3.10 ou mais novo.

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/house-hunter app    # abre o House Hunter no seu navegador
```

A página pergunta os seus critérios, pesquisa os sites e mostra os imóveis em lista
e no mapa; veja [A página no navegador](#a-página-no-navegador).

### No terminal

Tudo o que a página faz também é um comando:

```bash
.venv/bin/house-hunter init   # pergunta os seus critérios e grava config/local.yaml
.venv/bin/house-hunter all    # roda todas as etapas, dos sites até o arquivo .xlsx
```

`house-hunter init` faz as perguntas no terminal (em português por padrão),
confere cada resposta, grava o arquivo só depois de você confirmar o resumo e
nunca sobrescreve um existente. Ele cobre as escolhas comuns; os
[arquivos de exemplo](#configuração) mostram todas as chaves, e você pode editar
o arquivo ou copiar um exemplo. `config/local.yaml` e a pasta `data/` são
ignorados pelo git.

Uma busca é de aluguel ou de compra, nunca as duas. Para manter uma de cada, dê
à segunda o próprio arquivo (o de compra tem a própria pasta de dados) e informe
esse arquivo em cada comando:

```bash
.venv/bin/house-hunter -c config/local-buy.yaml init   # também ignorado pelo git
.venv/bin/house-hunter -c config/local-buy.yaml all
```

Cada etapa do `all` também é um comando, e `house-hunter check-config` valida o
arquivo. Depois de mudar os critérios, `house-hunter all --skip-sites` os aplica aos
anúncios já guardados, sem consultar os sites.

`house-hunter collect` lê os resultados de busca de cada site em `sources`
(`--source guarida` para um só) e os grava no estado local.
`house-hunter read` lê então a página de cada anúncio novo ou desatualizado que
ainda serve para a busca (descrição, lista de características do site, taxas) e
extrai as características do texto. `house-hunter dedup` descobre quais anúncios
são o mesmo imóvel (em vários sites, ou duas vezes no mesmo) e quais ficam no
mesmo prédio. `house-hunter locate` põe cada anúncio no seu bairro oficial a
partir das coordenadas, e `house-hunter flood` mede a distância dele a cada
mapa de enchente que a busca escolheu (os dois baixam uma vez as camadas
públicas para a pasta de camadas; veja [Mapas de enchente](#mapas-de-enchente)). `house-hunter prices` transforma as vendas reais da cidade numa
referência de preço por m² para cada bairro, nas buscas de compra que a pedem
(veja [Buscas de compra](#buscas-de-compra)). `house-hunter transit` encontra a
linha direta de cada anúncio até os locais que pedem uma (veja
[Locais e transporte](#locais-e-transporte)). `house-hunter score` aplica os filtros, dá a nota de cada
imóvel e monta o ranking. `house-hunter sheet` grava o ranking no arquivo `.xlsx`
e, se configurado, numa planilha do Google; `house-hunter all` roda todas as
etapas em ordem (localiza os anúncios antes de lê-los, para que as páginas
lidas sejam as dos mais promissores). `house-hunter status` mostra quantos imóveis
estão ativos ou saíram do ar e as últimas rodadas de coleta.

## A página no navegador

`house-hunter app`, rodado na pasta do House Hunter, abre uma página com duas
partes:

- **Critérios**: todas as perguntas da busca, de aluguel ou de compra: preço,
  tamanho, locais que importam para você (marcados no mapa), faixas de bairros, mapas
  de enchente e suas distâncias, pontos e sites. Ela cria buscas e edita as que estão
  em `config/local*.yaml`, os mesmos arquivos que o terminal usa. Um arquivo existente
  é copiado para `config/backups/` antes de cada mudança.
- **Imóveis**: os que passam, em lista e no mapa, com o motivo de cada nota, o que
  ainda falta confirmar, os mapas de enchente desenhados sobre a cidade e o link de
  cada anúncio. Os que ficaram fora dos critérios também podem ser mostrados, cada um com o motivo. **Baixar
  arquivos** entrega a planilha (`.xlsx`) e
  [o mapa para instalar dentro dela](#o-mapa-dentro-da-planilha), com as instruções.

**Buscar nos sites** roda todas as etapas e pode levar de alguns minutos a mais de
uma hora, porque cada site é consultado uma página por vez, com pausa. **Reaplicar
critérios** só os aplica aos anúncios já guardados. Uma rodada acontece por
vez, a página mostra o andamento e ela pode ser parada. Fechar o programa (Ctrl+C no
terminal) também para a rodada.

A página é servida pelo seu próprio computador, só para ele, e não tem conta: o
endereço mostrado no terminal leva uma chave que muda cada vez que o programa abre,
então não o compartilhe. Os seus critérios e resultados ficam na sua pasta, a não
ser que você informe uma planilha do Google para também recebê-los. O fundo
do mapa vem do OpenStreetMap, que por isso vê quais áreas você olha. `--port` escolhe
a porta e `--no-browser` só mostra o endereço.

Ela é feita para funcionar só com o teclado, com leitor de tela, em telas estreitas e com o alto
contraste e a redução de movimento do sistema. A lista tem em texto todos os imóveis do
mapa.

## Coletores

| Site | Aluguel | Compra | Como é lido | Observações |
|---|---|---|---|---|
| Guarida | sim | ainda não | dados JSON da página de busca | 15 resultados por página e sem parâmetro de página: a faixa de preço é dividida até cada parte caber numa página |
| Auxiliadora Predial | sim | sim | dados da página, com o JSON-LD do schema.org como alternativa | 22 resultados por página; todo tipo de moradia é lido e os tipos são filtrados depois; os contatos de agência e corretor da página nunca são lidos |
| Leindecker | sim | sim | os cartões de anúncio das páginas de busca (elementos renderizados da página); o JSON-LD da página do anúncio | uma busca por tipo de imóvel; sem coordenadas: bairro e enchente ficam a confirmar |
| Máffer Imóveis (plataforma Jetimob) | sim | não: o endereço de compra dele responde "não encontrado" | dados das páginas de busca e de anúncio; o sitemap | uma busca mostra no máximo 64 resultados, então os demais aluguéis vêm do sitemap e são completados pela etapa de leitura; outro site Jetimob é questão de poucas linhas no arquivo da região |
| Foxter | não: só vende | sim | dados das páginas de busca e de anúncio | uma busca mostra os 24 primeiros resultados e o resto vem de um endereço que o `robots.txt` dela proíbe, então a busca é dividida por bairro, área e preço até cada parte caber; coordenadas só na página do anúncio |

Quais outros sites foram conferidos, e por que cada um é coletado ou não, está
em [docs/sources.pt-BR.md](docs/sources.pt-BR.md).

Um site que não atende a modalidade da busca termina a rodada dele como parcial,
com esse motivo, e os outros seguem. Com `neighborhoods.only_listed`, a Auxiliadora e a
Leindecker são consultadas um bairro por vez, em vez da cidade inteira, e a
Foxter com os nomes de todos eles, dividida até onde for preciso.

Um coletor lê os resultados de busca (preço, taxas, área, cômodos, endereço,
coordenadas); a etapa de leitura lê a página de cada anúncio. Uma rodada só conta como completa quando leu tantos
anúncios quanto o site diz ter; menos (ou mais) que isso é gravado como
parcial, com o motivo. Uma taxa ou aluguel impresso como 0 fica como não
informado, porque os sites imprimem 0 tanto para "não tem" quanto para "não
preenchido". As páginas de busca e de anúncio nunca vão para o cache: os
resultados mudam, e a página do anúncio pode trazer os contatos do corretor.

Um imóvel só é reprovado num filtro quando um valor informado viola a regra
(aluguel acima do orçamento, poucos quartos, perto demais de uma camada de
enchente); um valor desconhecido nunca reprova e vai para "a confirmar". Quando
o texto do anúncio não foi lido, ou a página não tinha texto, o que só o texto
diz (dormitórios por extenso, elevador, andar, reforma) vira uma nota só,
"texto do anúncio (não lido)" ou "texto do anúncio (vazio)". Os
pontos da nota vêm só de valores informados, com os pesos da configuração. A
referência de preço é a mediana do preço por m² dos anúncios coletados no mesmo
bairro oficial (pelo menos 5), ou as vendas reais da cidade numa busca de compra
que as peça. Cada imóvel aparece uma vez, pelo anúncio com o
melhor resultado, e no máximo `dedup.max_per_building` por prédio.

Dois anúncios só viram o mesmo imóvel com evidência positiva: mesmo prédio
(mesmo endereço, ou coordenadas a poucos metros) com a mesma área e preço
próximo, ou o mesmo texto. Um valor ausente nunca junta, dois anúncios com
quartos diferentes nunca juntam, e duas unidades do mesmo prédio no mesmo site
ficam separadas, a menos que os textos sejam cópia.

As características lidas da página de cada anúncio têm três estados: sim quando
o texto ou o site informa, não só quando o texto diz ("sem elevador"),
desconhecido nos demais casos. Os dormitórios só contam quando o texto diz
"dormitórios"; dependência, sótão ou quarto reversível deixam a contagem para
confirmar. Chaves na Mão, QuintoAndar e Lopes não são suportados: os termos de uso deles
proíbem coleta automatizada.

## Locais e transporte

Uma busca pode ter quantos `places` (locais) importarem para você: trabalho, um
hospital, uma escola. Nenhum é obrigatório. Cada um é alcançado quando o imóvel
fica a até `max_straight_km` ou, com `max_walk_to_stop_m`, quando um só veículo
liga os dois, sem baldeação, com no máximo essa caminhada em cada ponta e em no
máximo `max_transit_minutes` (opcional). A mesma caminhada, direto até o local,
também basta. Um imóvel que não alcança de nenhum dos
jeitos um local exigido é reprovado; com `required: false` o local só conta nos
pontos de `access`. Um anúncio sem coordenadas fica a confirmar.

`house-hunter transit` lê os horários publicados da região (GTFS), baixados de
novo depois de 30 dias, e a planilha mostra a linha, os minutos estimados de porta
a porta e onde embarcar.

## Mapas de enchente

O arquivo da região oferece mapas, e cada busca, de aluguel ou de compra, escolhe
os que importam em `flood.maps`, cada um com a própria exigência:

```yaml
flood:
  enabled: true
  maps:
    observed_2024: {min_distance_m: 350}                    # mais perto reprova
    flood_1941: {min_distance_m: 0}                         # só dentro da área reprova
    simulation_6_0m: {min_distance_m: 200, required: false} # só conta pontos
```

Sem `min_distance_m`, o mapa usa a distância padrão da região. Sem `maps`, a
busca usa os mapas padrão da região. `min_distance_m: {observed_2024: 350}` logo
abaixo de `flood` é uma forma curta, só com as distâncias: ela também escolhe, então
um mapa que ela não cita não é usado.

Com pontos em `scoring.weights.flood`, um imóvel não ganha nenhum na distância
mínima (ou mais perto) e ganha todos a partir de três vezes essa distância; vale o
mapa em que ele está pior. Um mapa com `required: false` não reprova ninguém.
Depois de escolher outros mapas, rode `house-hunter flood` de novo: até lá a
distância deles fica a confirmar.

Porto Alegre oferece estes; `house-hunter check-config` também os lista:

| Mapa | O que mostra |
|---|---|
| `observed_2024` | a área atingida em maio de 2024, observada no dia 6 (mapa padrão) |
| `simulation_5_3m` | o nível de maio de 2024, 5,30 m, simulado (mapa padrão) |
| `flood_2015`, `flood_1967`, `flood_2023_sep`, `flood_2023_nov`, `flood_1941` | os níveis dessas cheias, 2,94, 3,13, 3,18, 3,46 e 4,75 m, simulados |
| `simulation_5_0m`, `simulation_5_5m`, `simulation_6_0m`, `simulation_6_5m`, `simulation_7_0m` | cenários com a água nesse nível |

## Os mesmos critérios em aluguel e compra

Locais, mapas de enchente, bairros, `max_condo_fee`, `min_discount_pct` e todos os
critérios de nota funcionam nos dois tipos de busca. Só o preço muda: o teto do
total mensal (`max_monthly_total`) é do aluguel, e os tetos do preço pedido e a
referência por vendas reais são da compra. Numa busca de aluguel, o desconto
compara o aluguel por m² com o dos anúncios do bairro.

## Buscas de compra

Com `search.mode: buy`, o preço pedido toma o lugar do total mensal. `max_price` é
obrigatório; o resto é opcional:

- um `max_price_with_parking` maior.
- `min_discount_pct`: quanto o preço por m² precisa estar abaixo da referência
  do bairro, com um `min_discount_pct_with_parking` menor.
- `max_condo_fee`, e `max_condo_fee_exception`: um condomínio entre os dois é
  aceito com vaga, ou com desconto de pelo menos
  `condo_fee_exception_discount_pct`.

`price_reference.source` diz de onde vem a referência. `listings` é a mediana do
preço pedido nos anúncios coletados. `sales` é a mediana de vendas reais, do
arquivo que a região indica em `sales_data` (em Porto Alegre, os registros do
ITBI). `months`, `min_area_m2`, `max_area_m2` e `max_year_built` escolhem quais
vendas são comparáveis ao que você procura, e um bairro com menos de
`min_samples` delas fica sem referência: o desconto fica então a confirmar.
`house-hunter prices` baixa os arquivos e calcula as referências; depois de 30
dias, baixa de novo. O arquivo da região também diz quais tipos de construção
contam (apartamentos, em Porto Alegre) e como a cidade escreve os bairros que
abrevia.

Cada busca precisa do próprio `data_dir`: uma pasta que guarda anúncios de
aluguel recusa uma busca de compra, e vice-versa. `layers_dir` permite que as
duas compartilhem as camadas e os arquivos de vendas baixados.

## Importação assistida

Alguns sites recusam scripts (HTTP 403, página de verificação) ou proíbem a
coleta automatizada nos termos de uso; o House Hunter não contorna isso, nem
entra com o seu login. Os anúncios deles ainda podem entrar na busca: navegue
no site você mesmo, abra cada anúncio que interessar e salve ("Salvar página
como", HTML), depois

```bash
house-hunter import ~/Downloads/anuncios/      # arquivos ou pastas de páginas .html
```

A importação não faz nenhuma requisição. Ela lê o que cada página declara para
os buscadores: os dados schema.org (preço, área, quartos, banheiros, endereço,
ponto no mapa) e o endereço e a descrição da página. O que a página não
declara (muitas vezes condomínio e IPTU) fica a confirmar, e um preço só conta
quando o endereço da página diz se é aluguel ou venda. Cada site vira uma
fonte com o nome do endereço dele (`zapimoveis`, `imovelweb`...), e as etapas
seguintes (repetidos, localização, nota, planilha) tratam os anúncios dele
como os demais. Um site que tem coletor é recusado: colete-o. Dois arquivos
salvos do mesmo anúncio entram uma vez só, e um valor que a página declara
diferente para dois anúncios (um bloco de "imóveis semelhantes") fica a
confirmar. A lista dos
sites levantados, e de quais precisam disto, está em
[docs/sources.pt-BR.md](docs/sources.pt-BR.md).

## Configuração

- `config/example.yaml`: uma busca de aluguel fictícia, toda comentada. Copie
  para `config/local.yaml` e edite.
- `config/example-buy.yaml`: o mesmo para compra. Copie para
  `config/local-buy.yaml`.
- `config/regions/<região>.yaml`: dados públicos de uma região (limites,
  bairros oficiais, camadas de enchente, vendas reais, horários do transporte, sites suportados e
  como cada site escreve a região nas URLs, em `source_settings`). Porto Alegre
  vem como região de exemplo.

As chaves da configuração estão em inglês, como o código. Uma chave que o House
Hunter não conhece, ou que é da outra modalidade, dá erro: um filtro escrito
errado nunca passa em silêncio.

A busca define a modalidade (`rent` para aluguel ou `buy` para compra), os
filtros obrigatórios, os locais que precisam ficar acessíveis, as faixas de
prioridade de bairro, os mapas de enchente e suas distâncias, os pesos do score
(somando 100) e os sites a consultar. Por padrão, um bairro que nenhuma faixa
cita ainda passa, com menos pontos; com `neighborhoods.only_listed: true` ele é
reprovado.

`data_dir` (padrão `data`, relativo à pasta de onde o comando é rodado) guarda o
banco local de estado, `state.sqlite`, o cache de páginas e, a menos que
`layers_dir` indique outra pasta, as camadas baixadas em `layers`. O banco guarda
cada imóvel visto, quando apareceu pela primeira e pela última vez e cada preço
observado. Um imóvel só é marcado como fora do ar depois de uma rodada do site
dele que foi até o fim: uma rodada interrompida por bloqueio ou erro não marca
nada, nem uma rodada que não encontrou anúncio nenhum (mais provável uma página
que mudou do que um site esvaziado de um dia para o outro).

A seção `http` define a pausa entre requisições ao mesmo site
(`delay_seconds`, no mínimo 2; um `Crawl-delay` maior no `robots.txt`
prevalece, e um site que pede mais de 60 segundos é pulado), o máximo de requisições por site numa rodada, um contato opcional
incluído na identificação (User-Agent) e por quanto tempo as páginas baixadas
são reaproveitadas (`cache_hours`; `0` desliga o cache). `read.max_pages_per_site` limita
as páginas de anúncio lidas por site numa rodada (`max_requests_per_site` continua valendo): os melhores anúncios vêm
primeiro e os outros esperam a próxima. Uma página cuja conexão cai ou esgota o
tempo é pedida mais uma vez, depois da mesma pausa. Um site cujo
`robots.txt` não pode ser lido é pulado; um que responde a ele com 403 ou 429
conta como bloqueio.

### Outra cidade

`house-hunter region "Canoas, RS"` grava `config/regions/canoas_rs.yaml` para
qualquer cidade do Brasil, com dados públicos do IBGE: o retângulo do município
e os bairros oficiais (Censo 2022). Depois pede uma página de imóveis para alugar
(à venda, quando o site só vende) a cada site que tem coletor próprio e fica com os que mostram anúncios nessa cidade.
Como o `init`, nunca sobrescreve um arquivo, e o `init` passa a oferecer a nova
cidade.

O que os dados públicos não trazem é avisado e fica desligado até você
acrescentar à mão no arquivo da região, copiando a seção correspondente de
`config/regions/porto_alegre.yaml`:

- **sem camadas de enchente**: não há critério de enchente;
- **sem vendas reais**: uma compra é comparada com os outros anúncios
  (`price_reference.source: listings`);
- **sem horários de transporte**: os locais contam só pela distância em linha
  reta;
- **sem bairros** (o IBGE não tem os do Distrito Federal, do Tocantins e de
  muitas cidades pequenas): o bairro fica a confirmar, e com ele as faixas que
  citam bairros.

Uma cidade que nenhum desses sites atende precisa de um site próprio em
`sources`, como uma imobiliária de uma
[plataforma suportada](docs/sources.pt-BR.md#plataformas), ou de anúncios
trazidos pela [importação assistida](#importação-assistida).

### A planilha

`house-hunter sheet` grava uma linha por imóvel na aba `output.tab`, com os
nomes das colunas em `output.language` (`en` ou `pt-BR`). As linhas são
casadas pela coluna ID. O House Hunter grava só as colunas dele: qualquer
outra coluna (Status, notas da visita, o que você acrescentar) fica como está,
presa à sua linha, e um imóvel que sai do ar mantém a linha, marcado como fora
do ar. Quando se descobre que duas linhas são o mesmo imóvel, uma continua e a
outra fica com as suas notas, marcada como repetida e apontando para ela. Uma
aba que já tem dados mas não tem a coluna ID não foi escrita pelo
House Hunter e é recusada, então uma planilha existente nunca é
sobrescrita por engano.

Duas colunas mostram o bairro: "Bairro (oficial)" vem do ponto no mapa e conta
na nota e nos filtros; "Bairro (anúncio)" é o que o site informa, sem
conferência, e só é mostrado. Uma coluna sua com o mesmo nome de uma coluna do
House Hunter é tratada como dele: renomeie-a antes.

O arquivo `.xlsx` (`output.xlsx_path`) é sempre gravado, só com valores. Cada
versão anterior fica guardada ao lado como `<nome>.<data-hora>.xlsx`, e um
arquivo com algo que uma regravação só com valores perderia (fórmulas, células
mescladas, validação, formatação condicional, gráficos, comentários) é recusado
em vez de achatado. Na planilha do Google, só as células do House Hunter são
gravadas, então as suas células, fórmulas e formatação ali nunca são reenviadas.

Para gravar também numa planilha do Google:

1. `pip install -e ".[sheets]"` (google-auth e requests).
2. Crie uma conta de serviço no Google Cloud, baixe o arquivo da chave e
   guarde-o fora do repositório; compartilhe a planilha com o e-mail da conta
   de serviço (editor).
3. Ponha o ID da planilha em `output.google_sheet_id` no `config/local.yaml`, e
   o caminho do arquivo da chave na variável de ambiente indicada em
   `output.credentials_env` (padrão `GOOGLE_APPLICATION_CREDENTIALS`).

Só essa planilha e essa aba são gravadas.

### O mapa dentro da planilha

`house-hunter map` grava `Code.gs` e `Page.html` em `data_dir/map`. Na planilha,
abra Extensões > Apps Script, cole o `Code.gs`, acrescente um arquivo HTML
chamado `Page` com o `Page.html`, salve, rode `onOpen` uma vez e autorize (só a
pessoa dona da planilha pode). Um menu passa a abrir um mapa interativo dos
imóveis, com cores por faixa e uma lista ordenada pela posição; cada popup
mostra os detalhes do imóvel, o que ainda falta confirmar, as suas próprias
colunas (Status, notas da visita) e o link do anúncio.

O script só lê a planilha. Ele acha as colunas pelo nome, então imóveis novos e
as suas notas aparecem sem gerar o código de novo; gere de novo depois de mudar
`output.tab`, `output.language` ou os locais. A página carrega o Leaflet 1.9.4
do unpkg (conferido pelo hash publicado) e o fundo do mapa do OpenStreetMap.

## Roteiro

| Etapa | Conteúdo |
|---|---|
| 0 | Esqueleto, formato e validação da configuração ✅ |
| 1 | Modelo de dados, estado local entre rodadas, cliente HTTP educado ✅ |
| 2 | Primeiros coletores (Guarida, Auxiliadora), buscas de aluguel ✅ |
| 3 | Leitura de cada anúncio em campos estruturados ✅ |
| 4 | Remoção de repetidos ✅ |
| 5 | Bairro oficial e distância às camadas de enchente ✅ |
| 6 | Filtros, acesso aos locais, referência de preço e score ✅ |
| 7 | Planilha do Google que preserva as suas colunas, e `.xlsx` ✅ |
| 8 | Mapa interativo dentro da planilha (Apps Script + Leaflet) ✅ |
| 9 | Mais coletores (Leindecker; QuintoAndar e Lopes recusados pelos termos) ✅ |
| 10 | Buscas de compra: coleta, desconto sobre vendas reais, exceção de condomínio ✅ |
| 11 | Linha direta de transporte de cada imóvel até os locais que você escolher ✅ |
| 12 | `house-hunter init`: perguntas no terminal que gravam o arquivo da busca ✅ |
| 13 | `house-hunter region`: o arquivo de região de qualquer cidade do Brasil, com dados do IBGE ✅ |
| 14 | `house-hunter app`: critérios, rodadas, resultado e mapa numa página do navegador ✅ |

As limitações conhecidas, guardadas para correção posterior, estão em
[docs/known-limitations.pt-BR.md](docs/known-limitations.pt-BR.md).

## Fontes de dados e créditos

A região de exemplo usa só dados públicos, baixados na hora de rodar e nunca
guardados neste repositório:

- Limites oficiais dos bairros (Lei 12.112/2016): Prefeitura de Porto Alegre,
  CC BY (<https://dadosabertos.poa.br>).
- Camadas de enchente: mapeamento UFRGS/IPH v1.4, CC BY 4.0
  (<https://zenodo.org/records/14617475>): a área diretamente afetada em maio de
  2024 e a simulação hidrostática do pico de 5,30 m.
- Vendas reais (registros do ITBI), usadas só pelas buscas de compra com
  `price_reference.source: sales`: Prefeitura de Porto Alegre, CC BY
  (<https://dadosabertos.poa.br>). Os arquivos baixados, com cada venda, ficam na
  pasta de camadas (ignorada pelo git); os resultados usam só a mediana de cada
  bairro.
- Horários do transporte (GTFS), usados só pelos locais com `max_walk_to_stop_m`:
  Prefeitura de Porto Alegre / EPTC, CC BY (<https://dadosabertos.poa.br>).
- Limites municipais e bairros do Censo 2022, usados só pelas regiões que o
  `house-hunter region` grava: IBGE (<https://www.ibge.gov.br>), arquivos que o
  próprio instituto declara públicos.
- Dados de mapa © colaboradores do OpenStreetMap, ODbL (fundo do mapa);
  biblioteca de mapa Leaflet 1.9.4 (BSD-2-Clause), incluída sem alterações para a
  página do `house-hunter app`, com a sua
  [licença](src/househunter/templates/leaflet-LICENSE.txt).

Não há geocodificação: a maioria dos sites informa coordenadas, e o serviço
público Nominatim proíbe busca automatizada no robots.txt. Um anúncio sem
coordenadas fica sem bairro e sem distância da enchente.

As distâncias da enchente e os tempos de ônibus são estimativas. Confirme
sempre no local.

## Uso responsável

Você responde pelo cumprimento dos termos de uso de cada site que consultar.
Mantenha as pausas padrão, colete só o necessário e não redistribua o texto nem
as fotos dos anúncios.

## Contribuições

O projeto é mantido por uma pessoa e não aceita pull requests por enquanto.
Veja [CONTRIBUTING.md](CONTRIBUTING.md).

## Licença

[MIT](LICENSE)
