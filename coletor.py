"""
Coletor de lotes de motos de leilão -> gera lotes.json para o painel.

Uso:
    pip install requests beautifulsoup4
    python coletor.py

Cada leiloeiro tem um "adaptador": uma função que devolve uma lista de lotes
no formato abaixo. Os seletores CSS mudam de site para site, então ajuste
cada adaptador depois de inspecionar a página do leiloeiro.

Antes de coletar: leia os termos de uso e o robots.txt de cada site, mantenha
um intervalo entre requisições e prefira APIs/feeds quando existirem.

Formato de cada lote:
    leiloeiro, lote, titulo, ano, km, lance, fipe, comitente,
    descricao, local, data_leilao, url
"""
import json
import re
import time
import unicodedata
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "MotoLeilaoBot/0.1 (uso pessoal)"}
HEADERS_SUPERBID = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
PAUSA = 3  # segundos entre requisições

URL_SUPERBID_API = "https://offer-query.superbid.net/seo/offers/"
URL_FIPE_MOTOS = "https://parallelum.com.br/fipe/api/v1/motos"
LANCE_MINIMO_SUPERBID = 300.0
MAX_CONSULTAS_FIPE = 90
BLOQUEIO_SUPERBID_RE = re.compile(
    r"\b(sucata|inserv[ií]vel|pe[cç]a|pe[cç]as|kit\b|quadriciclo|vestu[aá]rio|[oó]rg[aã]o|suporte|carenagem)\b",
    re.IGNORECASE,
)
ESTADOS_BR = (
    "AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|TO"
)
NOMES_ESTADO_PARA_UF = {
    "acre": "AC",
    "alagoas": "AL",
    "amapa": "AP",
    "amazonas": "AM",
    "bahia": "BA",
    "ceara": "CE",
    "distrito federal": "DF",
    "espirito santo": "ES",
    "goias": "GO",
    "maranhao": "MA",
    "mato grosso": "MT",
    "mato grosso do sul": "MS",
    "minas gerais": "MG",
    "para": "PA",
    "paraiba": "PB",
    "parana": "PR",
    "pernambuco": "PE",
    "piaui": "PI",
    "rio de janeiro": "RJ",
    "rio grande do norte": "RN",
    "rio grande do sul": "RS",
    "rondonia": "RO",
    "roraima": "RR",
    "santa catarina": "SC",
    "sao paulo": "SP",
    "tocantins": "TO",
}
CIDADE_SEM_UF_PARA_UF = {
    "macapa": "AP",
    "belo horizonte": "MG",
    "curitiba": "PR",
    "maringa": "PR",
    "sao paulo": "SP",
    "rio de janeiro": "RJ",
    "fortaleza": "CE",
    "recife": "PE",
    "goiania": "GO",
    "campo grande": "MS",
    "florianopolis": "SC",
    "salvador": "BA",
    "manaus": "AM",
    "belem": "PA",
    "porto alegre": "RS",
    "brasilia": "DF",
    "vitoria": "ES",
    "cuiaba": "MT",
    "joao pessoa": "PB",
    "teresina": "PI",
    "natal": "RN",
    "aracaju": "SE",
    "maceio": "AL",
    "sao luis": "MA",
    "porto velho": "RO",
    "boa vista": "RR",
    "palmas": "TO",
    "rio branco": "AC",
}
TERMOS_ENDERECO_RE = re.compile(
    r"\b(bairro|rua|av|avenida|rodovia|estrada|alameda|travessa|lote|ano|placa|chassi|final|centro|visita[cç][aã]o)\b",
    re.IGNORECASE,
)
MARCAS_CONHECIDAS = (
    "HONDA",
    "YAMAHA",
    "SUZUKI",
    "KAWASAKI",
    "BMW",
    "TRIUMPH",
    "DAFRA",
    "HAOJUE",
    "SHINERAY",
    "AVELLOZ",
    "ROYAL ENFIELD",
    "DUCATI",
    "HARLEY-DAVIDSON",
    "KASINSKI",
    "SUNDOWN",
    "BULL",
    "TRAXX",
)


def num(texto):
    """'R$ 12.500,00' -> 12500.0"""
    if not texto:
        return 0
    limpo = re.sub(r"[^\d,]", "", texto).replace(",", ".")
    return float(limpo) if limpo else 0


def baixar(url):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    time.sleep(PAUSA)
    return BeautifulSoup(r.text, "html.parser")


# ---------------------------------------------------------------- adaptadores
DIAG = []              # diagnóstico de cada página aberta (vai para copart_debug.json)
RESPOSTAS_COPART = []  # respostas JSON recebidas pela página da Copart


