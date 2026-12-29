# Limitações conhecidas

[English](known-limitations.md)

Comportamentos conhecidos, considerados aceitáveis por enquanto e registrados
para serem revistos depois. Cada item diz por que ficou assim e o que o
corrigiria. Quando um for corrigido, remova-o deste arquivo e da versão em
inglês no mesmo commit. Os números não são reaproveitados: uma lacuna é um item corrigido.

## Cliente HTTP (`src/househunter/http.py`)

**L1. Uma página em cache continua sendo usada depois que o site bloqueia ou
muda o robots.txt.** O cache é lido antes de qualquer checagem de bloqueio ou de
robots.txt. Nenhuma requisição é enviada, então nada chega ao site, mas uma
página que o robots.txt agora proíbe ainda pode alimentar as etapas seguintes
até o cache expirar (`http.cache_hours`).
*Correção:* conferir o bloqueio do site e as regras guardadas do robots.txt
antes de devolver uma página do cache, ou apagar o cache do site quando ele
bloqueia.

**L2. Um 403 ou 429 no robots.txt bloqueia o site em vez de significar "tudo
proibido".** A RFC 9309 trata 4xx no robots.txt como "sem regras"; este cliente
é mais restritivo e trata 403/429 como bloqueio, como em qualquer página. O
resultado (nada é baixado) é o mesmo, mas a exceção é `Blocked`, não
`Disallowed`.
*Correção:* nenhuma, a menos que um coletor precise distinguir os dois casos.

**L4. `site.test` e `www.site.test` são sites separados.** Pausa, limite e
bloqueio valem por nome de host, como o robots.txt. Um bloqueio em um nome não
impede requisições ao outro.
*Correção:* permitir que um coletor declare todos os nomes do seu site, para que
compartilhem um único estado.

**L5. `Accept-Language` é fixo em português.** O cabeçalho está no código, o que
serve à região de exemplo, mas não a outras.
*Correção:* ler o idioma do arquivo da região.

## Estado local (`src/househunter/state.py`)

**L6. Dois processos gravando ao mesmo tempo.** O SQLite espera até 5 segundos
por uma trava; depois disso, o erro `database is locked` não vira `StateError`.
As etapas foram pensadas para rodar uma de cada vez.
*Correção:* aumentar o tempo de espera e converter `sqlite3.OperationalError`
em `StateError` em todos os métodos públicos.

**L7. Uma rodada declarada completa é aceita como tal.** Só uma rodada completa
marca como fora do ar os anúncios não vistos. Uma rodada que não encontrou
anúncio nenhum não marca nada, mas um coletor que lê só parte dos resultados e
mesmo assim declara a rodada completa marcaria o resto como fora do ar.
*Correção:* os coletores comparam o número de anúncios lidos com o total
informado pelo site, quando ele informa, antes de declarar a rodada completa.

## Configuração

**L8. `data_dir` é relativo à pasta de onde o comando é rodado**, não ao arquivo
de configuração. Rodar de outra pasta cria um estado novo e vazio.
*Correção:* resolver em relação à pasta do arquivo de configuração, ou mostrar o
caminho absoluto em todo comando (`status` já mostra).

## Coletores (`src/househunter/collectors/`)

**L16. A compra é coletada de dois sites.** Auxiliadora e Leindecker. A busca de
compra da Guarida não foi conferida e o endereço de compra da Máffer respondeu
"não encontrado" em 28/12/2026; nesses, uma busca `buy` termina como rodada parcial com esse motivo, em vez de chutar.
*Correção:* conferir as páginas de compra da Guarida e acrescentar sites que
vendem.

**L59. O IPTU de uma venda na Auxiliadora fica a confirmar.** O site o imprime
sem dizer se é mensal ou anual; ele é guardado como informado no `extra` do
anúncio e não é mostrado nem contado.

**L17. A Guarida divide por reais inteiros.** Quando mais de 15 anúncios têm o
mesmo preço, a busca é lida de novo ordenada pela menor e pela maior área, o
que cobre até 30 deles quando as áreas são diferentes. Um aluguel com centavos,
mais de 30 anúncios com o mesmo preço, ou anúncios empatados que também têm a
mesma área podem não ser separados; a rodada então diz quantos foram lidos e
fica parcial.
*Correção:* dividir por um segundo filtro (quartos ou bairro) quando os preços
empatam.

