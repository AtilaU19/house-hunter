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

**L15. O cache de páginas guarda o HTML bruto no disco.** As páginas de
resultados de busca nunca vão para o cache, mas as páginas de anúncio (lidas a
partir da etapa 3) vão, e elas podem trazer nome e contato da imobiliária e do
corretor. O cache fica em `data_dir`, que o git ignora, e os arquivos vencidos
não são apagados.
*Correção:* não guardar também as páginas de anúncio, ou apagar no início de
cada rodada os arquivos do cache mais velhos que `cache_hours`.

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

**L16. Só buscas de aluguel.** As URLs de busca de compra não foram conferidas;
uma busca `buy` termina como rodada parcial com esse motivo, em vez de chutar.
*Correção:* conferir as páginas de busca de compra de cada site e acrescentá-las.

**L17. A Guarida divide por reais inteiros.** Um aluguel com centavos, ou mais
de 15 anúncios com o mesmo preço, não pode ser separado, e a rodada fica
parcial.
*Correção:* dividir por um segundo filtro (quartos ou bairro) quando os preços
empatam.

**L18. A Auxiliadora lê no máximo 100 páginas**, e quando só o JSON-LD está
disponível o total do site é desconhecido, então essa rodada é sempre parcial.

**L19. Os filtros dos sites são mais amplos.** Os sites filtram pelo aluguel,
não pelo total mensal, e uma busca com vários tipos de imóvel pede todos os
tipos. Os filtros da configuração são aplicados por uma etapa posterior, não
pelo coletor.

**L20. Os layouts mudam sem aviso.** Os coletores foram conferidos nas páginas
reais em 24/12/2026 (salvas localmente, nunca commitadas); os testes usam
páginas inventadas com a mesma estrutura. Uma mudança de layout aparece como
rodadas parciais com o motivo em `house-hunter status`, não como dado errado.

**L21. Uma taxa impressa como 0 fica "a confirmar".** Isso também esconde um
zero verdadeiro (sem condomínio, por exemplo) até alguém confirmar.

**L22. Toda rodada lê de novo as páginas de busca.** Elas nunca vão para o
cache, então um segundo `collect` no mesmo dia repete as requisições. É de
propósito: os resultados mudam, e o HTML bruto traz contatos.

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

## Questões em aberto

**L14. Sites listados na região de exemplo e ainda não conferidos.** Se
QuintoAndar, Leindecker e Lopes permitem acesso automatizado é conferido
(robots.txt e termos de uso) antes de os coletores deles serem escritos. O
Chaves na Mão foi conferido e retirado: os termos de uso dele proíbem coleta
automatizada. O robots.txt dele libera um endpoint `/api/mcp` para agentes; não
foi estudado se os termos permitem usá-lo.