def abrir(pg, url, nome):
    """Abre a página sem esperar a rede 'parar' (sites com anúncios e rastreadores
    nunca param, e isso causava o erro de timeout) e registra o que apareceu,
    para sabermos se a página carregou ou se o site bloqueou o robô."""
    info = {"nome": nome, "url": url}
    DIAG.append(info)
    try:
        pg.goto(url, wait_until="domcontentloaded", timeout=60000)
        pg.wait_for_timeout(8000)
        info["titulo"] = pg.title()
        info["texto"] = pg.inner_text("body")[:800]
    except Exception as erro:
        info["erro"] = str(erro)[:300]
        raise


def adaptador_exemplo():
    """Modelo a copiar para cada leiloeiro. Troque a URL e os seletores."""
    url = "https://www.exemplo-leiloeiro.com.br/motos"  # <- URL real da listagem
    soup = baixar(url)
    lotes = []
    for card in soup.select(".lote-card"):  # <- seletor do card de cada lote
        lotes.append({
            "leiloeiro": "Exemplo",
            "lote": card.select_one(".numero").get_text(strip=True),
            "titulo": card.select_one(".titulo").get_text(strip=True),
            "ano": int(card.select_one(".ano").get_text(strip=True)[:4]),
            "km": int(num(card.select_one(".km").get_text())),
            "lance": num(card.select_one(".lance").get_text()),
            "fipe": 0,  # preenchido em enriquecer_fipe()
            "comitente": card.select_one(".comitente").get_text(strip=True),
            "descricao": card.select_one(".descricao").get_text(" ", strip=True),
            "local": card.select_one(".local").get_text(strip=True),
            "data_leilao": card.select_one(".data").get_text(strip=True),
            "url": card.select_one("a")["href"],
        })
    return lotes