**L18. A Auxiliadora lê no máximo 100 páginas**, e quando só o JSON-LD está
disponível o total do site é desconhecido, então essa rodada é sempre parcial.

**L19. Os filtros dos sites são mais amplos.** Os sites filtram pelo aluguel,
não pelo total mensal. Um tipo de imóvel para o qual o site não tem palavra faz
a busca pedir todos os tipos ali, inclusive lojas. Os filtros da configuração são aplicados por uma etapa posterior, não
pelo coletor.

**L20. Os layouts mudam sem aviso.** Os coletores foram conferidos nas páginas
reais em 24/12/2026 (salvas localmente, nunca commitadas); os testes usam
páginas inventadas com a mesma estrutura. Uma mudança de layout aparece como
rodadas parciais com o motivo em `house-hunter status`, não como dado errado.

**L21. Um preço ou taxa impresso como 0, ou abaixo de R$ 5, fica "a
confirmar".** Imobiliárias digitam R$ 0,01 ou R$ 1,00 quando não sabem o valor.
Isso também esconde um zero verdadeiro (sem condomínio, por exemplo) e um IPTU de
poucos reais por mês até alguém confirmar. Uma área abaixo de 5 m² fica como não
informada, pelo mesmo motivo. Um valor errado acima desses limites (condomínio
de R$ 10) é mantido como está no anúncio.

**L57. As "Taxas" são o que cada site informa.** As da Guarida são a taxa
de serviço mais um doze avos do seguro incêndio anual, que o total do site deixa
de fora; faltando um dos dois, ficam a confirmar. As da Auxiliadora são o que
sobra do total do próprio site depois de aluguel, condomínio e IPTU: 0 quando
sobra menos de R$ 1, e a confirmar quando um deles falta; um seguro cobrado à
parte e fora desse total não é conhecido.

**L58. Uma busca mais estreita marca anúncios como fora do ar.** Uma rodada
completa marca como fora do ar todo anúncio do site que ela não viu. Depois de
reduzir o orçamento, os tipos de imóvel ou os bairros listados na configuração, anúncios que continuam
no ar mas ficaram fora da nova busca também são marcados, e voltam quando a
busca é ampliada.

**L22. Toda rodada lê de novo as páginas de busca.** Elas nunca vão para o
cache, então um segundo `collect` no mesmo dia repete as requisições. É de
propósito: os resultados mudam, e o HTML bruto traz contatos.

## Páginas de anúncio (`src/househunter/read.py`, `features.py`)

**L23. As características saem do texto por regras.** Elevador, andar,
mobiliado, animais, portaria, fiador, sol e extras vêm de frases em português e
da lista de características do próprio site. Uma característica escrita de jeito
incomum fica desconhecida; uma que só aparece em foto nunca é vista. A descrição
do prédio dentro do texto do anúncio (áreas comuns do condomínio) conta como
informada.

**L24. Os dormitórios do texto são uma pista.** `bedrooms_stated` conta só
"dormitórios"; quando o texto não diz, ou cita dependência, sótão ou quarto
reversível, a contagem fica para uma pessoa confirmar (fotos, visita).

**L25. A leitura se espalha por várias rodadas.** Cada rodada lê no máximo
`read.max_pages_per_site` páginas por site, anúncios novos primeiro e as
melhores notas na frente; o resto espera a próxima rodada.
`http.max_requests_per_site` continua valendo: conta o menor dos dois. Um
anúncio cujo resultado de busca já viola um filtro não é lido; um que só a
página antiga reprovou é lido de novo, por último. Enquanto o
bairro oficial não foi calculado, o que o site informa decide a ordem (com o
desconto esperado nele), nunca o resultado: um anúncio sem coordenadas passa com
bairro, enchente e desconto a confirmar até ser lida uma página com ponto no
mapa, então as primeiras rodadas de uma busca ampla mostram muitos. Um anúncio só é lido de novo depois de `read.refresh_days`.

**L26. Nos textos dos anúncios, só e-mails e telefones são mascarados.** O nome
de um corretor escrito na descrição fica, porque nomes não se distinguem de
outras palavras. Os textos ficam no estado local, que o git ignora.

## Repetidos (`src/househunter/dedup.py`)

**L27. Os limiares estão no código.** Mesmo prédio: mesmo endereço, ou 40 m
(15 m quando os dois endereços são informados e diferem); mesma unidade: área a
até 3 m² ou 5 %, preço a até 15 %, similaridade de texto 0,6 (0,85 no mesmo
site). São ajuste fino, não critério de busca, por isso não estão na
configuração.

