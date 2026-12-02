"""
Coletor de lotes de motos de leilão -> gera lotes.json para o painel.

Fontes integradas:
- Superbid Exchange (API JSON de ofertas de motocicletas + fallback na página da oferta)
- Copart Brasil (Playwright: FINANCIAMENTO, FROTA e USO NORMAL)
- Sodré Santoro (Playwright via /api/search-lots no contexto do navegador + fallback DOM)

Uso:
    pip install requests beautifulsoup4 playwright
    playwright install chromium
    python coletor.py
"""
import json
import re
import time
import unicodedata
from urllib.parse import quote, urlencode, urljoin

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}
HEADERS_JSON = {
    **HEADERS,
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
}
PAUSA = 2.0  # segundos entre requisições

ESTADOS_BR = (
    "AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|TO"
)
UF_POR_ESTADO_NOME = {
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
    "sergipe": "SE",
    "tocantins": "TO",
}
CIDADES_UF_CONHECIDAS = {
    "macapa": "AP",
    "embu das artes": "SP",
    "embú das artes": "SP",
    "itaquaquecetuba": "SP",
    "guarulhos": "SP",
    "caieiras": "SP",
    "osasco": "SP",
    "barueri": "SP",
    "sao paulo": "SP",
    "campinas": "SP",
    "ribeirao preto": "SP",
    "sorocaba": "SP",
    "sao jose dos campos": "SP",
    "curitiba": "PR",
    "belo horizonte": "MG",
    "betim": "MG",
    "contagem": "MG",
    "goiania": "GO",
    "porto alegre": "RS",
    "canoas": "RS",
    "fortaleza": "CE",
    "recife": "PE",
    "salvador": "BA",
}


def _sem_acentos(texto):
    norm = unicodedata.normalize("NFKD", texto or "")
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def num(texto):
    """'R$ 12.500,00' -> 12500.0"""
    if texto is None:
        return 0.0
    if isinstance(texto, (int, float)):
        return float(texto)
    s = str(texto).strip()
    if not s:
        return 0.0
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return float(s)
    limpo = re.sub(r"[^\d,]", "", s).replace(",", ".")
    return float(limpo) if limpo else 0.0


def baixar(url):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    time.sleep(PAUSA)
    return BeautifulSoup(r.text, "html.parser")


# ---------------------------------------------------------------- diagnóstico
DIAG = []
RESPOSTAS_COPART = []


def abrir(pg, url, nome):
    """Abre a página sem aguardar networkidle e registra diagnóstico."""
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


# =================================================================== SUPERBID
URL_SUPERBID_API = "https://offer-query.superbid.net/seo/offers/"
LANCE_MINIMO_SUPERBID = 300.0
BLOQUEIO_SUPERBID_RE = re.compile(
    r"\b(sucata|inserv[ií]vel|pe[cç]a|pe[cç]as|kit\b|quadriciclo|vestu[aá]rio|[oó]rg[aã]o|suporte|carenagem)\b",
    re.IGNORECASE,
)


def _limpar_html(html_texto):
    sem_tags = re.sub(r"<[^>]+>", " ", html_texto or "")
    return re.sub(r"\s+", " ", sem_tags).strip()


def _slug_superbid(titulo):
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", _sem_acentos(titulo)).strip("-").lower()
    return slug or "lote"


def _ano_texto(titulo, desc_limpa=""):
    for fonte in (titulo, desc_limpa):
        m4 = re.search(r"\b(19\d{2}|20[0-2]\d)\b", fonte or "")
        if m4:
            return int(m4.group(1))
        m2 = re.search(r"\b(\d{2})/(\d{2})\b", fonte or "")
        if m2:
            yy = int(m2.group(2))
            return 1900 + yy if yy >= 70 else 2000 + yy
    return 0


def _uf_de_texto(texto):
    if not texto:
        return ""
    m = re.search(
        rf"(?:^|[\s/,\-\(\[])({ESTADOS_BR})(?:$|[\s/,\-\)\]])",
        texto.upper(),
    )
    if m:
        return m.group(1)
    chave = _sem_acentos(texto).strip().lower()
    if chave in UF_POR_ESTADO_NOME:
        return UF_POR_ESTADO_NOME[chave]
    if chave in CIDADES_UF_CONHECIDAS:
        return CIDADES_UF_CONHECIDAS[chave]
    return ""


def _local_superbid(offer, texto_analise):
    texto = re.sub(r"\s+", " ", texto_analise or "").strip()

    m_cid_uf = re.search(
        rf"\b([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s\'-]{{1,35}}?)\s*(?:/|-|–)\s*({ESTADOS_BR})\b",
        texto,
        re.IGNORECASE,
    )
    if m_cid_uf:
        cid = re.sub(r"\s+", " ", m_cid_uf.group(1)).strip(" ,;-")
        uf = m_cid_uf.group(2).upper()
        if len(cid) >= 3 and not re.search(
            r"\b(ANO|LOTE|PLACA|CHASSI|FINAL)\b", cid, re.IGNORECASE
        ):
            return f"{cid.title()} - {uf}"

    seller = offer.get("seller") or {}
    location = offer.get("location") or {}
    cidade = (location.get("city") or seller.get("city") or "").strip()
    uf = (
        _uf_de_texto(location.get("state") or "")
        or _uf_de_texto(seller.get("state") or "")
        or _uf_de_texto(cidade)
    )
    if not uf:
        m_uf = re.search(
            rf"\(({ESTADOS_BR})\)|\bUF[:\s]*({ESTADOS_BR})\b", texto, re.IGNORECASE
        )
        if m_uf:
            uf = ((m_uf.group(1) or m_uf.group(2)) or "").upper()

    if cidade and uf:
        return f"{cidade.title()} - {uf}"
    return uf or cidade or "Brasil"


def _fotos_superbid(offer):
    fotos = []
    for item in offer.get("photos") or offer.get("gallery") or []:
        if isinstance(item, str) and item.startswith("http"):
            fotos.append(item)
        elif isinstance(item, dict):
            u = item.get("url") or item.get("link") or item.get("src") or ""
            if isinstance(u, str) and u.startswith("http"):
                fotos.append(u)
    prod = offer.get("product") or {}
    thumb = prod.get("thumbnailUrl") or offer.get("thumbnailUrl") or ""
    if isinstance(thumb, str) and thumb.startswith("http") and thumb not in fotos:
        fotos.insert(0, thumb)
    return fotos[:8]