def _normalizar_sem_acento(texto):
    normalizado = unicodedata.normalize("NFKD", texto or "")
    sem_acentos = "".join(ch for ch in normalizado if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", sem_acentos).strip().lower()


def _limpar_html_superbid(html_texto):
    sem_tags = re.sub(r"<[^>]+>", " ", html_texto or "")
    return re.sub(r"\s+", " ", sem_tags).strip()


def _observacoes_superbid(desc_limpa):
    texto = re.sub(r"\s+", " ", desc_limpa or "").strip()
    if not texto:
        return ""

    m_obs = re.search(
        r"\bOBSERVA[ÇC][ÕO]ES?\s*:?\s*(.+)$",
        texto,
        re.IGNORECASE,
    )
    if m_obs:
        trecho_obs = m_obs.group(1).strip(" :-")
        trecho_obs = re.split(
            r"\bBENEF[ÍI]CIO\s+TRIBUT[ÁA]RIO\b",
            trecho_obs,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        return trecho_obs[:320]

    sem_cabecalho = re.sub(
        r"^(?:LOTE\s*:\s*\S+\s+)?.*?(?=\b(?:D[ÉE]BITOS?|AVARIAS?|PRAZO|RETIRADA|VISITA[ÇC][ÃA]O|MULTAS?|LICENCIAMENTO|IPVA)\b)",
        "",
        texto,
        flags=re.IGNORECASE,
    ).strip(" :-")
    if sem_cabecalho:
        return sem_cabecalho[:320]

    sem_ficha = re.sub(
        r"^(?:LOTE\s*:\s*\S+\s+)?.*?(?:CHASSI/MOTOR\s*:\s*[^G]+)?(?:GRAVAME\s*:\s*\S*\s*)?",
        "",
        texto,
        flags=re.IGNORECASE,
    ).strip(" :-")
    return (sem_ficha or texto)[:320]


def _documento_superbid(offer):
    product = offer.get("product") or {}
    attachments = product.get("attachments") or []
    for item in attachments:
        if not isinstance(item, dict):
            continue
        tipo = str(item.get("type") or "").lower()
        mime = str(item.get("contentType") or "").lower()
        if tipo == "photo" or mime.startswith("image/"):
            continue
        link = str(item.get("link") or "").strip()
        if not link:
            continue
        nome = str(
            item.get("originalFileName")
            or item.get("fileName")
            or "documento.pdf"
        ).strip()
        return link, nome
    return "", ""


def _fotos_superbid(offer):
    fotos = []
    vistos = set()

    def add_url(u):
        s = str(u or "").strip()
        if not s or not s.startswith(("http://", "https://")):
            return
        if s not in vistos:
            vistos.add(s)
            fotos.append(s)

    product = offer.get("product") or {}
    attachments = product.get("attachments") or []
    for item in attachments:
        if not isinstance(item, dict):
            continue
        tipo = str(item.get("type") or "").lower()
        mime = str(item.get("contentType") or "").lower()
        if tipo == "photo" or mime.startswith("image/"):
            add_url(item.get("link") or item.get("thumbnailUrl"))

    add_url(offer.get("thumbnailUrl") or product.get("thumbnailUrl"))
    return (fotos[0] if fotos else ""), fotos[:12]


def _slug_superbid(titulo):
    slug = re.sub(r"[^a-z0-9]+", "-", _normalizar_sem_acento(titulo)).strip("-")
    return slug or "lote"


def _ano_superbid(titulo, desc_limpa):
    for fonte in (titulo, desc_limpa):
        m4 = re.search(r"\b(19\d{2}|20[0-2]\d)\b", fonte or "")
        if m4:
            return int(m4.group(1))
        m2 = re.search(r"\b(\d{2})/\d{2}\b", fonte or "")
        if m2:
            yy = int(m2.group(1))
            return 1900 + yy if yy >= 70 else 2000 + yy
    return 0


def _uf_de_valor(valor):
    if not valor:
        return ""
    s = str(valor).strip()
    up = s.upper()
    if re.fullmatch(rf"(?:{ESTADOS_BR})", up):
        return up
    chave = _normalizar_sem_acento(s)
    if chave in NOMES_ESTADO_PARA_UF:
        return NOMES_ESTADO_PARA_UF[chave]
    m_uf = re.search(rf"\b({ESTADOS_BR})\b", up)
    return m_uf.group(1) if m_uf else ""


def _local_superbid(offer, texto_analise):
    texto = re.sub(r"\s+", " ", texto_analise or "").strip()
    seller = offer.get("seller") or {}
    location = offer.get("location") or {}
    auction = offer.get("auction") or {}

    cidade = (
        location.get("city")
        or seller.get("city")
        or auction.get("city")
        or ""
    ).strip()

    uf = ""
    for fonte in (location, seller, auction):
        for campo in ("state", "uf", "stateCode", "region"):
            uf = _uf_de_valor(fonte.get(campo))
            if uf:
                break
        if uf:
            break

    for m_cid_uf in re.finditer(
        rf"\b([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s\']{{2,32}}?)\s*(?:/|-|–)\s*({ESTADOS_BR})(?=$|[\s,.;:)\]])",
        texto,
        re.IGNORECASE,
    ):
        cid = re.sub(r"\s+", " ", m_cid_uf.group(1)).strip(" ,;-")
        uf_texto = m_cid_uf.group(2).upper()
        if (
            len(cid) >= 3
            and not TERMOS_ENDERECO_RE.search(cid)
            and not re.search(rf"\b(?:{ESTADOS_BR}|BH)\b", cid, re.IGNORECASE)
        ):
            return f"{cid.title()} - {uf_texto}"

    if not uf and cidade:
        uf = CIDADE_SEM_UF_PARA_UF.get(_normalizar_sem_acento(cidade), "")

    if not uf and re.search(r"\bBH\s*-\s*MG\b", texto, re.IGNORECASE):
        return "Belo Horizonte - MG"

    if not uf:
        m_uf = re.search(
            rf"\(({ESTADOS_BR})\)|\bUF[:\s]*({ESTADOS_BR})\b|(?:^|[\s/–-])({ESTADOS_BR})(?=$|[\s,.;:)\]])",
            texto,
            re.IGNORECASE,
        )
        if m_uf:
            uf = ((m_uf.group(1) or m_uf.group(2) or m_uf.group(3)) or "").upper()

    if cidade and uf:
        return f"{cidade.title()} - {uf}"
    return uf or (cidade.title() if cidade else "Brasil")


def _formatar_data_hora_br(valor):
    s = str(valor or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T\s](\d{2}:\d{2}(?::\d{2})?))?", s)
    if m:
        data_br = f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
        return f"{data_br} às {m.group(4)}" if m.group(4) else data_br
    return s


def _datas_superbid(offer):
    auction = offer.get("auction") or {}
    abertura_raw = (
        offer.get("startDate")
        or offer.get("initialDate")
        or offer.get("openDate")
        or offer.get("openingDate")
        or auction.get("startDate")
        or auction.get("initialDate")
        or auction.get("openDate")
        or ""
    )
    encerramento_raw = (
        offer.get("endDate")
        or offer.get("closeDate")
        or offer.get("closingDate")
        or auction.get("endDate")
        or ""
    )
    return (
        str(abertura_raw).strip(),
        str(encerramento_raw).strip(),
        _formatar_data_hora_br(abertura_raw),
        _formatar_data_hora_br(encerramento_raw),
    )


def adaptador_superbid(max_paginas=15, page_size=30):
    """Superbid Exchange via API JSON de ofertas de motocicletas."""
    lotes, vistos = [], set()
    for pagina in range(1, max_paginas + 1):
        params = {
            "filter": "",
            "locale": "pt_BR",
            "orderBy": "score:desc",
            "pageNumber": pagina,
            "pageSize": page_size,
            "portalId": "[2,15]",
            "preOrderBy": "orderByFirstOpenedOffersAndSecondHasPhoto",
            "requestOrigin": "marketplace",
            "searchType": "opened",
            "timeZoneId": "America/Sao_Paulo",
            "urlSeo": "https://www.superbid.net/categorias/carros-motos/motos/motocicletas",
        }
        url_api = f"{URL_SUPERBID_API}?{urlencode(params)}"
        resp = requests.get(url_api, headers=HEADERS_SUPERBID, timeout=30)
        resp.raise_for_status()
        payload = resp.json()

        ofertas = payload.get("offers") or []
        if not ofertas:
            break

        for o in ofertas:
            offer_id = str(o.get("id") or "")
            if not offer_id or offer_id in vistos:
                continue

            titulo = ((o.get("product") or {}).get("shortDesc") or "").strip()
            desc_raw = ((o.get("offerDescription") or {}).get("offerDescription") or "")
            desc_limpa = _limpar_html_superbid(desc_raw)
            texto_analise = f"{titulo} {desc_limpa}"

            lance = float(o.get("price") or 0)
            if BLOQUEIO_SUPERBID_RE.search(texto_analise) or lance < LANCE_MINIMO_SUPERBID:
                continue

            vistos.add(offer_id)
            _, end_raw, abertura_br, encerramento_br = _datas_superbid(o)
            auction_desc = ((o.get("auction") or {}).get("desc") or "Superbid").strip()
            seller_name = ((o.get("seller") or {}).get("name") or auction_desc).strip()
            observacoes_final = _observacoes_superbid(desc_limpa)
            doc_url, doc_nome = _documento_superbid(o)
            foto_url, fotos = _fotos_superbid(o)

            lotes.append({
                "leiloeiro": "Superbid",
                "lote": str(o.get("lotNumber") or ""),
                "titulo": titulo,
                "ano": _ano_superbid(titulo, desc_limpa),
                "km": None,
                "lance": lance,
                "fipe": 0,
                "comitente": seller_name,
                "descricao": observacoes_final,
                "local": _local_superbid(o, texto_analise),
                "data_abertura": abertura_br,
                "data_encerramento": encerramento_br,
                "data_leilao": end_raw[:10],
                "url": f"https://www.superbid.net/oferta/{_slug_superbid(titulo)}-{offer_id}",
                "doc_url": doc_url,
                "doc_nome": doc_nome,
                "foto_url": foto_url,
                "fotos": fotos,
            })

        total = int(payload.get("total") or 0)
        if total > 0 and pagina * page_size >= total:
            break
        time.sleep(PAUSA)

    print(f"[superbid] {len(lotes)} lotes coletados")
    return lotes


# Copart: motos de 2016 a 2027 nas condições FINANCIAMENTO, FROTA e USO NORMAL.
PATIOS_COPART = {
    "EMBÚ DAS ARTES - SP": 2,
    "ITAQUAQUECETUBA - SP": 46,
    "TODOS OS PÁTIOS": None,
}

# Condições da Copart que indicam sinistro (o painel descarta esses lotes).
SINISTRO = ("COLISÃO", "ROUBO/FURTO", "ENCHENTE", "QUEIMADO", "SINISTRADO")

JS_BUSCA = """async ([url, corpo]) => {
  const r = await fetch(url, {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: corpo});
  return await r.json();
}"""


def url_copart(nome, numero):
    from urllib.parse import quote
    patio = f",%22%23PhysicalYardNo:{numero}%22" if numero is not None else ""
    condicoes = (
        "%22(condicao:%5C%22FINANCIAMENTO%5C%22%20OR%20"
        "condicao:%5C%22FROTA%5C%22%20OR%20"
        "condicao:%5C%22USO%20NORMAL%5C%22)%22"
    )
    return (
        "https://www.copart.com.br/vehicleFinderSearch/?searchStr="
        "%7B%22MISC%22:%5B%22categoria:Motos%22,%22%23LotYear:%5B2016%20TO%202027%5D%22,"
        + condicoes
        + patio +
        "%5D,%22sortByZip%22:false,%22buyerEnteredZip%22:null,%22milesAway%22:null%7D%20"
        "&displayStr=Motos,%5B2016%20TO%202027%5D," + quote(nome)
    )


def _primeiro_campo(dicionario, chaves):
    if not isinstance(dicionario, dict):
        return ""
    for chave in chaves:
        val = dicionario.get(chave)
        if val is not None:
            s = str(val).strip()
            if s and s.lower() not in ("null", "none", "n/a", "na", "-"):
                return s
    return ""


def _documento_copart(c, detalhes=None, doc_condicoes_url=""):
    if doc_condicoes_url:
        return doc_condicoes_url, "CondicoesEspecificas.pdf"
    for fonte in (detalhes, c):
        if not isinstance(fonte, dict):
            continue
        url_doc = _primeiro_campo(
            fonte,
            [
                "condicoesEspecificasUrl",
                "specificConditionsUrl",
                "condicoesUrl",
            ],
        )
        if url_doc:
            if url_doc.startswith("/"):
                url_doc = "https://www.copart.com.br" + url_doc
            return url_doc, "CondicoesEspecificas.pdf"
    return "", ""


def _fotos_copart(c, detalhes=None, fotos_pagina=None):
    fotos = []
    vistos = set()

    def add_url(u):
        s = str(u or "").strip()
        if not s:
            return
        if s.startswith("//"):
            s = "https:" + s
        elif s.startswith("/"):
            s = "https://www.copart.com.br" + s
        if not s.startswith(("http://", "https://")):
            return
        low = s.lower()
        if any(x in low for x in ("logo", "icon", "sprite", "avatar", "banner", "acharpecas", "copartselect")):
            return
        if s not in vistos:
            vistos.add(s)
            fotos.append(s)

    for fonte in (detalhes, c):
        if not isinstance(fonte, dict):
            continue
        for chave in ("images", "lotImages", "photoUrls", "imageUrls", "photos"):
            arr = fonte.get(chave)
            if isinstance(arr, list):
                for item in arr:
                    if isinstance(item, str):
                        add_url(item)
                    elif isinstance(item, dict):
                        add_url(item.get("url") or item.get("src") or item.get("link") or item.get("fullUrl"))
        for chave in ("tims", "tmic", "imageUrl", "thumbnailUrl", "fullImage"):
            add_url(fonte.get(chave))

    if isinstance(fotos_pagina, list):
        for item in fotos_pagina:
            add_url(item)

    return (fotos[0] if fotos else ""), fotos[:12]


def _visitar_lote_copart(pg, num_lote, cache_visitas):
    """Visita a página do lote uma única vez para extrair Condições Específicas
    e as fotos da moto renderizadas na galeria."""
    if not num_lote:
        return {"doc_url": "", "fotos": []}
    if num_lote in cache_visitas:
        return cache_visitas[num_lote]

    resultado = {"doc_url": "", "fotos": []}
    if pg is not None:
        try:
            pg.goto(
                f"https://www.copart.com.br/lot/{num_lote}",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            pg.wait_for_timeout(4500)
            dados = pg.evaluate(
                """() => {
                    let docUrl = "";
                    const container = document.querySelector('[data-uname="specificConditionsvalue"]');
                    if (container) {
                        const a = container.querySelector("a[href], a[ng-href]");
                        if (a) {
                            docUrl = (a.getAttribute("href") || a.getAttribute("ng-href") || a.href || "").trim();
                        }
                    }
                    if (!docUrl) {
                        const links = [...document.querySelectorAll("a[href], a[ng-href]")];
                        for (const a of links) {
                            const href = (a.getAttribute("href") || a.getAttribute("ng-href") || a.href || "").trim();
                            const txt = (a.textContent || "").toLowerCase();
                            if (href.toLowerCase().includes("condicoesespecificas") || txt.includes("condições específicas") || txt.includes("condicoes especificas")) {
                                docUrl = href;
                                break;
                            }
                        }
                    }
                    if (!docUrl) {
                        const m = document.documentElement.innerHTML.match(/https?:\\/\\/erp\\.copart\\.com\\.br\\/DocsSite\\/CondicoesEspecificas\\.aspx\\?[^"'\\s<>]+/i);
                        if (m) docUrl = m[0];
                    }
                    docUrl = (docUrl || "").replace(/&amp;/g, "&").trim();

                    const imgs = [...document.querySelectorAll("img")];
                    const fotosSet = new Set();
                    for (const img of imgs) {
                        const rect = img.getBoundingClientRect();
                        const src = (img.currentSrc || img.getAttribute("data-src") || img.getAttribute("src") || "").trim();
                        if (!src || src.startsWith("data:")) continue;
                        const low = src.toLowerCase();
                        if (low.includes("logo") || low.includes("icon") || low.includes("sprite") || low.includes("acharpecas") || low.includes("copartselect")) continue;
                        if ((rect.width >= 60 && rect.height >= 45) || /copart|photo|lot|vehicle|image|img/i.test(low)) {
                            fotosSet.add(src);
                        }
                    }
                    return { docUrl, fotos: [...fotosSet].slice(0, 12) };
                }"""
            )
            if isinstance(dados, dict):
                doc_u = str(dados.get("docUrl") or "").strip()
                if doc_u.startswith("/"):
                    doc_u = "https://www.copart.com.br" + doc_u
                resultado["doc_url"] = doc_u
                if isinstance(dados.get("fotos"), list):
                    resultado["fotos"] = dados["fotos"]
        except Exception:
            pass

    cache_visitas[num_lote] = resultado
    return resultado


def _montar_descricao_copart(c, detalhes=None):
    det = detalhes if isinstance(detalhes, dict) else {}

    perda = (_primeiro_campo(det, ["lt", "lossType"]) or str(c.get("lossType") or "")).upper()
    dica = " (sinistro)" if perda in SINISTRO else ""
    doc = _primeiro_campo(det, ["td", "documentType", "docType"]) or str(c.get("td") or "").strip()
    dano = _primeiro_campo(det, ["damageClassification", "dd", "damageDesc"]) or str(c.get("damageClassification") or "").strip()
    func = _primeiro_campo(det, ["drvr", "drivabilityRating"]) or str(c.get("drivabilityRating") or "").strip()

    complemento = _primeiro_campo(det, ["cmmnts", "comments", "complement", "complemento", "lotComments"])
    final_placa = _primeiro_campo(det, ["ldlp", "licensePlateLastDigit", "plateLastDigit", "finalPlaca"])
    chave = _primeiro_campo(det, ["hk", "hasKey", "key", "chave"])
    combustivel = _primeiro_campo(det, ["ft", "fuelType", "fuel", "combustivel"])
    notas = _primeiro_campo(det, ["notes", "lotNotes", "observations", "obs"])

    partes = []
    if perda:
        partes.append(f"Condição: {perda}{dica}.")
    if doc:
        partes.append(f"Documento: {doc}.")
    if dano:
        partes.append(f"Dano: {dano}.")
    if func:
        partes.append(f"Funcionamento: {func}.")
    if complemento:
        partes.append(f"Complemento: {complemento}.")
    if final_placa:
        partes.append(f"Final de placa: {final_placa}.")
    if chave:
        partes.append(f"Chave: {chave}.")
    if combustivel:
        partes.append(f"Combustível: {combustivel}.")
    if notas:
        partes.append(f"Notas: {notas}.")

    return " ".join(partes).strip()


def converter_lote_copart(c, detalhes=None, visita=None):
    """Converte um lote da Copart para o formato do painel.
    Campos da Copart: mkn=marca, lm=modelo, lcy=ano, hb=maior lance,
    la=valor de referência, lossType=condição, sellerName=vendedor, yn=pátio,
    ad=data do leilão."""
    ano = str(c.get("lcy") or "")
    num = str(c.get("lotNumberStr") or "")
    det = detalhes if isinstance(detalhes, dict) else {}
    vis = visita if isinstance(visita, dict) else {}
    condicao_raw = (_primeiro_campo(det, ["lt", "lossType"]) or str(c.get("lossType") or "")).upper()
    doc_url, doc_nome = _documento_copart(c, detalhes, vis.get("doc_url") or "")
    foto_url, fotos = _fotos_copart(c, detalhes, vis.get("fotos") or [])
    return {
        "leiloeiro": "Copart",
        "lote": num,
        "titulo": f'{c.get("mkn", "")} {c.get("lm", "")}'.strip(),
        "ano": int(ano) if ano.isdigit() else 0,
        "km": None,
        "lance": float(c.get("hb") or 0),
        "fipe": float(c.get("la") or 0),
        "comitente": c.get("sellerName") or "",
        "condicao": condicao_raw,
        "descricao": _montar_descricao_copart(c, detalhes),
        "local": c.get("yn") or c.get("syn") or "",
        "data_leilao": (c.get("ad") or "")[:10],
        "url": "https://www.copart.com.br/lot/" + num,
        "doc_url": doc_url,
        "doc_nome": doc_nome,
        "foto_url": foto_url,
        "fotos": fotos,
    }


def _buscar_detalhes_copart(pg, num_lote, cache_detalhes):
    if not num_lote:
        return {}
    if num_lote in cache_detalhes:
        return cache_detalhes[num_lote]
    try:
        dados = pg.evaluate(
            """async (lote) => {
                const r = await fetch(`https://www.copart.com.br/public/data/lotdetails/solr/${lote}`);
                if (!r.ok) return {};
                const j = await r.json();
                return (j && j.data && (j.data.lotDetails || j.data)) || j || {};
            }""",
            num_lote,
        )
        if not isinstance(dados, dict):
            dados = {}
    except Exception:
        dados = {}
    cache_detalhes[num_lote] = dados
    return dados


def adaptador_copart(max_paginas=5):
    """Copart. A página é montada por JavaScript e os lotes chegam por uma busca
    interna (/public/lots/search). Abrimos a página, lemos essa resposta e, se
    houver mais lotes do que cabem numa página, pedimos as próximas."""
    from playwright.sync_api import sync_playwright

    def eh_busca(url):
        return "/public/lots/search" in url or "/public/vehicleFinder/search" in url

    respostas, pedidos, lotes, vistos = [], [], [], set()
    cache_detalhes = {}
    cache_visitas = {}
    with sync_playwright() as p:
        nav = p.chromium.launch(headless=True)
        pg = nav.new_page(user_agent=HEADERS["User-Agent"])

        def ao_pedir(r):
            if eh_busca(r.url) and r.post_data:
                pedidos.append((r.url, r.post_data))

        def ao_responder(r):
            if eh_busca(r.url):
                try:
                    respostas.append(r.json())
                except Exception:
                    pass

        pg.on("request", ao_pedir)
        pg.on("response", ao_responder)

        for nome, numero in PATIOS_COPART.items():
            respostas.clear()
            pedidos.clear()
            try:
                abrir(pg, url_copart(nome, numero),
                      "copart_" + re.sub(r"\W+", "_", nome))
            except Exception as erro:
                print(f"[copart] {nome}: {erro}")
                continue
            if not respostas:
                print(f"[copart] {nome}: nenhuma resposta de busca recebida")
                continue
            dados = respostas[-1].get("data", {})
            resultado = dados.get("results", {})
            conteudo = list(resultado.get("content", []))
            total = resultado.get("totalElements", 0)
            DIAG[-1]["total_copart"] = total
            RESPOSTAS_COPART.append({"patio": nome, "total": total,
                                     "query": dados.get("query")})
            if pedidos and total > len(conteudo):
                url_busca, corpo = pedidos[-1]
                try:
                    corpo = json.loads(corpo)
                    tam = corpo.get("size") or 20
                    for pagina in range(1, min(max_paginas, -(-total // tam))):
                        corpo["page"] = pagina
                        corpo["start"] = pagina * tam
                        r = pg.evaluate(JS_BUSCA, [url_busca, json.dumps(corpo)])
                        conteudo += r["data"]["results"]["content"]
                        time.sleep(PAUSA)
                except Exception as erro:
                    print(f"[copart] {nome}: só a primeira página ({erro})")
            for c in conteudo:
                chave = c.get("lotNumberStr")
                if not chave or chave in vistos:
                    continue
                vistos.add(chave)
                num_str = str(chave)
                detalhes = _buscar_detalhes_copart(pg, num_str, cache_detalhes)
                visita = _visitar_lote_copart(pg, num_str, cache_visitas)
                lotes.append(converter_lote_copart(c, detalhes, visita))
                time.sleep(0.25)
            print(f"[copart] {nome}: {len(conteudo)} lotes lidos de {total}")
        nav.close()
    return lotes


ADAPTADORES = [
    adaptador_superbid,
    adaptador_copart,
    # adaptador_exemplo,   # modelo para os demais leiloeiros
]


# ------------------------------------------------------------------ enriquecer
def _extrair_marca_modelo_fipe(titulo):
    norm = _normalizar_sem_acento(titulo).upper()
    marca_encontrada = ""
    for marca in MARCAS_CONHECIDAS:
        if re.search(rf"\b{re.escape(marca)}\b", norm):
            marca_encontrada = marca
            break

    limpo = re.sub(r"\b(19\d{2}|20[0-2]\d)(?:/\d{2,4})?\b", " ", norm)
    if marca_encontrada:
        limpo = re.sub(rf"\b{re.escape(marca_encontrada)}\b", " ", limpo)

    limpo = re.sub(
        r"\b(BRANCA|BRANCO|PRETA|PRETO|PRATA|VERMELHA|VERMELHO|AZUL|CINZA|VERDE|AMARELA|AMARELO|DOURADA|DOURADO|LOTE|MOTO|MOTOCICLETA)\b",
        " ",
        limpo,
    )
    tokens = [
        t for t in re.findall(r"[A-Z0-9]+", limpo)
        if not re.fullmatch(r"[A-Z]{3}\d[A-Z0-9]{3}", t)
    ]
    modelo_query = " ".join(tokens[:4]).strip()
    return marca_encontrada, modelo_query


def _pontuar_modelo_fipe(modelo_query, nome_fipe):
    q_tokens = [t for t in _normalizar_sem_acento(modelo_query).split() if len(t) >= 1]
    n_norm = _normalizar_sem_acento(nome_fipe)
    if not q_tokens:
        return 0
    acertos = sum(1 for t in q_tokens if re.search(rf"\b{re.escape(t)}\b", n_norm))
    if acertos == 0:
        return 0
    return acertos * 10 - max(0, len(n_norm.split()) - len(q_tokens))


def enriquecer_fipe(lotes):
    """Preenche l['fipe'] consultando a API pública da FIPE para motos
    (https://parallelum.com.br/fipe/api/v1/motos)."""
    pendentes = [l for l in lotes if not l.get("fipe") and (l.get("ano") or 0) > 0]
    if not pendentes:
        return lotes

    try:
        resp_marcas = requests.get(f"{URL_FIPE_MOTOS}/marcas", headers=HEADERS, timeout=20)
        resp_marcas.raise_for_status()
        marcas = resp_marcas.json() or []
    except Exception as erro:
        print(f"[fipe] falha ao buscar marcas: {erro}")
        return lotes

    cache_modelos = {}
    cache_anos = {}
    cache_preco = {}
    preenchidos = 0
    consultas = 0

    for lote in pendentes:
        if consultas >= MAX_CONSULTAS_FIPE:
            break
        ano = int(lote.get("ano") or 0)
        marca_nome, modelo_query = _extrair_marca_modelo_fipe(lote.get("titulo") or "")
        if not marca_nome or not modelo_query:
            continue

        marca_cod = ""
        for m in marcas:
            nome_m = _normalizar_sem_acento(m.get("nome") or "")
            if marca_nome.lower() in nome_m:
                marca_cod = str(m.get("codigo") or "")
                break
        if not marca_cod:
            continue

        if marca_cod not in cache_modelos:
            if consultas >= MAX_CONSULTAS_FIPE:
                break
            try:
                r_mod = requests.get(
                    f"{URL_FIPE_MOTOS}/marcas/{marca_cod}/modelos",
                    headers=HEADERS,
                    timeout=20,
                )
                r_mod.raise_for_status()
                consultas += 1
                cache_modelos[marca_cod] = (r_mod.json() or {}).get("modelos") or []
                time.sleep(0.3)
            except Exception:
                cache_modelos[marca_cod] = []

        modelos = cache_modelos.get(marca_cod) or []
        melhor_modelo = None
        melhor_score = 0
        for mod in modelos:
            score = _pontuar_modelo_fipe(modelo_query, mod.get("nome") or "")
            if score > melhor_score:
                melhor_score = score
                melhor_modelo = mod

        if not melhor_modelo or melhor_score < 10:
            continue

        modelo_cod = str(melhor_modelo.get("codigo") or "")
        chave_anos = f"{marca_cod}:{modelo_cod}"
        if chave_anos not in cache_anos:
            if consultas >= MAX_CONSULTAS_FIPE:
                break
            try:
                r_anos = requests.get(
                    f"{URL_FIPE_MOTOS}/marcas/{marca_cod}/modelos/{modelo_cod}/anos",
                    headers=HEADERS,
                    timeout=20,
                )
                r_anos.raise_for_status()
                consultas += 1
                cache_anos[chave_anos] = r_anos.json() or []
                time.sleep(0.3)
            except Exception:
                cache_anos[chave_anos] = []

        anos_disp = cache_anos.get(chave_anos) or []
        ano_cod = ""
        for item_ano in anos_disp:
            nome_ano = str(item_ano.get("nome") or "")
            if nome_ano.startswith(str(ano)) or (ano >= 2026 and "32000" in str(item_ano.get("codigo") or "")):
                ano_cod = str(item_ano.get("codigo") or "")
                break

        if not ano_cod:
            continue

        chave_preco = f"{marca_cod}:{modelo_cod}:{ano_cod}"
        if chave_preco not in cache_preco:
            if consultas >= MAX_CONSULTAS_FIPE:
                break
            try:
                r_val = requests.get(
                    f"{URL_FIPE_MOTOS}/marcas/{marca_cod}/modelos/{modelo_cod}/anos/{ano_cod}",
                    headers=HEADERS,
                    timeout=20,
                )
                r_val.raise_for_status()
                consultas += 1
                valor_fipe = num((r_val.json() or {}).get("Valor"))
                cache_preco[chave_preco] = valor_fipe
                time.sleep(0.3)
            except Exception:
                cache_preco[chave_preco] = 0.0

        valor_fipe = cache_preco.get(chave_preco) or 0.0
        if valor_fipe > 0:
            lote["fipe"] = valor_fipe
            preenchidos += 1

    print(f"[fipe] {preenchidos} lotes enriquecidos ({consultas} consultas)")
    return lotes


def main():
    todos = []
    for adaptador in ADAPTADORES:
        try:
            todos += adaptador()
        except Exception as erro:  # um site fora do ar não derruba os demais
            print(f"[aviso] {adaptador.__name__}: {erro}")
    todos = enriquecer_fipe(todos)
    with open("copart_debug.json", "w", encoding="utf-8") as f:
        json.dump({"diagnostico": DIAG, "respostas_copart": RESPOSTAS_COPART},
                  f, ensure_ascii=False, indent=2)
    with open("lotes.json", "w", encoding="utf-8") as f:
        json.dump(todos, f, ensure_ascii=False, indent=2)
    print(f"{len(todos)} lotes salvos em lotes.json")


if __name__ == "__main__":
    main()