**L28. Prédios vizinhos podem parecer um só.** Quando um anúncio tem coordenadas
mas não endereço, outro prédio a até 40 m com a mesma área e aluguel próximo é
tomado como o mesmo prédio.

**L29. Acima de 2.000 anúncios ativos** os anúncios localizados só se comparam
dentro do mesmo endereço ou célula de 100 m (os sem localização continuam
comparados por texto com todos).

**L30. Muitos anúncios no mesmo endereço deixam o processo lento.** Milhares de
anúncios de um prédio em vários sites fazem o agrupamento levar dezenas de
segundos, porque cada par é comparado.

## Localização e enchente (`src/househunter/places.py`)

**L31. Sem geocodificação.** O robots.txt do Nominatim proíbe `/search` e o do
Overpass proíbe `/api/`, então nenhum dos dois é usado. Um anúncio sem
coordenadas fica sem bairro e sem distância da enchente ("a confirmar").
*Correção:* um serviço de geocodificação cujos termos e robots.txt permitam uso
automatizado, ou os eixos de logradouros dos dados abertos da prefeitura
(faixas de numeração por trecho de rua). Os eixos foram conferidos em
28/12/2026 e hoje localizariam poucos anúncios: os que não têm coordenadas em
geral não informam a rua, ou informam a rua sem o número.

**L32. As coordenadas dos sites dentro da região são aceitas.** Coordenadas
fora dos limites da região são o ponto padrão de um site (um deles põe os
anúncios que não consegue localizar em outro estado) e são tratadas como
desconhecidas, com o par original guardado em `extra` do anúncio. Dentro da
região, alguns sites põem o anúncio no centro da rua ou do bairro, não no
prédio; esse ponto pode cair num bairro oficial vizinho. Nada distingue os dois
casos.

**L49. Um ponto padrão dentro da região não é detectado.** Se um site usasse,
por exemplo, o centro da cidade para anúncios que não consegue localizar,
muitos anúncios diferentes dividiriam esse ponto exato e seriam aceitos como
estão.
*Correção:* tratar como desconhecido um ponto exato repetido em muitos anúncios
com endereços diferentes.

**L33. As distâncias da enchente são medidas até 20 km**; mais longe fica
registrado como "mais de 20 km". As camadas são estimativas (veja o README).

**L34. As camadas são baixadas uma vez e nunca atualizadas.** O GeoPackage da
enchente é um download de cerca de 220 MB; a etapa da enchente guarda depois só os
mapas que o arquivo da região cita (cerca de 28 MB em Porto Alegre), e as
distâncias são medidas de novo uma vez. Para atualizar uma camada, ou para usar um
mapa acrescentado depois ao arquivo da região, apague o arquivo dela na pasta de
camadas. Dois arquivos de região que usam a mesma publicação precisam de nomes
diferentes em `flood_dataset.file`, senão cada um descarta os mapas do outro. Uma
conexão que cai é retomada na mesma execução (se o servidor não informa a versão do
arquivo, só o tamanho é comparado); uma execução que termina antes de o arquivo
estar completo o recomeça.

**L35. Sem altitude.** O item de altitude do roteiro não foi feito; as camadas
de enchente já embutem o terreno nos cenários oferecidos.

**L66. Os mapas de enchente simulados são simples.** Fora o `observed_2024`, os
mapas de Porto Alegre são simulações hidrostáticas da UFRGS/IPH, até os das cheias
passadas. A fonte não diz se eles consideram muro, comportas e bombas, nem quanto
podem errar. O glossário dela descreve alguns com outro nível que não o do nome;
os nomes foram confirmados pelas áreas, cada uma contendo a do nível abaixo (941
anúncios comparados em 28/12/2026). Medir leva alguns segundos por mapa para 4.000
anúncios.

**L63. Uma região gerada é um ponto de partida.** Os bairros são os que o IBGE
registrou no Censo 2022, que podem diferir da lei atual da cidade. Os sites são
conferidos com uma página de apartamentos para alugar (à venda, quando o site
nunca aluga), naquele dia: um site que ali só vende, ou que não tinha nada no dia,
fica de fora. Um site de plataforma
compartilhada nunca é encontrado sozinho.

## Nota (`src/househunter/scoring.py`, `rank.py`)