def _descricao_completa_superbid(offer, url_oferta=""):
    """Reúne os campos de descrição da API e faz fallback na página da oferta se vier curto."""
    prod = offer.get("product") or {}
    partes = []
    for raw in (
        (offer.get("offerDescription") or {}).get("offerDescription"),
        offer.get("description"),
        prod.get("longDesc"),
        prod.get("description"),
        offer.get("additionalInfo"),
    ):
        limpo = _limpar_html(str(raw or ""))
        if limpo and limpo not in partes:
            partes.append(limpo)

    texto = " ".join(partes).strip()

    if len(texto) < 320 and url_oferta:
        try:
            r = requests.get(url_oferta, headers=HEADERS, timeout=20)
            if r.ok:
                soup = BeautifulSoup(r.text, "html.parser")
                for tag in soup.find_all(["div", "section", "p", "article"]):
                    txt = re.sub(r"\s+", " ", tag.get_text(" ", strip=True) or "").strip()
                    if (
                        len(txt) > len(texto)
                        and len(txt) <= 4000
                        and re.search(
                            r"(Marca/Modelo|OBSERVA[ÇC][ÕO]ES|Chassi|Motor|visita[çc][ãa]o|P[áa]tio)",
                            txt,
                            re.IGNORECASE,
                        )
                        and "ALERTA DE SEGURANÇA" not in txt
                    ):
                        texto = txt
                        break
        except Exception:
            pass

    return texto


def _documento_superbid(offer, url_oferta=""):
    for fonte in (offer.get("product") or {}, offer):
        for lista_key in ("attachments", "documents", "files"):
            for doc in fonte.get(lista_key) or []:
                if isinstance(doc, dict):
                    u = (
                        doc.get("link")
                        or doc.get("url")
                        or doc.get("fileUrl")
                        or ""
                    ).strip()
                    nome = (
                        doc.get("originalFileName")
                        or doc.get("name")
                        or doc.get("title")
                        or doc.get("fileName")
                        or "Documento_Lote.pdf"
                    ).strip()
                    if u.startswith("http"):
                        return u, nome

    if url_oferta:
        try:
            r = requests.get(url_oferta, headers=HEADERS, timeout=20)
            if r.ok:
                encontrados = re.findall(
                    r"https?://s\.superbid\.net/attachment/[^\s\"'<>]+\.pdf",
                    r.text,
                    re.IGNORECASE,
                )
                for u in encontrados:
                    if "/politicas-institucionais/" not in u and "/event/" not in u:
                        nome_arq = u.split("/")[-1] or "Documento_Lote.pdf"
                        return u, nome_arq
        except Exception:
            pass

    return "", ""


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
        resp = requests.get(url_api, headers=HEADERS_JSON, timeout=30)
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
            desc_raw = (o.get("offerDescription") or {}).get("offerDescription") or ""
            desc_api = _limpar_html(desc_raw)
            texto_analise = f"{titulo} {desc_api}"

            lance = float(o.get("price") or 0)
            if BLOQUEIO_SUPERBID_RE.search(texto_analise) or lance < LANCE_MINIMO_SUPERBID:
                continue

            vistos.add(offer_id)
            auction = o.get("auction") or {}
            start_date = str(
                o.get("startDate")
                or o.get("initialDate")
                or auction.get("startDate")
                or ""
            )
            end_date = str(
                o.get("endDate")
                or o.get("closeDate")
                or auction.get("endDate")
                or ""
            )
            auction_desc = (auction.get("desc") or "Superbid").strip()
            seller_name = ((o.get("seller") or {}).get("name") or auction_desc).strip()

            url_oferta = (
                f"https://www.superbid.net/oferta/{_slug_superbid(titulo)}-{offer_id}"
            )
            desc_completa = _descricao_completa_superbid(o, url_oferta=url_oferta)

            partes_data = []
            if start_date:
                partes_data.append(f"Abertura: {start_date[:16].replace('T', ' ')}")
            partes_data.append(f"Leilão: {auction_desc}")
            cabecalho = " • ".join(partes_data)
            descricao_final = f"{cabecalho} — {desc_completa}".strip(" —")

            fotos = _fotos_superbid(o)
            doc_url, doc_nome = _documento_superbid(o, url_oferta=url_oferta)

            lotes.append({
                "leiloeiro": "Superbid",
                "lote": str(o.get("lotNumber") or offer_id),
                "titulo": titulo,
                "ano": _ano_texto(titulo, desc_completa),
                "km": None,
                "lance": lance,
                "fipe": 0,
                "comitente": seller_name,
                "descricao": descricao_final,
                "local": _local_superbid(o, texto_analise),
                "data_leilao": end_date[:16].replace("T", " "),
                "url": url_oferta,
                "foto_url": fotos[0] if fotos else "",
                "fotos": fotos,
                "doc_url": doc_url,
                "doc_nome": doc_nome,
            })

        total = int(payload.get("total") or 0)
        if total > 0 and pagina * page_size >= total:
            break
        time.sleep(PAUSA)

    print(f"[superbid] {len(lotes)} lotes coletados")
    return lotes


# ===================================================================== COPART
PATIOS_COPART = {
    "EMBÚ DAS ARTES - SP": 2,
    "ITAQUAQUECETUBA - SP": 46,
    "TODOS OS PÁTIOS": None,
}
CONDICOES_COPART = ("FINANCIAMENTO", "FROTA", "USO NORMAL")
SINISTRO_COPART = ("COLISÃO", "ROUBO/FURTO", "ENCHENTE", "QUEIMADO", "SINISTRADO")
MAX_VISITAS_DOM_COPART = 25

JS_BUSCA_COPART = """async ([url, corpo]) => {
  const r = await fetch(url, {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: corpo});
  return await r.json();
}"""

JS_EXTRAIR_CONDICOES_DOM = """() => {
  const regexList = [
    /https?:\\/\\/[^"'\\s<>]*condicoes[_-]?especificas[^"'\\s<>]*/i,
    /\\/[^"'\\s<>]*condicoes[_-]?especificas[^"'\\s<>]*/i,
    /https?:\\/\\/erp\\.copart\\.com\\.br\\/DocsSite\\/[^"'\\s<>]+/i
  ];
  const html = document.documentElement ? document.documentElement.innerHTML : "";
  for (const rx of regexList) {
    const m = html.match(rx);
    if (m && m[0]) return m[0].replace(/&amp;/g, "&");
  }
  const attrs = ["href", "ng-href", "data-url", "data-href", "ng-click", "onclick"];
  for (const el of document.querySelectorAll("a, button, span, div")) {
    const txt = (el.textContent || "").toLowerCase().replace(/\\s+/g, " ").trim();
    const matchTxt = txt.includes("condições específicas") || txt.includes("condicoes especificas");
    for (const attr of attrs) {
      const val = (el.getAttribute(attr) || "").trim();
      if (!val) continue;
      if (val.toLowerCase().includes("condicoes") || matchTxt) {
        const urlMatch = val.match(/(?:https?:\\/\\/|\\/)[^"'\\s()]+/i);
        if (urlMatch) return urlMatch[0].replace(/&amp;/g, "&");
        if (matchTxt && (val.startsWith("http") || val.startsWith("/"))) {
          return val.replace(/&amp;/g, "&");
        }
      }
    }
  }
  return "";
}"""


def url_copart(nome, numero):
    conds = ",".join(f'%22condicao:%5C%22{quote(c)}%5C%22%22' for c in CONDICOES_COPART)
    patio = f",%22%23PhysicalYardNo:{numero}%22" if numero is not None else ""
    return (
        "https://www.copart.com.br/vehicleFinderSearch/?searchStr="
        "%7B%22MISC%22:%5B%22categoria:Motos%22,%22%23LotYear:%5B2016%20TO%202027%5D%22,"
        + conds
        + patio
        + "%5D,%22sortByZip%22:false,%22buyerEnteredZip%22:null,%22milesAway%22:null%7D%20"
        "&displayStr=Motos,%5B2016%20TO%202027%5D," + quote(nome)
    )


