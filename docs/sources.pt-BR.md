# Fontes de anúncios (Porto Alegre)

[English](sources.md)

Um levantamento dos sites que anunciam aluguel e venda em Porto Alegre, e por
que cada um é coletado, está planejado ou fica para a importação assistida. De
cada site o levantamento leu o `robots.txt`, a página inicial e, quando ela tem
link, os termos de uso: três ou quatro requisições por site, com pausa, pelo
próprio cliente do House Hunter. Conferido em 26/12/2026; sites mudam, então
confira de novo antes de criar um coletor.

O House Hunter nunca contorna um bloqueio. Um site que recusa scripts (HTTP 403
ou 429, página de verificação, regra do `robots.txt` ou termos que proíbem
coleta automatizada) não é coletado. Os anúncios dele ainda podem entrar na
busca pela importação assistida (`house-hunter import`, veja o README): você
navega no site e salva as páginas que quiser; o House Hunter só lê esses
arquivos.

| Site | Plataforma | robots.txt | Termos de uso | Situação |
|---|---|---|---|---|
| Guarida | própria | busca permitida | nada proíbe | coletado |
| Auxiliadora Predial | própria (Next.js) | busca permitida | nada proíbe | coletado |
| Leindecker | própria | busca permitida | nada proíbe | coletado |
| Máffer Imóveis | Jetimob | busca de aluguel (`/alugar/...`) permitida; `/search/` proibido | sem página de termos | coletado (coletor da plataforma) |
| Imobiliária Linck | Vista (Loft) | `/busca/` proibido; anúncios publicados num sitemap | só política de privacidade | planejado (veja abaixo); importação assistida enquanto isso |
| Bridge Imóveis | Vista (Loft) | parâmetros `tipo=` e `bairro=` proibidos; caminhos de busca permitidos | só políticas de privacidade e cookies | planejado |
| Foxter | própria (Next.js) | busca permitida, `/api` proibido, `Crawl-delay: 10` só para o BingBot (conferido de novo em 28/12/2026) | os termos tratam de quem anuncia, não de quem visita | coletado, para compra (não faz aluguel) |
| Crédito Real | | recusou o acesso num projeto anterior | | só importação assistida |
| ZAP, VivaReal, ImovelWeb, Wimoveis | | respondem HTTP 403 a scripts | | só importação assistida |
| OLX | | | mesmo grupo de ZAP e VivaReal; termos não lidos | só importação assistida (até ler os termos) |
| Casa Mineira | | busca permitida | a página de termos precisa de JavaScript; mesmo grupo do QuintoAndar, cujos termos proíbem raspagem | só importação assistida (até ler os termos) |
| Chaves na Mão, QuintoAndar, Lopes | | | proíbem coleta automatizada | só importação assistida |
| Nestoria | agregador | | | não usado: aponta para anúncios de outros sites |

## Plataformas

Muitas imobiliárias não fazem o próprio site: alugam um de uma plataforma, e
todo site de uma plataforma escreve as páginas do mesmo jeito. Por isso um
coletor por plataforma serve a todas as imobiliárias dela; incluir uma é
questão de poucas linhas no arquivo da região, depois de conferir o
`robots.txt` e os termos dessa imobiliária:

```yaml
sources: [..., uma_imobiliaria]
source_settings:
  uma_imobiliaria:
    platform: jetimob
    base_url: "https://www.example.com.br"
    state: rio-grande-do-sul      # como o site escreve nos caminhos de busca
    city: porto-alegre
```

| Plataforma | Como reconhecer um site | Coletor |
|---|---|---|
| Jetimob | imagens de `jetimgs.com`; caminhos de busca `/alugar/<estado>/<cidade>` | `src/househunter/collectors/jetimob.py` |
| Vista (Loft) | imagens de `cdn.vistahost.com.br` | planejado |

Por que a Vista espera: nos sites vistos, a busca é proibida pelo robots.txt,
então os anúncios viriam do sitemap, cujos endereços não dizem se o anúncio é
de aluguel ou venda; seria preciso ler a página de cada anúncio para saber. A
página do anúncio não tem ponto no mapa próprio e dá o IPTU sem dizer se é
mensal ou anual.