**L36. O transporte é um veículo só, estimado.** A linha direta vem dos horários
publicados da região (GTFS), sem baldeação. A caminhada é a distância em linha
reta mais 25 %, a 4,8 km/h; a espera é metade do intervalo médio de um dia entre
terça e quinta (1 a 20 minutos); e a viagem usa os horários informados quando são
plausíveis, senão a distância a 17 km/h. Em Porto Alegre o arquivo traz só os
ônibus da cidade: nem ônibus metropolitano nem trem, então um local alcançado só
por eles aparece sem linha direta. Quando a região não tem horários, o acesso fica
a confirmar e a etapa avisa.

**L37. No aluguel, a referência de preço vem dos próprios anúncios**, não de
contratos reais: a mediana do preço pedido por m² no mesmo bairro oficial, com
pelo menos 5 anúncios (incluindo o que está sendo avaliado). Uma busca de compra
usa a mesma, a menos que `price_reference.source` seja `sales`.

**L60. A referência de vendas reais é um número por bairro.** Ela não conhece o
estado, o andar nem a rua do que foi vendido, e o valor declarado para o imposto
pode diferir do preço pago. `price_reference` restringe as vendas por área,
idade e data para a busca inteira, não para cada anúncio. Um anúncio sem bairro
oficial não tem referência, então o desconto dele fica a confirmar. O arquivo da
região fixa os tipos de construção que contam: só apartamentos em Porto Alegre,
então uma busca de casas seria comparada com apartamentos (use
`source: listings` nesse caso).

**L62. Algumas regras da referência de vendas estão no código.** Só contam
transmissões de pelo menos 99 % do imóvel, um preço por m² mais de 5 vezes acima
ou abaixo da mediana do bairro é descartado, e os arquivos são baixados de novo
depois de 30 dias.

**L61. O desconto mínimo não varia com os quartos.** O filtro tem um mínimo, e
um menor com vaga.

**L38. As curvas da nota estão no código.** Os pesos são configuráveis; as
formas não: os pontos de orçamento caem de 75 % a 100 % do orçamento, os de
preço por m² de 80 % a 120 % da referência (100 % na compra), os de acesso do
limite a 3× o limite ou, por linha direta, de 15 a 45 minutos.

## Planilha (`src/househunter/sheet.py`, `xlsx.py`, `table.py`)

**L39. O arquivo `.xlsx` guarda só valores.** O House Hunter se recusa a
regravar um arquivo com fórmulas, células mescladas, validação, formatação
condicional, gráficos ou comentários (ele os perderia), então essas anotações
devem ficar na planilha do Google ou em outro arquivo. A formatação das células
(fontes, cores, formatos de data) não é mantida: datas voltam como números. Cada
versão anterior fica guardada como `<nome>.<data-hora>.xlsx`; apague as antigas
à mão.

**L41. Edições nas colunas do House Hunter durante uma rodada são
substituídas.** A aba é lida e depois as colunas do House Hunter são
gravadas; uma mudança feita nesse intervalo numa dessas colunas é substituída.
As suas colunas nunca são gravadas.

**L42. Imóveis novos entram no fim**; a posição é uma coluna. Ordene por ela na
planilha.

**L44. Os IDs são comparados exatamente.** Um ID redigitado à mão (outra caixa,
um erro de digitação) deixa de casar com o imóvel: a linha e as anotações
ficam, e o imóvel ganha uma linha nova. Se isso acontecer, copie as anotações à
mão.

**L43. Uma coluna do House Hunter renomeada passa a ser sua.** O House
Hunter acrescenta a coluna dele de novo no fim e passa a gravar lá; a cópia
renomeada fica com os valores antigos. A troca de `output.language` é tratada
(as colunas são renomeadas).

## Mapa (`src/househunter/mapcode.py`, `templates/`)

**L45. O mapa é instalado à mão.** O código é colado no projeto Apps Script da
planilha e autorizado pela pessoa dona dela; o House Hunter não o publica.
Gere e cole de novo depois de mudar a aba, o idioma ou os locais.

**L46. O mapa precisa de internet.** A página carrega o Leaflet do unpkg e o
fundo do OpenStreetMap (dentro da política de uso dos tiles, adequada ao mapa de
uma pessoa). Imóveis sem coordenadas não aparecem no mapa, só na planilha.

## Página no navegador (`src/househunter/app.py`, `searchform.py`, `templates/app.*`)