def _detalhes_lote_copart(pg, num_lote):
    if not num_lote or pg is None:
        return {}
    try:
        data = pg.evaluate(
            """async (lote) => {
                const r = await fetch(`/public/data/lotdetails/solr/${lote}`);
                if (!r.ok) return null;
                return await r.json();
            }""",
            num_lote,
        )
        if isinstance(data, dict):
            return (data.get("data") or {}).get("lotDetails") or data
    except Exception:
        pass
    return {}


def _buscar_condicoes_especificas_copart(pg, num_lote, cache_condicoes, visitas_dom=None):
    if not num_lote:
        return ""
    if num_lote in cache_condicoes:
        return cache_condicoes[num_lote]

    url_doc = ""
    if pg is not None:
        try:
            encontrado = pg.evaluate(
                """async (lote) => {
                    const r = await fetch(`/lot/${lote}`);
                    if (!r.ok) return "";
                    const html = await r.text();

                    const regexList = [
                        /https?:\\/\\/[^"'\\s<>]*condicoes[_-]?especificas[^"'\\s<>]*/i,
                        /\\/[^"'\\s<>]*condicoes[_-]?especificas[^"'\\s<>]*/i,
                        /https?:\\/\\/erp\\.copart\\.com\\.br\\/DocsSite\\/[^"'\\s<>]+/i
                    ];
                    for (const rx of regexList) {
                        const m = html.match(rx);
                        if (m && m[0]) return m[0].replace(/&amp;/g, "&");
                    }

                    const doc = new DOMParser().parseFromString(html, "text/html");
                    const attrs = ["href", "ng-href", "data-url", "data-href", "ng-click", "onclick"];
                    for (const el of doc.querySelectorAll("a, button, span, div")) {
                        const txt = (el.textContent || "").toLowerCase().replace(/\\s+/g, " ").trim();
                        const matchTxt = txt.includes("condições específicas") || txt.includes("condicoes especificas");
                        for (const attr of attrs) {
                            const val = (el.getAttribute(attr) || "").trim();
                            if (!val) continue;
                            if (val.toLowerCase().includes("condicoes") || matchTxt) {
                                const urlMatch = val.match(/(?:https?:\\/\\/|\\/)[^"'\\s()]+/i);
                                if (urlMatch) return urlMatch[0].replace(/&amp;/g, "&");
                                if (matchTxt && (val.startsWith("http") || val.startsWith("/"))) {
                                    return val.replace(/&amp;/g, "&");
                                }
                            }
                        }
                    }
                    return "";
                }""",
                num_lote,
            )
            if isinstance(encontrado, str) and encontrado.strip():
                url_doc = encontrado.strip().strip("'\"")
        except Exception:
            url_doc = ""

        if not url_doc and visitas_dom is not None and visitas_dom["count"] < MAX_VISITAS_DOM_COPART:
            visitas_dom["count"] += 1
            try:
                pg.goto(
                    f"https://www.copart.com.br/lot/{num_lote}",
                    wait_until="domcontentloaded",
                    timeout=35000,
                )
                pg.wait_for_timeout(3500)
                dom_url = pg.evaluate(JS_EXTRAIR_CONDICOES_DOM)
                if isinstance(dom_url, str) and dom_url.strip():
                    url_doc = dom_url.strip().strip("'\"")
            except Exception:
                pass

    if url_doc and url_doc.startswith("/"):
        url_doc = "https://www.copart.com.br" + url_doc

    cache_condicoes[num_lote] = url_doc
    return url_doc


def _melhorar_url_foto_copart(url):
    if not isinstance(url, str):
        return ""
    u = url.strip()
    if u.startswith("//"):
        u = "https:" + u
    if not u.startswith("http"):
        return ""
    if "brimages.copart.com.br" in u:
        u = re.sub(
            r"([?&])imageType=(thumbnail|small|thumb)\b",
            r"\1imageType=full",
            u,
            flags=re.IGNORECASE,
        )
    return u


def _fotos_copart(c, det):
    fotos = []
    for fonte in (det, c):
        for k in ("images", "lotImages", "imgs", "lotImagesList"):
            for item in fonte.get(k) or []:
                u = item if isinstance(item, str) else (
                    item.get("highResUrl")
                    or item.get("fullUrl")
                    or item.get("hdUrl")
                    or item.get("url")
                    or item.get("src")
                    or ""
                )
                u_norm = _melhorar_url_foto_copart(u)
                if u_norm and u_norm not in fotos:
                    fotos.append(u_norm)
    for fonte in (det, c):
        for k in ("tims", "thumbnail", "thumbnailUrl"):
            u_norm = _melhorar_url_foto_copart(fonte.get(k) or "")
            if u_norm and u_norm not in fotos:
                fotos.append(u_norm)
    return fotos[:8]


def _lance_copart(merged):
    for chave in ("currBid", "hb", "currentBid", "highBid", "hbAmount", "bid", "startingBid", "minBid", "amount"):
        val = merged.get(chave)
        parsed = num(val)
        if parsed > 0:
            return parsed
    return 0.0


def converter_lote_copart(c, pg=None, cache_condicoes=None, visitas_dom=None):
    cache_condicoes = cache_condicoes if cache_condicoes is not None else {}
    numero_lote = str(c.get("lotNumberStr") or c.get("ln") or "").strip()
    det = _detalhes_lote_copart(pg, numero_lote)
    merged = {**c, **det}

    perda = (merged.get("lossType") or merged.get("lt") or "").upper()
    dica = " (sinistro)" if perda in SINISTRO_COPART else ""
    ano = str(merged.get("lcy") or "")
    km_raw = merged.get("orr") or merged.get("odometer")
    km_val = int(float(km_raw)) if km_raw not in (None, "", 0, "0") else None

    partes_desc = []
    if perda:
        partes_desc.append(f"Condição: {perda}{dica}")
    if merged.get("td"):
        partes_desc.append(f"Documento: {merged.get('td')}")
    if merged.get("damageClassification"):
        partes_desc.append(f"Dano: {merged.get('damageClassification')}")
    if merged.get("drivabilityRating") or merged.get("drvr"):
        partes_desc.append(
            f"Funcionamento: {merged.get('drivabilityRating') or merged.get('drvr')}"
        )
    if merged.get("cmmnts"):
        partes_desc.append(f"Complemento: {str(merged.get('cmmnts')).strip()}")
    if merged.get("ldlp"):
        partes_desc.append(f"Final de placa: {str(merged.get('ldlp')).strip()}")
    if merged.get("hk") or merged.get("keys"):
        partes_desc.append(f"Chave: {merged.get('hk') or merged.get('keys')}")
    if merged.get("ft") or merged.get("fuel"):
        partes_desc.append(f"Combustível: {merged.get('ft') or merged.get('fuel')}")
    if merged.get("snotes") or merged.get("notes"):
        partes_desc.append(f"Notas: {merged.get('snotes') or merged.get('notes')}")

    doc_url = _buscar_condicoes_especificas_copart(
        pg, numero_lote, cache_condicoes, visitas_dom=visitas_dom
    )
    fotos = _fotos_copart(c, det)

    return {
        "leiloeiro": "Copart",
        "lote": numero_lote,
        "titulo": f'{merged.get("mkn", "")} {merged.get("lm", "")}'.strip(),
        "ano": int(ano) if ano.isdigit() else 0,
        "km": km_val,
        "lance": _lance_copart(merged),
        "fipe": float(merged.get("la") or 0),
        "comitente": merged.get("sellerName") or "",
        "descricao": ". ".join(partes_desc).strip(),
        "local": merged.get("yn") or merged.get("syn") or "",
        "data_leilao": str(merged.get("ad") or "")[:10],
        "url": "https://www.copart.com.br/lot/" + numero_lote,
        "foto_url": fotos[0] if fotos else "",
        "fotos": fotos,
        "doc_url": doc_url,
        "doc_nome": "Condicoes_Especificas.pdf" if doc_url else "",
    }


