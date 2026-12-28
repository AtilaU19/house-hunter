# Listing sources (Porto Alegre)

[Português](sources.pt-BR.md)

A survey of the sites that list rentals and sales in Porto Alegre, and why each
one is collected, planned, or left to the assisted import. For each site the
survey read its `robots.txt`, its home page and, when the home page links one,
its terms of use: three or four requests per site, with a pause, through House
Hunter's own client. Checked on 2026-12-26; sites change, so check again before
adding a collector.

House Hunter never works around a block. A site that refuses scripts (HTTP 403
or 429, a verification page, a `robots.txt` rule or terms that forbid automated
collection) is not collected. Its listings can still enter the search through
the assisted import (`house-hunter import`, see the README): you browse the
site yourself and save the pages you want; House Hunter only reads those files.

| Site | Platform | robots.txt | Terms of use | Status |
|---|---|---|---|---|
| Guarida | own | search allowed | none forbids it | collected |
| Auxiliadora Predial | own (Next.js) | search allowed | none forbids it | collected |
| Leindecker | own | search allowed | none forbids it | collected |
| Máffer Imóveis | Jetimob | rent search (`/alugar/...`) allowed; `/search/` disallowed | no terms page | collected (platform collector) |
| Imobiliária Linck | Vista (Loft) | `/busca/` disallowed; listings published in a sitemap | privacy policy only | planned (see below); assisted import meanwhile |
| Bridge Imóveis | Vista (Loft) | `tipo=` and `bairro=` parameters disallowed; search paths allowed | privacy and cookie policies only | planned |
| Foxter | own (Next.js) | search allowed, `/api` disallowed, `Crawl-delay: 10` for BingBot only (checked again on 2026-12-28) | terms cover owners who publish, not visitors | collected, for buy searches (it does not rent) |
| Crédito Real | | refused access in an earlier project | | assisted import only |
| ZAP, VivaReal, ImovelWeb, Wimoveis | | answer HTTP 403 to scripts | | assisted import only |
| OLX | | | same group as ZAP and VivaReal; terms not read | assisted import only (until its terms are read) |
| Casa Mineira | | search allowed | the terms page needs JavaScript; same group as QuintoAndar, whose terms forbid scraping | assisted import only (until its terms are read) |
| Chaves na Mão, QuintoAndar, Lopes | | | forbid automated collection | assisted import only |
| Nestoria | aggregator | | | not used: it links to other sites' listings |

## Platforms

Many agencies do not build their own site: they rent one from a platform, and
every site of a platform writes its pages the same way. A collector per
platform therefore serves every agency on it; adding one is a few lines in the
region file, after checking that agency's own `robots.txt` and terms:

```yaml
sources: [..., some_agency]
source_settings:
  some_agency:
    platform: jetimob
    base_url: "https://www.example.com.br"
    state: rio-grande-do-sul      # as the site writes it in its search paths
    city: porto-alegre
```

| Platform | How a site is recognized | Collector |
|---|---|---|
| Jetimob | images from `jetimgs.com`; search paths `/alugar/<state>/<city>` | `src/househunter/collectors/jetimob.py` |
| Vista (Loft) | images from `cdn.vistahost.com.br` | planned |

Why Vista waits: on the sites seen, its search is disallowed by robots.txt,
so listings would come from the sitemap, whose addresses do not say whether a
listing is for rent or sale; every listing page would have to be read to know.
The listing page has no map point of its own and gives the property tax
without saying whether it is monthly or yearly.