**L67. Salvar uma busca pela página apaga os comentários do arquivo.** O arquivo é
escrito de novo a partir dos valores. As chaves que o formulário não mostra são
mantidas, e a versão anterior, com os comentários, é copiada para `config/backups/`,
que nunca é limpa. A faixa de todos os bairros que nenhuma outra cita é
escrita por último, o único lugar em que as outras valem.
*Correção:* uma biblioteca de YAML que mantenha comentários, mais uma dependência.

**L68. O formulário não mostra todas as chaves.** Pausas, cache, `dedup`, de quanto em
quanto tempo as páginas são relidas, as regras das vendas comparáveis e o arquivo, a
aba e o idioma da saída são mudados no arquivo. Elas mantêm o valor quando a página
salva.
*Correção:* acrescentá-las ao formulário conforme as pessoas pedirem.

**L69. As mensagens das etapas são em inglês.** O nome e o andamento de cada etapa são
traduzidos, mas o texto em "Ver mensagens" é o que os comandos escrevem.
*Correção:* chaves de mensagem no lugar de frases em todas as etapas.

**L70. Parar uma rodada descarta o site que está sendo coletado.** O que as etapas
anteriores terminaram fica, mas os anúncios do site em andamento não são gravados,
para nenhum ser marcado como fora do ar por engano. A rodada também depende do
programa: fechá-lo a interrompe.
*Correção:* gravar uma coleta interrompida como parcial.

**L71. Os mapas de enchente são desenhados simplificados.** Manchas menores que
2.500 m² ficam de fora e o contorno pode ter um erro de cerca de 12 m na tela. As
distâncias usam o mapa completo.

**L72. A página não foi testada com um leitor de tela real.** Nomes, estados, foco e
anúncios foram conferidos no navegador, pelo teclado e com o axe-core (nenhuma
violação), não ouvindo o NVDA, o VoiceOver ou o Orca.
*Correção:* uma sessão com um deles e uma pessoa que o use.

## Programa instalado (`src/househunter/desktop.py`, `window.py`, `packaging/`)

**L73. O instalador não tem assinatura digital.** O Windows avisa disso, e um antivírus
pode retê-lo.
*Correção:* um certificado pago.

**L74. Ele não se atualiza nem avisa que há versão nova.** Um site que muda deixa de ser
lido até a pessoa instalar um arquivo mais novo.

**L75. A planilha do Google ainda precisa de uma variável de ambiente** com o caminho da
chave da conta de serviço. No programa instalado, o caminho normal é o arquivo `.xlsx`.

**L76. O arquivo do Linux precisa de um computador Intel ou AMD de 64 bits e da glibc 2.35
ou mais nova** (Ubuntu 22.04, Debian 12, Fedora 36 e os seguintes). Não roda no Alpine nem
em ARM.

**L77. A janela leva um navegador dentro, que só é corrigido com uma versão nova do
programa.** Ele abre apenas a página do House Hunter e as imagens do mapa; os outros sites
abrem no navegador da pessoa. No Linux que não deixa um programa isolar as suas partes,
como o Ubuntu 24.04, ele roda sem esse isolamento.

## Leindecker (`src/househunter/collectors/leindecker.py`)

**L47. Os anúncios da Leindecker não têm coordenadas.** Nem os cartões da busca
nem a página do anúncio as trazem (o endereço é só o bairro), então o bairro
oficial e a distância da enchente ficam a confirmar, e a faixa do bairro fica
desconhecida. A planilha mostra o bairro que o site informa numa coluna
própria, "Bairro (anúncio)": ele não é conferido e não conta na nota nem nos
filtros.

**L48. Os cartões da Leindecker são lidos de elementos renderizados da
página**, que mudam com mais facilidade que dados: uma mudança de layout
aparece como rodadas parciais com o motivo (nenhum cartão e nenhum total na
primeira página). O site não publica coordenadas, veja a L47. As páginas dele
também se sobrepõem (a ordem muda enquanto a rodada lê: um anúncio pode
aparecer em duas páginas e outro em nenhuma), então uma rodada pode ler menos
anúncios que o total e ficar parcial. Buscas limitadas a bairros (`only_listed`)
são mais curtas e sofrem menos com isso.

## Foxter (`src/househunter/collectors/foxter.py`)