def adaptador_copart(max_paginas=5):
    """Copart via Playwright capturando a resposta interna /public/lots/search."""
    from playwright.sync_api import sync_playwright

    def eh_busca(url):
        return "/public/lots/search" in url or "/public/vehicleFinder/search" in url

    respostas, pedidos, lotes, vistos = [], [], [], set()
    cache_condicoes = {}
    visitas_dom = {"count": 0}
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
                abrir(
                    pg,
                    url_copart(nome, numero),
                    "copart_" + re.sub(r"\W+", "_", nome),
                )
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
            RESPOSTAS_COPART.append(
                {"patio": nome, "total": total, "query": dados.get("query")}
            )

            if pedidos and total > len(conteudo):
                url_busca, corpo = pedidos[-1]
                try:
                    corpo = json.loads(corpo)
                    tam = corpo.get("size") or 20
                    for pagina in range(1, min(max_paginas, -(-total // tam))):
                        corpo["page"] = pagina
                        corpo["start"] = pagina * tam
                        r = pg.evaluate(JS_BUSCA_COPART, [url_busca, json.dumps(corpo)])
                        if isinstance(r, dict) and r.get("data"):
                            conteudo += (r["data"].get("results") or {}).get("content") or []
                        time.sleep(PAUSA)
                except Exception as erro:
                    print(f"[copart] {nome}: só a primeira página ({erro})")

            for c in conteudo:
                chave = c.get("lotNumberStr")
                if not chave or chave in vistos:
                    continue
                vistos.add(chave)
                lotes.append(
                    converter_lote_copart(
                        c,
                        pg=pg,
                        cache_condicoes=cache_condicoes,
                        visitas_dom=visitas_dom,
                    )
                )
            print(f"[copart] {nome}: {len(conteudo)} lotes lidos de {total}")
        nav.close()
    return lotes


# ============================================================== SODRÉ SANTORO
URL_SODRE_LISTAGEM = "https://www.sodresantoro.com.br/veiculos/lotes?lot_category=motos"


def _local_sodre(item):
    cidade = (item.get("lot_city") or "").strip()
    estado = (item.get("lot_state") or "").strip()
    uf = _uf_de_texto(estado) or _uf_de_texto(cidade)

    if cidade and uf:
        return f"{cidade.title()} - {uf}"

    loc_raw = (item.get("lot_location") or "").strip()
    if "/" in loc_raw:
        cid_p, uf_p = [x.strip() for x in loc_raw.split("/", 1)]
        uf_norm = _uf_de_texto(uf_p) or uf_p.upper()
        if cid_p and len(uf_norm) == 2:
            return f"{cid_p.title()} - {uf_norm}"
    return uf or loc_raw.title() or "Brasil"


def _ano_sodre(item):
    for campo in ("lot_year_model", "lot_year_manufacture"):
        val = str(item.get(campo) or "").strip()
        if re.fullmatch(r"(19|20)\d{2}", val):
            return int(val)
    return _ano_texto(item.get("lot_title") or "", item.get("lot_description") or "")


def _montar_titulo_sodre(item):
    titulo_raw = re.sub(r"\s+", " ", str(item.get("lot_title") or "")).strip()
    if titulo_raw:
        return titulo_raw.upper()
    marca = str(item.get("lot_brand") or "").strip()
    modelo = str(item.get("lot_model") or "").strip()
    ano_fab = str(item.get("lot_year_manufacture") or "").strip()
    ano_mod = str(item.get("lot_year_model") or "").strip()
    sufixo_ano = ""
    if ano_fab and ano_mod:
        sufixo_ano = f" {ano_fab[-2:]}/{ano_mod[-2:]}"
    elif ano_mod:
        sufixo_ano = f" {ano_mod}"
    return f"{marca} {modelo}{sufixo_ano}".strip().upper()


def _converter_item_sodre(item):
    lot_id = str(item.get("lot_id") or item.get("id") or "").strip()
    auction_id = str(item.get("auction_id") or "").strip()
    if not lot_id:
        return None

    categoria = _sem_acentos(str(item.get("lot_category") or "")).strip().lower()
    is_vehicle = bool(item.get("lot_is_vehicle"))
    is_scrap = bool(item.get("lot_is_scrap"))
    if not is_vehicle or (categoria and categoria != "motos") or is_scrap:
        return None

    lance_atual = num(item.get("bid_actual"))
    lance_inicial = num(item.get("bid_initial"))
    lance = lance_atual if lance_atual > 0 else lance_inicial
    if lance <= 0:
        return None

    titulo = _montar_titulo_sodre(item)
    km_raw = item.get("lot_km")
    try:
        km_val = (
            int(float(str(km_raw).replace(".", "").replace(",", ".")))
            if km_raw not in (None, "", "null")
            else None
        )
    except ValueError:
        km_val = None

    partes_desc = []
    if item.get("lot_origin"):
        partes_desc.append(f"Origem: {str(item.get('lot_origin')).strip().upper()}")
    if item.get("lot_sinister"):
        partes_desc.append(f"Sinistro: {str(item.get('lot_sinister')).strip().upper()}")
    if item.get("lot_tags"):
        partes_desc.append(f"Selo: {str(item.get('lot_tags')).strip()}")
    if item.get("lot_fuel") and str(item.get("lot_fuel")).lower() != "indefinido":
        partes_desc.append(f"Combustível: {str(item.get('lot_fuel')).strip()}")
    if item.get("lot_color"):
        partes_desc.append(f"Cor: {str(item.get('lot_color')).strip()}")
    if item.get("lot_plate"):
        partes_desc.append(f"Placa: {str(item.get('lot_plate')).strip()}")

    obs = (item.get("lot_obs_after") or item.get("lot_obs_old") or "").strip()
    if obs:
        partes_desc.append(f"Obs.: {_limpar_html(obs)[:180]}")

    desc_txt = _limpar_html(item.get("lot_description") or "")
    if desc_txt:
        partes_desc.append(desc_txt[:220])

    data_fim = str(
        item.get("lot_date_end")
        or item.get("auction_date_end")
        or item.get("auction_date_init")
        or ""
    )
    fotos = [
        u
        for u in (item.get("lot_pictures") or [])
        if isinstance(u, str) and u.startswith("http")
    ][:8]

    url_lote = (
        f"https://leilao.sodresantoro.com.br/leilao/{auction_id}/lote/{lot_id}/"
        if auction_id
        else "https://www.sodresantoro.com.br/veiculos/lotes?lot_category=motos"
    )

    return {
        "leiloeiro": "Sodré Santoro",
        "lote": str(item.get("lot_number") or lot_id).strip(),
        "titulo": titulo,
        "ano": _ano_sodre(item),
        "km": km_val,
        "lance": lance,
        "fipe": 0,
        "comitente": str(
            item.get("client_name") or item.get("auction_name") or ""
        ).strip().upper(),
        "descricao": " • ".join(partes_desc),
        "local": _local_sodre(item),
        "data_leilao": data_fim[:10],
        "url": url_lote,
        "foto_url": fotos[0] if fotos else "",
        "fotos": fotos,
        "doc_url": "",
        "doc_nome": "",
    }


def _extrair_dom_sodre(pg):
    """Extrai os lotes renderizados diretamente no DOM caso a API falhe ou bloqueie."""
    cards = pg.evaluate(
        """() => {
            const links = [...document.querySelectorAll("a[href*='/lote/']")];
            const vistos = new Set();
            const out = [];
            for (const a of links) {
                const href = a.getAttribute("href") || "";
                const fullUrl = href.startsWith("http")
                    ? href
                    : ("https://leilao.sodresantoro.com.br" + href);
                if (vistos.has(fullUrl)) continue;
                vistos.add(fullUrl);
                const box = a.closest("article, li, .card, .lot-card, div") || a;
                const img = box.querySelector("img");
                const foto = img
                    ? (img.getAttribute("src") || img.getAttribute("data-src") || "")
                    : "";
                out.push({
                    url: fullUrl,
                    texto: (box.innerText || a.innerText || "").trim(),
                    foto: foto
                });
            }
            return out;
        }"""
    )
    lotes = []
    for c in cards or []:
        url_lote = c.get("url") or ""
        m_id = re.search(r"/lote/(\d+)", url_lote)
        lot_id = m_id.group(1) if m_id else ""
        if not lot_id:
            continue
        linhas = [x.strip() for x in (c.get("texto") or "").splitlines() if x.strip()]
        bloco = " • ".join(linhas)
        if re.search(r"\b(sucata|inserv[ií]vel)\b", bloco, re.IGNORECASE):
            continue
        lances = re.findall(r"R\$\s*[\d.]+(?:,\d{2})?", bloco)
        lance = num(lances[-1]) if lances else 0.0
        if lance <= 0:
            continue
        titulo = linhas[0].upper() if linhas else f"MOTO LOTE {lot_id}"
        foto = c.get("foto") or ""
        lotes.append({
            "leiloeiro": "Sodré Santoro",
            "lote": lot_id,
            "titulo": titulo,
            "ano": _ano_texto(titulo, bloco),
            "km": None,
            "lance": lance,
            "fipe": 0,
            "comitente": "",
            "descricao": bloco[:350],
            "local": _local_superbid({}, bloco),
            "data_leilao": "",
            "url": url_lote,
            "foto_url": foto if foto.startswith("http") else "",
            "fotos": [foto] if foto.startswith("http") else [],
            "doc_url": "",
            "doc_nome": "",
        })
    return lotes


def adaptador_sodre_santoro(per_page=100, max_paginas=25):
    """Sodré Santoro via Playwright (espera de rede/DOM, /api/search-lots e fallback DOM)."""
    from playwright.sync_api import sync_playwright

    lotes, vistos = [], set()
    api_ok = False

    with sync_playwright() as p:
        nav = p.chromium.launch(headless=True)
        pg = nav.new_page(user_agent=HEADERS["User-Agent"])
        try:
            abrir(pg, URL_SODRE_LISTAGEM, "sodre_santoro_listagem")
            try:
                pg.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            try:
                pg.wait_for_selector("a[href*='/lote/']", timeout=10000)
            except Exception:
                pass

            titulo_pg = (pg.title() or "").strip()
            trecho_pg = re.sub(
                r"\s+", " ", (pg.inner_text("body") or "")[:240]
            ).strip()
            print(
                f"[sodre_santoro] página carregada: '{titulo_pg}' | texto: '{trecho_pg}'"
            )
            if DIAG:
                DIAG[-1]["sodre_titulo"] = titulo_pg
                DIAG[-1]["sodre_trecho"] = trecho_pg
        except Exception as erro:
            print(f"[sodre_santoro] falha ao abrir listagem: {erro}")

        for pagina in range(1, max_paginas + 1):
            res_api = pg.evaluate(
                """async ([pagina, perPage]) => {
                    try {
                        const r = await fetch("/api/search-lots", {
                            method: "POST",
                            headers: {
                                "Content-Type": "application/json",
                                "Accept": "application/json, text/plain, */*"
                            },
                            body: JSON.stringify({ page: pagina, perPage })
                        });
                        const txt = await r.text();
                        if (!r.ok) {
                            return { ok: false, status: r.status, preview: txt.slice(0, 180) };
                        }
                        return { ok: true, status: r.status, data: JSON.parse(txt) };
                    } catch (e) {
                        return { ok: false, status: 0, preview: String(e) };
                    }
                }""",
                [pagina, per_page],
            )
            if not isinstance(res_api, dict) or not res_api.get("ok"):
                status = res_api.get("status") if isinstance(res_api, dict) else "?"
                preview = res_api.get("preview") if isinstance(res_api, dict) else ""
                if pagina == 1:
                    print(f"[sodre_santoro] /api/search-lots retornou {status}: {preview}")
                break

            api_ok = True
            payload = res_api.get("data") or {}
            resultados = payload.get("results") or []
            if not resultados:
                break

            for item in resultados:
                lot_id = str(item.get("lot_id") or item.get("id") or "").strip()
                if not lot_id or lot_id in vistos:
                    continue
                convertido = _converter_item_sodre(item)
                if convertido:
                    vistos.add(lot_id)
                    lotes.append(convertido)

            total = int(payload.get("total") or 0)
            if total > 0 and pagina * per_page >= total:
                break
            time.sleep(0.5)

        if not api_ok or not lotes:
            lotes_dom = _extrair_dom_sodre(pg)
            if lotes_dom:
                lotes = lotes_dom
                print(
                    f"[sodre_santoro] fallback DOM recolheu {len(lotes)} lotes"
                )

        nav.close()

    print(f"[sodre_santoro] {len(lotes)} lotes coletados")
    return lotes


# ============================================================ FREITAS LEILOEIRO
URL_FREITAS_LISTAGEM = (
    "https://www.freitasleiloeiro.com.br/Leiloes/Pesquisar"
    "?Categoria=1&Nome=&TipoLoteId=3&AnoModeloMin=0&AnoModeloMax=0"
    "&Condicao=inteiros&PatioId=0&FaixaValor=0"
)


def _formatar_data_hora_freitas(bruto):
    s = re.sub(r"\s+", " ", str(bruto or "")).strip()
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{2}:\d{2}(?::\d{2})?))?", s)
    if not m:
        return s
    dia_br = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if m.group(4):
        return f"{dia_br} {m.group(4)[:5]}"
    return dia_br


def _local_freitas(texto_detalhes, fallback_texto=""):
    alvo = f"{texto_detalhes or ''} {fallback_texto or ''}"
    m_visit = re.search(
        rf"Visita[çc][ãa]o/Retirada:\s*[^\n\r]*?([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s\'-]{{1,40}}?)\s*/\s*({ESTADOS_BR})\b",
        alvo,
        re.IGNORECASE,
    )
    if m_visit:
        cid = re.sub(r"\s+", " ", m_visit.group(1)).strip(" ,;-")
        uf = m_visit.group(2).upper()
        if cid:
            return f"{cid.title()} - {uf}"

    m_cid_uf = re.search(
        rf"\b([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s\'-]{{1,35}}?)\s*/\s*({ESTADOS_BR})\b",
        alvo,
        re.IGNORECASE,
    )
    if m_cid_uf:
        cid = re.sub(r"\s+", " ", m_cid_uf.group(1)).strip(" ,;-")
        uf = m_cid_uf.group(2).upper()
        if len(cid) >= 3:
            return f"{cid.title()} - {uf}"

    return _local_superbid({}, alvo)


def _enriquecer_detalhes_freitas(pg, url_lote):
    """Acessa LoteDetalhes para extrair fotos, maior/inicial lance, local e informações importantes."""
    info = {
        "fotos": [],
        "maior_lance": 0.0,
        "lance_inicial": 0.0,
        "local": "",
        "partes_extra": [],
        "texto_bruto": "",
    }
    if not url_lote or pg is None:
        return info

    try:
        pg.goto(url_lote, wait_until="domcontentloaded", timeout=45000)
        pg.wait_for_timeout(2500)
        dados = pg.evaluate(
            """() => {
                const imgs = [];
                for (const el of document.querySelectorAll("img")) {
                    const src = (
                        el.getAttribute("data-src")
                        || el.getAttribute("data-lazy")
                        || el.getAttribute("src")
                        || ""
                    ).trim();
                    if (!src) continue;
                    const lower = src.toLowerCase();
                    if (
                        lower.includes("logo")
                        || lower.includes("icon")
                        || lower.includes("sprite")
                        || lower.includes("avatar")
                        || lower.includes("banner")
                    ) {
                        continue;
                    }
                    if (!imgs.includes(src)) imgs.push(src);
                }
                return {
                    imgs,
                    texto: (document.body ? document.body.innerText : "") || ""
                };
            }"""
        )
    except Exception:
        return info

    texto = re.sub(r"[ \t]+", " ", str((dados or {}).get("texto") or "")).strip()
    info["texto_bruto"] = texto

    for raw_u in (dados or {}).get("imgs") or []:
        u = urljoin(url_lote, raw_u)
        if u.startswith("http") and u not in info["fotos"]:
            info["fotos"].append(u)
    info["fotos"] = info["fotos"][:8]

    m_maior = re.search(
        r"Maior\s*lance[:\s]*R\$\s*([\d.]+(?:,\d{2})?)",
        texto,
        re.IGNORECASE,
    )
    if m_maior:
        info["maior_lance"] = num(m_maior.group(1))

    m_inic = re.search(
        r"R\$\s*([\d.]+(?:,\d{2})?)\s*(?:\r?\n|\s)+Lance\s*Inicial\b|Lance\s*Inicial[:\s]*R\$\s*([\d.]+(?:,\d{2})?)",
        texto,
        re.IGNORECASE,
    )
    if m_inic:
        val_inic = m_inic.group(1) or m_inic.group(2)
        info["lance_inicial"] = num(val_inic)

    info["local"] = _local_freitas(texto)

    for rotulo, padrao in (
        ("Abertura", r"Abertura\s*p/\s*lances:\s*([^\n\r]+)"),
        ("Leiloeiro", r"Leiloeiro:\s*([^\n\r]+)"),
        ("Modalidade", r"Modalidade:\s*([^\n\r]+)"),
        ("Visita/Retirada", r"Visita[çc][ãa]o/Retirada:\s*([^\n\r]+)"),
    ):
        m = re.search(padrao, texto, re.IGNORECASE)
        if m:
            val = re.sub(r"\s+", " ", m.group(1)).strip(" ;.")
            if val:
                info["partes_extra"].append(f"{rotulo}: {val}")

    m_info = re.search(
        r"Informa[çc][õo]es\s*importantes:\s*(.+?)(?=\n\s*(?:Abertura\s*p/\s*lances|VE[IÍ]CULO\s+VENDIDO|Área\s+de\s+lances|$))",
        texto,
        re.IGNORECASE | re.DOTALL,
    )
    if m_info:
        bloco_info = re.sub(r"\s*\n+\s*", " • ", m_info.group(1).strip())
        bloco_info = re.sub(r"\s+", " ", bloco_info).strip(" •;")
        if bloco_info:
            info["partes_extra"].append(bloco_info[:360])

    return info


def adaptador_freitas_leiloeiro(max_detalhes=45):
    """Freitas Leiloeiro via Playwright (listagem filtrada de motos + página LoteDetalhes)."""
    from playwright.sync_api import sync_playwright

    lotes, vistos = [], set()
    diag_freitas = {"nome": "freitas_leiloeiro_listagem", "url": URL_FREITAS_LISTAGEM}
    DIAG.append(diag_freitas)

    with sync_playwright() as p:
        nav = p.chromium.launch(headless=True)
        pg = nav.new_page(user_agent=HEADERS["User-Agent"])
        try:
            pg.goto(URL_FREITAS_LISTAGEM, wait_until="domcontentloaded", timeout=60000)
            pg.wait_for_timeout(6000)
            try:
                pg.wait_for_function(
                    """() => {
                        const txt = (document.body && document.body.innerText) || "";
                        return txt.includes("R$") || document.querySelectorAll("a[href*='LoteDetalhes'], a[href*='lotedetalhes']").length > 0;
                    }""",
                    timeout=12000,
                )
            except Exception:
                pass
            pg.wait_for_timeout(2000)

            diag_freitas["titulo"] = pg.title()
            body_txt = re.sub(r"\s+", " ", (pg.inner_text("body") or "")).strip()
            diag_freitas["texto"] = body_txt[:800]
            print(
                f"[freitas_leiloeiro] página carregada: '{diag_freitas['titulo']}' | trecho: '{body_txt[:180]}'"
            )
        except Exception as erro:
            diag_freitas["erro"] = str(erro)[:300]
            print(f"[freitas_leiloeiro] falha ao abrir listagem: {erro}")
            nav.close()
            return lotes

        cards = pg.evaluate(
            """() => {
                const base = location.origin;
                let links = [...document.querySelectorAll("a[href*='LoteDetalhes'], a[href*='lotedetalhes']")];
                if (!links.length) {
                    links = [...document.querySelectorAll("a[href]")].filter(a => {
                        const h = (a.getAttribute("href") || "").toLowerCase();
                        return h.includes("lote") && !h.includes("pesquisar");
                    });
                }

                const containers = [];
                const vistosBox = new Set();

                for (const a of links) {
                    const box = a.closest(
                        ".card, .lote-card, .box-lote, [class*='lote'], [class*='card'], article, li, .col-md-4, .col-lg-3, .col-sm-6"
                    ) || a.parentElement;
                    if (!box || vistosBox.has(box)) continue;
                    const txt = (box.innerText || "").trim();
                    if (!txt.includes("R$") && !txt.toLowerCase().includes("lance")) continue;
                    vistosBox.add(box);
                    containers.push({ box, linkEl: a });
                }

                return containers.map(({ box, linkEl }) => {
                    const href = (linkEl.getAttribute("href") || "").trim();
                    const fullUrl = href
                        ? (href.startsWith("http") ? href : (base + (href.startsWith("/") ? "" : "/") + href))
                        : "";
                    const imgs = [];
                    for (const im of box.querySelectorAll("img")) {
                        const s = (
                            im.getAttribute("data-src")
                            || im.getAttribute("data-lazy")
                            || im.getAttribute("src")
                            || ""
                        ).trim();
                        if (!s) continue;
                        const low = s.toLowerCase();
                        if (
                            low.includes("logo")
                            || low.includes("icon")
                            || low.includes("sprite")
                            || low.includes("avatar")
                        ) {
                            continue;
                        }
                        const abs = s.startsWith("http") ? s : (base + (s.startsWith("/") ? "" : "/") + s);
                        if (!imgs.includes(abs)) imgs.push(abs);
                    }
                    return {
                        url: fullUrl,
                        texto: (box.innerText || "").trim(),
                        imgs
                    };
                });
            }"""
        )

        diag_freitas["cards_encontrados"] = len(cards or [])
        print(f"[freitas_leiloeiro] cards detectados na listagem: {len(cards or [])}")

        det_pg = nav.new_page(user_agent=HEADERS["User-Agent"])
        consultas_det = 0

        for c in cards or []:
            linhas = [x.strip() for x in str(c.get("texto") or "").splitlines() if x.strip()]
            if not linhas:
                continue

            url_lote = (c.get("url") or "").strip()
            m_lote_url = re.search(r"loteNumero=(\d+)", url_lote, re.IGNORECASE)
            num_lote = ""
            for ln in linhas[:3]:
                if re.fullmatch(r"\d{1,5}", ln):
                    num_lote = ln
                    break
            if not num_lote and m_lote_url:
                num_lote = m_lote_url.group(1)

            chave_uniao = url_lote or f"{num_lote}__{' '.join(linhas[:3])}"
            if chave_uniao in vistos:
                continue

            bloco_texto = " | ".join(linhas)
            if re.search(r"\b(sucata|inserv[ií]vel)\b", bloco_texto, re.IGNORECASE):
                continue

            comitente = ""
            m_banco = re.search(
                r"\b(Banco\s*[A-Za-zÀ-ÿ0-9]+|DAYCOVAL|PAN|BV|ITAU|ITAÚ|BRADESCO|SANTANDER|C6\s*BANK)\b",
                bloco_texto,
                re.IGNORECASE,
            )
            if m_banco:
                comitente = re.sub(r"\s+", " ", m_banco.group(1)).strip()
            else:
                for ln in linhas[:4]:
                    if ln == num_lote:
                        continue
                    if re.match(r"^\d{2}/\d{2}/\d{4}", ln) or ln.startswith("R$"):
                        continue
                    if len(ln) <= 45 and not re.search(
                        r"\b(PLACA|GASOL|ALC|PRETA|BRANCA|VERMELHA|AZUL|CINZA|PRATA|ABERTO\s+PARA\s+LANCES)\b",
                        ln.upper(),
                    ):
                        comitente = ln
                        break

            data_enc_raw = ""
            for ln in linhas:
                m_dt = re.search(r"(\d{2}/\d{2}/\d{4}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)", ln)
                if m_dt:
                    data_enc_raw = m_dt.group(1)
                    break

            condicao_card = ""
            for ln in linhas:
                up = ln.upper()
                if re.fullmatch(
                    r"(FINANCEIRA|FINANCIAMENTO|FROTA|USO NORMAL|SEGURO|SINISTRO|PARTICULAR|OUTROS)",
                    up,
                ):
                    condicao_card = up
                    break

            titulo_bruto = ""
            for ln in linhas:
                if ln == num_lote or ln == comitente or ln == data_enc_raw:
                    continue
                if ln.startswith("R$") or re.search(
                    r"(lance\s*inicial|maior\s*lance|aberto\s*para\s*lances)",
                    ln,
                    re.IGNORECASE,
                ):
                    continue
                if condicao_card and ln.upper() == condicao_card:
                    continue
                if len(ln) >= 6:
                    titulo_bruto = re.sub(r"\s+", " ", ln).strip()
                    break

            if not titulo_bruto:
                continue

            titulo_limpo = titulo_bruto.split(",", 1)[0].strip().upper()
            comitente_final = comitente.strip().upper() or "Freitas Leiloeiro"

            lances_card = [num(x) for x in re.findall(r"R\$\s*([\d.]+(?:,\d{2})?)", bloco_texto)]
            lance_card = max(lances_card) if lances_card else 0.0

            det = {
                "fotos": [],
                "maior_lance": 0.0,
                "lance_inicial": 0.0,
                "local": "",
                "partes_extra": [],
                "texto_bruto": "",
            }
            if url_lote and consultas_det < max_detalhes:
                consultas_det += 1
                det = _enriquecer_detalhes_freitas(det_pg, url_lote)
                time.sleep(0.5)

            lance_final = (
                det["maior_lance"]
                if det["maior_lance"] > 0
                else (lance_card if lance_card > 0 else det["lance_inicial"])
            )
            if lance_final <= 0:
                continue

            vistos.add(chave_uniao)
            data_enc_fmt = _formatar_data_hora_freitas(data_enc_raw)

            partes_desc = []
            if data_enc_fmt:
                partes_desc.append(f"Encerramento: {data_enc_fmt}")
            if condicao_card:
                partes_desc.append(f"Origem: {condicao_card}")
            partes_desc.extend(det["partes_extra"])

            fotos = det["fotos"] or [u for u in (c.get("imgs") or []) if u.startswith("http")][:8]
            local_final = det["local"] or _local_freitas(bloco_texto)

            lotes.append({
                "leiloeiro": "Freitas Leiloeiro",
                "lote": num_lote,
                "titulo": titulo_limpo,
                "ano": _ano_texto(titulo_bruto, det["texto_bruto"]),
                "km": None,
                "lance": lance_final,
                "fipe": 0,
                "comitente": comitente_final,
                "descricao": " • ".join(p for p in partes_desc if p),
                "local": local_final,
                "data_leilao": data_enc_fmt,
                "url": url_lote or URL_FREITAS_LISTAGEM,
                "foto_url": fotos[0] if fotos else "",
                "fotos": fotos,
                "doc_url": "",
                "doc_nome": "",
            })

        det_pg.close()
        nav.close()

    print(f"[freitas_leiloeiro] {len(lotes)} lotes coletados")
    return lotes


ADAPTADORES = [
    adaptador_superbid,
    adaptador_copart,
    adaptador_sodre_santoro,
    adaptador_freitas_leiloeiro,
]


# ============================================================ ENRIQUECER FIPE
FIPE_BASE = "https://parallelum.com.br/fipe/api/v1/motos"
STOPWORDS_FIPE = {
    "MOTO", "MOTOCICLETA", "HONDA", "YAMAHA", "SUZUKI", "KAWASAKI", "BMW",
    "TRIUMPH", "DAFRA", "HAOJUE", "SHINERAY", "AVELLOZ", "ROYAL", "ENFIELD",
    "BAJAJ", "VOLTZ", "FLEX", "ABS", "CBS", "ESD", "EX", "ES", "ED", "KS",
    "PARTIDA", "ELETRICA", "INJECAO", "GASOLINA", "ALCOOL", "ETANOL",
}


def _tokens_modelo(texto):
    limpo = re.sub(r"\b(19|20)\d{2}(?:/\d{2,4})?\b", " ", _sem_acentos(texto).upper())
    limpo = re.sub(r"\b\d{2}/\d{2}\b", " ", limpo)
    limpo = re.sub(r"[^A-Z0-9]+", " ", limpo)
    tokens = [t for t in limpo.split() if t not in STOPWORDS_FIPE and len(t) >= 2]
    expandidos = list(tokens)
    for t in tokens:
        m_split = re.fullmatch(r"([A-Z]{2,})(\d{2,4})", t)
        if m_split:
            expandidos.extend([m_split.group(1), m_split.group(2)])
    return expandidos


def enriquecer_fipe(lotes, max_consultas=260):
    """Preenche l['fipe'] via API pública Parallelum para lotes sem FIPE."""
    pendentes = [
        l for l in lotes
        if not l.get("fipe") and l.get("titulo") and l.get("ano") and int(l.get("ano") or 0) >= 1990
    ]
    if not pendentes:
        return lotes

    try:
        r_marcas = requests.get(f"{FIPE_BASE}/marcas", headers=HEADERS, timeout=20)
        r_marcas.raise_for_status()
        marcas = r_marcas.json()
    except Exception as erro:
        print(f"[fipe] falha ao carregar marcas: {erro}")
        return lotes

    mapa_marcas = {}
    for m in marcas:
        nome_norm = _sem_acentos(m.get("nome", "")).upper().strip()
        mapa_marcas[nome_norm] = m.get("codigo")
        primeiro = nome_norm.split()[0] if nome_norm else ""
        if primeiro and primeiro not in mapa_marcas:
            mapa_marcas[primeiro] = m.get("codigo")

    cache_modelos = {}
    cache_valor = {}
    consultas = 0
    erros_api = 0

    for lote in pendentes:
        if consultas >= max_consultas:
            break

        titulo_norm = _sem_acentos(lote["titulo"]).upper()
        cod_marca = None
        for palavra in re.findall(r"[A-Z]+", titulo_norm):
            if palavra in mapa_marcas:
                cod_marca = mapa_marcas[palavra]
                break
        if not cod_marca:
            continue

        if cod_marca not in cache_modelos:
            try:
                rm = requests.get(
                    f"{FIPE_BASE}/marcas/{cod_marca}/modelos",
                    headers=HEADERS,
                    timeout=20,
                )
                rm.raise_for_status()
                cache_modelos[cod_marca] = rm.json().get("modelos") or []
                consultas += 1
            except Exception as erro:
                erros_api += 1
                if erros_api <= 3:
                    print(f"[fipe] erro ao consultar modelos marca {cod_marca}: {erro}")
                cache_modelos[cod_marca] = []
                continue

        tokens_lote = set(_tokens_modelo(lote["titulo"]))
        if not tokens_lote:
            continue

        melhor_cod_modelo = None
        melhor_score = 0
        for mod in cache_modelos[cod_marca]:
            tokens_mod = set(_tokens_modelo(mod.get("nome", "")))
            if not tokens_mod:
                continue
            inter = len(tokens_lote & tokens_mod)
            if inter == 0:
                continue
            score = inter * 10 - abs(len(tokens_mod) - inter)
            if score > melhor_score:
                melhor_score = score
                melhor_cod_modelo = mod.get("codigo")

        if not melhor_cod_modelo:
            continue

        ano_alvo = str(lote["ano"])
        chave_val = (cod_marca, melhor_cod_modelo, ano_alvo)
        if chave_val not in cache_valor:
            try:
                ra = requests.get(
                    f"{FIPE_BASE}/marcas/{cod_marca}/modelos/{melhor_cod_modelo}/anos",
                    headers=HEADERS,
                    timeout=20,
                )
                ra.raise_for_status()
                anos_disp = ra.json() or []
                consultas += 1

                cod_ano = None
                for a in anos_disp:
                    if str(a.get("codigo", "")).startswith(ano_alvo):
                        cod_ano = a.get("codigo")
                        break
                if not cod_ano and anos_disp:
                    cod_ano = anos_disp[0].get("codigo")

                if cod_ano:
                    rv = requests.get(
                        f"{FIPE_BASE}/marcas/{cod_marca}/modelos/{melhor_cod_modelo}/anos/{cod_ano}",
                        headers=HEADERS,
                        timeout=20,
                    )
                    rv.raise_for_status()
                    consultas += 1
                    cache_valor[chave_val] = num(rv.json().get("Valor"))
                else:
                    cache_valor[chave_val] = 0.0
            except Exception as erro:
                erros_api += 1
                if erros_api <= 3:
                    print(f"[fipe] erro ao consultar valor ({cod_marca}/{melhor_cod_modelo}/{ano_alvo}): {erro}")
                cache_valor[chave_val] = 0.0

        if cache_valor.get(chave_val, 0) > 0:
            lote["fipe"] = cache_valor[chave_val]

    preenchidos = sum(1 for l in pendentes if l.get("fipe"))
    print(f"[fipe] {preenchidos}/{len(pendentes)} lotes enriquecidos ({consultas} consultas)")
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
        json.dump(
            {"diagnostico": DIAG, "respostas_copart": RESPOSTAS_COPART},
            f,
            ensure_ascii=False,
            indent=2,
        )
    with open("lotes.json", "w", encoding="utf-8") as f:
        json.dump(todos, f, ensure_ascii=False, indent=2)
    print(f"{len(todos)} lotes salvos em lotes.json")


if __name__ == "__main__":
    main()