**L64. Mais de 24 imóveis iguais em bairro, área e preço não são todos lidos.**
O site mostra 24 resultados por busca e o resto vem de um endereço que o
`robots.txt` proíbe, então a busca é dividida por esses três até não haver mais
como dividir. Imóveis acima de 1.000 m², onde o filtro de área do site termina,
também podem faltar numa busca dividida. A rodada fica então como parcial, e
nada é marcado como fora do ar. Uma busca ampla leva centenas de requisições:
quando `http.max_requests_per_site` é menor que isso, a rodada para ali, parcial.

**L65. A página tem dois pontos no mapa.** Ficam a centenas de metros um do
outro. O coletor usa o que bate com os anúncios de outro site no mesmo número da
rua: de 84 endereços comparados em 28/12/2026, 81 ficaram a até 90 m (mediana de
5 m) e 3 a cerca de 1 km. Qual dos sites erra num caso desses não é detectado.

## Plataforma Jetimob (`src/househunter/collectors/jetimob.py`)

**L50. Uma busca da Jetimob mostra no máximo 64 resultados** (8 páginas de 8),
e o endereço dela não tem filtro de preço, tipo ou quartos (um tipo no caminho
é ignorado). Os demais aluguéis da cidade vêm do sitemap do site, conhecidos só
pelo endereço (tipo e quartos): preço, taxas, área e ponto no mapa só são
conhecidos quando a etapa de leitura lê a página de cada um, o que ela faz com
todos que o endereço não descarta.

**L51. Um anúncio removido da Jetimob não é reconhecido como removido.** Ainda
não se sabe como a plataforma responde nesse caso, então a leitura da página
falha, e o anúncio só sai do ar quando a busca deixa de mostrá-lo.

**L52. Um ponto aproximado no mapa só é descartado depois que a página do
anúncio é lida.** A plataforma marca isso na página do anúncio; até lá, o
ponto do resultado de busca é usado para o bairro e a distância da enchente. Esse
ponto sozinho nunca impede a leitura de um anúncio.

**L53. O campo de mobília da plataforma não é lido**, porque o significado dos
códigos dele não está documentado; o texto do anúncio continua dizendo.

## Importação assistida (`src/househunter/importer.py`)

**L54. Um anúncio importado nunca sai do ar sozinho.** Páginas salvas não
dizem nada dos anúncios que não foram salvos, então uma importação nunca é
completa. Importe a página de novo para atualizar; um anúncio retirado fica na
planilha até você marcá-lo lá.

**L55. Só o que a página salva declara para os buscadores é lido** (dados
schema.org e metatags), não o layout. Um site cujas páginas trazem pouco disso
rende pouco: muitas vezes sem condomínio nem IPTU (a confirmar), e sem bairro
além do que o ponto no mapa dá. Uma página salva sem o próprio endereço (link
canônico, og:url ou a nota "saved from" do navegador) é ignorada.

**L56. Uma página que também descreve outros anúncios perde o que eles
divergem.** Algumas páginas de anúncio trazem "imóveis semelhantes" nos dados
schema.org. Um valor dito de formas diferentes por dois deles (quartos,
preço...) não tem como ser separado e fica a confirmar, assim como um valor
que só um dos imóveis listados declara; os dados da própria imobiliária
(vendedor, publicador) nunca são lidos como do anúncio. Uma página assim pode
perder a maior parte dos valores: a descrição dela nas metatags continua sendo
lida. No sentido contrário, um anúncio relacionado que não declare nada em
conflito (sem preço, sem quartos próprios) não se distingue de um segundo
bloco do mesmo anúncio, e pode emprestar o título ou o texto. Área em outra
unidade que não metro quadrado fica a confirmar, sem conversão.

## Gate de revisão (`.claude/skills/commit-review/`)

**L9. O gate não tem testes automatizados.** Foi conferido à mão em
repositórios de rascunho.
*Correção:* um teste que monta um repositório de rascunho com commits bons e
ruins conhecidos e roda o script.

**L10. Só mensagens de commit.** A checagem de atribuição lê as mensagens de
commit; descrições de pull request são lidas a olho.

**L11. Requisitos de plataforma.** O script precisa de bash 4 ou mais novo (o
macOS vem com o 3.2) e espera `.venv/bin/python`; no Windows, defina
`HH_PYTHON` com o `Scripts/python.exe` do ambiente virtual.

## Integração contínua

**L12. As GitHub Actions são fixadas por tag, não por hash de commit.** Uma tag
movida mudaria o que roda.
*Correção:* fixar cada action no hash completo do commit.

**L13. Python 3.11 a 3.13 só são testados no CI.** O desenvolvimento local usa
o 3.10.
